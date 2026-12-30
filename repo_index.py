"""DB-Mapper v1. Read committed Git objects only. No checkout, network or evaluation."""

import io
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit


# A server request keeps whole snapshots, newest first until one would exceed a limit.
MAX_COMMITS = 100
MAX_PATHS = 12000
MAX_ENTRIES = 90000
MAX_LINKS = 130000
MAX_BLOB = 512 * 1024
MAX_SOURCES = 24 * 1024 * 1024
MAX_JSON = 6 * 1024 * 1024


def git(repo, *arguments, limit=None, input_data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
               GIT_GRAFT_FILE=os.devnull, GIT_OPTIONAL_LOCKS="0")
    command = ["git", "--no-replace-objects", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=" + os.devnull, "-c", "advice.graftFileDeprecated=false",
               "-C", str(repo), *arguments]
    if limit is None:
        return subprocess.check_output(command, input=input_data, env=env)
    with subprocess.Popen(command, stdout=subprocess.PIPE, env=env) as process:
        result = process.stdout.read(limit + 1)
        if len(result) > limit:
            process.kill()
            raise ValueError("Git output exceeds the map limit")
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)
    return result


def read_imports(repo, blobs, node, bounded):
    """Read each eligible distinct blob once. Check sizes before asking Git for content."""
    if not blobs or not node:
        return {}
    batch = b"".join(oid + b"\n" for oid in blobs)
    headers = git(repo, "cat-file", "--batch-check", input_data=batch).splitlines()
    chosen = {}
    total = 0
    for oid, header in zip(blobs, headers):
        fields = header.split()
        if len(fields) != 3 or fields[:2] != [oid, b"blob"]:
            continue
        size = int(fields[2])
        if bounded and (size > MAX_BLOB or total + size > MAX_SOURCES or len(chosen) >= MAX_PATHS):
            continue
        chosen[oid] = size
        total += size
    if not chosen:
        return {}
    stream = io.BytesIO(git(repo, "cat-file", "--batch",
                            input_data=b"".join(oid + b"\n" for oid in chosen)))
    sources = []
    for oid, size in chosen.items():
        if stream.readline().split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("Unexpected Git blob")
        sources.append(stream.read(size).decode("utf-8", "replace"))
        if stream.read(1) != b"\n":
            raise ValueError("Incomplete Git blob")
    parser = Path(__file__).with_name("imports.cjs")
    result = subprocess.check_output(
        [node, "--no-warnings", "--experimental-vm-modules", str(parser)],
        input=json.dumps(sources, ensure_ascii=False).encode(),
        env={k: v for k, v in os.environ.items() if not k.startswith("NODE_")}
    )
    requests = json.loads(result)
    return {oid: requests[str(i)] for i, oid in enumerate(chosen)}


def link_imports(commits, paths, sources, imports, bounded):
    by_path = {path: index for index, path in enumerate(paths)}
    budget = MAX_LINKS
    for commit in commits:
        current = dict(commit["entries"])
        links = set()
        skipped = []
        for source, version in commit["entries"]:
            path = paths[source]
            if version not in sources or not path.endswith((".js", ".mjs")):
                continue
            requests = imports.get(sources[version])
            if requests is None or (bounded and (len(requests) > 512 or budget <= 0)):
                skipped.append(source)
                continue
            targets = set()
            for specifier in requests:
                if not specifier.startswith(("./", "../")):
                    continue
                relative = unquote(urlsplit(specifier).path)
                target = by_path.get(posixpath.normpath(posixpath.join(posixpath.dirname(path), relative)))
                if target in current:
                    targets.add(target)
            if bounded and len(targets) > budget:
                skipped.append(source)
                continue
            budget -= len(targets)
            links.update((source, target) for target in targets)
        commit["links"] = sorted(links)
        commit["skipped"] = skipped


def make_history(repo, ref, title, *, bounded=False, node=None):
    """Export a path table and chronological first-parent snapshots without source text."""
    tip = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode("ascii")
    options = ["--max-count=" + str(MAX_COMMITS + 1)] if bounded else []
    records = git(repo, "log", "--first-parent", "--no-show-signature", "--no-notes", "-z",
                  "--format=%H%x00%cI%x00%s", *options, tip,
                  limit=2 * 1024 * 1024 if bounded else None)
    fields = records.split(b"\0")[:-1]
    if not fields or len(fields) % 3:
        raise ValueError("Invalid commit metadata")
    paths, objects, sources, blobs = {}, {}, {}, {}
    commits = []
    limited = git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"
    total = 0
    for position in range(0, len(fields), 3):
        if bounded and len(commits) >= MAX_COMMITS:
            limited = True
            break
        oid, date, subject = (field.decode("utf-8", "replace") for field in fields[position:position + 3])
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid):
            raise ValueError("Invalid commit ID")
        tree = git(repo, "ls-tree", "-rz", "--full-tree", oid,
                   limit=8 * 1024 * 1024 if bounded else None)
        count = tree.count(b"\0")
        if bounded and (count > MAX_PATHS or total + count > MAX_ENTRIES):
            limited = True
            break
        rows = [row.split(b"\t", 1) for row in tree.split(b"\0") if row]
        if bounded and len(paths.keys() | {name for _, name in rows}) > MAX_PATHS:
            limited = True
            break
        entries, symlinks, submodules = [], [], []
        for metadata, path in rows:
            path_id = paths.setdefault(path, len(paths))
            version = objects.setdefault(metadata, len(objects))
            if metadata.startswith(b"120000 "):
                symlinks.append(path_id)
            elif metadata.startswith(b"160000 "):
                submodules.append(path_id)
            elif path.endswith((b".js", b".mjs")) and metadata.startswith(b"100"):
                source_oid = metadata.split()[-1]
                sources[version] = source_oid
                blobs[source_oid] = None
            entries.append([path_id, version])
        total += len(entries)
        commits.append({"oid": oid, "date": date, "subject": subject[:300] if bounded else subject,
                        "entries": entries, "symlinks": symlinks, "submodules": submodules})
    if not commits or commits[0]["oid"] != tip:
        raise ValueError("The current tree exceeds the map limit")
    names = [path.decode("utf-8", "backslashreplace") for path in paths]
    if len(names) != len(set(names)):
        raise ValueError("Path encoding is ambiguous")
    imports = read_imports(repo, blobs, node or shutil.which("node"), bounded)
    link_imports(commits, names, sources, imports, bounded)
    commits.reverse()
    return {"schemaVersion": 1, "title": title, "ref": ref, "paths": names,
            "commits": commits, "limited": limited}


if __name__ == "__main__":
    # Server entry point. The caller supplies the validated checkout, full commit and Node executable.
    folder, head, executable = sys.argv[1:]
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", head) or not Path(executable).is_absolute():
        raise SystemExit("Expected a full commit ID and Node executable")
    history = make_history(folder, head, "", bounded=True, node=executable)
    data = json.dumps(history, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) > MAX_JSON or history["commits"][-1]["oid"] != head:
        raise SystemExit("Map could not be verified within the limit")
    sys.stdout.buffer.write(data)
