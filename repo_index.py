"""DB-Mapper v1. Read committed Git objects only. No checkout, network or evaluation."""

import ast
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
# Opt in only with clients that have a larger scene and response budget.
EXPANDED_PATHS = 60000
EXPANDED_ENTRIES = 240000
EXPANDED_LINKS = 300000
EXPANDED_JSON = 12 * 1024 * 1024
EXPANDED_BLOB = 1024 * 1024
EXPANDED_SOURCES = 112 * 1024 * 1024
SOURCE_BATCH = 12 * 1024 * 1024
VENDOR_ROOTS = (b".repos/", b".build/", b".venv/", b"vendor/", b"node_modules/")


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


SCRIPT = {"js", "mjs", "jsx", "cjs", "ts", "tsx", "mts", "cts", "vue"}
NATIVE = {"c", "cc", "cpp", "cxx", "h", "hpp", "hh", "mm", "m"}
EXTENSIONS = {ext.encode(): ext for ext in SCRIPT | NATIVE | {"py", "swift"}}


def python_requests(text):
    """Module paths only. Never import the project or put it on sys.path."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    requests = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            requests.extend(name.name.replace(".", "/") for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "" if not node.level else "./" if node.level == 1 else "../" * (node.level - 1)
            module = (node.module or "").replace(".", "/")
            if module:
                requests.append(prefix + module)
            # A name imported from a package may itself be a tracked submodule.
            requests.extend(prefix + (module + "/" if module else "") + name.name
                            for name in node.names if name.name != "*")
    return requests


def native_requests(text):
    # Quoted project includes only, ignoring comments, literals and system headers.
    tokens = re.finditer(
        r'^[ \t]*#[ \t]*(?:include|import)[ \t]*"([^"\r\n]+)"|'
        r'//[^\n]*|/\*[\s\S]*?\*/|R"([a-zA-Z0-9_]{0,16})\([\s\S]*?\)\2"|'
        r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', text, re.MULTILINE)
    return [match[1] for match in tokens if match[1]]


def swift_names(texts):
    """Optional Xcode syntax reader. Only the mapper's own visitor runs."""
    if not Path("/usr/bin/xcrun").exists():
        return {}
    env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "USER", "LOGNAME", "LANG") if k in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    parser = Path(__file__).resolve().with_name("swift_refs.swift")
    try:
        swift = Path(subprocess.check_output(["/usr/bin/xcrun", "--find", "swift"], env=env,
                                             stderr=subprocess.DEVNULL, timeout=2).decode().strip())
        host = swift.parent.parent / "lib/swift/host"
        if not swift.is_absolute() or not (host / "SwiftParser.swiftmodule").is_dir():
            return {}
        result = subprocess.check_output(
            [str(swift), "-I", str(host), "-L", str(host), "-Xlinker", "-rpath", "-Xlinker", str(host), str(parser)],
            cwd=parser.parent, env=env, timeout=7, stderr=subprocess.DEVNULL,
            input=json.dumps(list(texts.values()), ensure_ascii=False).encode()
        )
        return dict(zip(texts, json.loads(result)))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def read_imports(repo, blobs, node, bounded, preferred, expanded):
    """Read distinct eligible blobs once. Parse by extension even for identical bytes."""
    if not blobs:
        return {}
    limit = EXPANDED_SOURCES if expanded else MAX_SOURCES
    per_blob = EXPANDED_BLOB if expanded else MAX_BLOB
    batch = b"".join(oid + b"\n" for oid in blobs)
    headers = git(repo, "cat-file", "--batch-check", input_data=batch).splitlines()
    chosen = {}
    total = 0
    eligible = []
    for index, (oid, header) in enumerate(zip(blobs, headers)):
        fields = header.split()
        if len(fields) != 3 or fields[:2] != [oid, b"blob"]:
            continue
        size = int(fields[2])
        if bounded and size > per_blob:
            continue
        eligible.append((index >= preferred, size, oid))
    # When a monorepo is too big to parse, cover small modules throughout the
    # project instead of exhausting the budget in the first directory.
    if bounded and (sum(size for _, size, _ in eligible) > limit or len(eligible) > MAX_PATHS):
        eligible.sort()
    for _, size, oid in eligible:
        if bounded and (total + size > limit or len(chosen) >= MAX_PATHS):
            continue
        chosen[oid] = size
        total += size
    if not chosen:
        return {}
    if total <= SOURCE_BATCH:
        return parse_batch(repo, blobs, node, chosen)

    # Keep the Git stream, parser input and decoded source strings small. A
    # reference can cross batches because we resolve paths after parsing.
    from concurrent.futures import ThreadPoolExecutor
    batches, group, used = [], {}, 0
    for oid, size in chosen.items():
        if group and used + size > SOURCE_BATCH:
            batches.append(group)
            group, used = {}, 0
        group[oid] = size
        used += size
    batches.append(group)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(lambda batch: parse_batch(repo, blobs, node, batch), batches)
        return {key: value for result in results for key, value in result.items()}


def parse_batch(repo, blobs, node, chosen):
    stream = io.BytesIO(git(repo, "cat-file", "--batch",
                            input_data=b"".join(oid + b"\n" for oid in chosen)))
    requests, scripts, swift = {}, {}, {}
    for oid, size in chosen.items():
        if stream.readline().split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("Unexpected Git blob")
        text = stream.read(size).decode("utf-8", "replace")
        if stream.read(1) != b"\n":
            raise ValueError("Incomplete Git blob")
        for ext in blobs[oid]:
            key = (oid, ext)
            if ext == "py":
                requests[key] = python_requests(text)
            elif ext in NATIVE:
                requests[key] = native_requests(text)
            elif ext == "swift":
                swift[key] = text
            elif node:
                scripts[key] = (ext, text)
    if swift:
        requests.update(swift_names(swift))
    if scripts:
        parser = Path(__file__).with_name("imports.cjs")
        result = subprocess.check_output(
            [node, "--no-warnings", "--no-global-search-paths", "--experimental-vm-modules", str(parser)],
            input=json.dumps(list(scripts.values()), ensure_ascii=False).encode(),
            env={k: v for k, v in os.environ.items() if not k.startswith("NODE_")}
        )
        requests.update(zip(scripts, json.loads(result)))
    return requests


def destinations(path, ext, request):
    """Return tracked-path candidates in priority groups. Ambiguous groups stop resolution."""
    folder = posixpath.dirname(path)
    if ext == "py":
        bases = ([posixpath.normpath(posixpath.join(folder, request))] if request.startswith(".")
                 else [request, "src/" + request])
        yield [base + suffix for base in bases for suffix in (".py", "/__init__.py")]
    elif ext in NATIVE:
        yield [posixpath.normpath(posixpath.join(folder, request))]
        yield [request]
    elif request.startswith(("./", "../")):
        relative = unquote(urlsplit(request).path)
        name = posixpath.normpath(posixpath.join(folder, relative))
        yield [name]
        # TS projects often name the emitted JS file in source imports.
        stem, suffix = posixpath.splitext(name)
        if not suffix:
            for prefix in (name, name + "/index"):
                yield [prefix + "." + kind for kind in SCRIPT | {"json"}]
        elif ext in {"ts", "tsx", "mts", "cts", "vue"}:
            yield [stem + kind for kind in {".js": (".ts", ".tsx"), ".mjs": (".mts",),
                                           ".cjs": (".cts",), ".jsx": (".tsx",)}.get(suffix, ())]


def link_imports(commits, paths, sources, imports, bounded, expanded):
    by_path = {path: index for index, path in enumerate(paths)}
    budget = EXPANDED_LINKS if expanded else MAX_LINKS
    candidates = {}
    swift = {key: info for key, info in imports.items() if key[1] == "swift" and info}
    for commit in commits:
        current = dict(commit["entries"])
        links = set()
        skipped = []
        # Swift normally names a type, not a file. Match only one visible,
        # file-scope declaration in the same directory at this exact commit.
        declarations = {}
        if swift:
            for file, version in commit["entries"]:
                info = swift.get(sources.get((file, version)))
                if info:
                    for name in info["definitions"]:
                        symbol = (posixpath.dirname(paths[file]), name)
                        declarations[symbol] = None if symbol in declarations else file
        for source, version in commit["entries"]:
            key = sources.get((source, version))
            if key is None:
                continue
            requests = imports.get(key)
            if requests is None or (bounded and (len(requests) > 512 or budget <= 0)):
                skipped.append(source)
                continue
            if key[1] == "swift":
                folder = posixpath.dirname(paths[source])
                targets = {declarations.get((folder, name)) for name in requests["uses"]} - {None, source}
                if bounded and len(targets) > min(budget, 512):
                    skipped.append(source)
                    continue
                budget -= len(targets)
                links.update((source, target) for target in targets)
                continue
            # Reuse possible targets, but check existence and ambiguity in each individual revision.
            pair = (source, version)
            if pair not in candidates:
                choices = []
                for request in set(requests):
                    groups = []
                    for names in destinations(paths[source], key[1], request):
                        ids = [by_path[name] for name in names if name in by_path]
                        if ids:
                            groups.append(ids)
                    if groups:
                        choices.append(groups)
                candidates[pair] = choices
            targets = set()
            for groups in candidates[pair]:
                for group in groups:
                    matches = [target for target in group if target in current]
                    if matches:
                        if len(matches) == 1 and matches[0] != source:
                            targets.add(matches[0])
                        break
            if bounded and len(targets) > budget:
                skipped.append(source)
                continue
            budget -= len(targets)
            links.update((source, target) for target in targets)
        commit["links"] = sorted(links)
        commit["skipped"] = skipped


def make_history(repo, ref, title, *, bounded=False, node=None, expanded=False, prepare_sources=None):
    """Export a path table and chronological first-parent snapshots without source text."""
    path_limit = EXPANDED_PATHS if expanded else MAX_PATHS
    entry_limit = EXPANDED_ENTRIES if expanded else MAX_ENTRIES
    tip = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode("ascii")
    options = ["--max-count=" + str(MAX_COMMITS + 1)] if bounded else []
    records = git(repo, "log", "--first-parent", "--no-show-signature", "--no-notes", "-z",
                  "--format=%H%x00%cI%x00%s", *options, tip,
                  limit=2 * 1024 * 1024 if bounded else None)
    fields = records.split(b"\0")[:-1]
    if not fields or len(fields) % 3:
        raise ValueError("Invalid commit metadata")
    paths, objects, sources, blobs = {}, {}, {}, {}
    secondary = {}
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
        if bounded and (count > path_limit or total + count > entry_limit):
            limited = True
            break
        rows = [row.split(b"\t", 1) for row in tree.split(b"\0") if row]
        if bounded and len(paths.keys() | {name for _, name in rows}) > path_limit:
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
            elif metadata.startswith(b"100"):
                ext = EXTENSIONS.get(path.rpartition(b".")[2].lower()) if b"." in path else None
                if ext:
                    source_oid = metadata.split()[-1]
                    sources[path_id, version] = (source_oid, ext)
                    # Draw everything. Spend a bounded parser budget on project code before vendored trees.
                    group = secondary if path.startswith(VENDOR_ROOTS) else blobs
                    group.setdefault(source_oid, set()).add(ext)
            entries.append([path_id, version])
        total += len(entries)
        commits.append({"oid": oid, "date": date, "subject": subject[:300] if bounded else subject,
                        "entries": entries, "symlinks": symlinks, "submodules": submodules})
    if not commits or commits[0]["oid"] != tip:
        raise ValueError("The current tree exceeds the map limit")
    names = [path.decode("utf-8", "backslashreplace") for path in paths]
    if len(names) != len(set(names)):
        raise ValueError("Path encoding is ambiguous")
    preferred = len(blobs)
    for oid, extensions in secondary.items():
        blobs.setdefault(oid, set()).update(extensions)
    if prepare_sources and blobs:
        # An embedding host can provide missing objects before the offline read.
        prepare_sources(list(blobs))
    imports = read_imports(repo, blobs, node or shutil.which("node"), bounded, preferred, expanded)
    link_imports(commits, names, sources, imports, bounded, expanded)
    commits.reverse()
    return {"schemaVersion": 1, "title": title, "ref": ref, "paths": names,
            "commits": commits, "limited": limited}


def serve(folder, head, executable, *, expanded=False, prepare_sources=None):
    """Write a bounded response for a host that has already authorized this exact commit."""
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", head) or not Path(executable).is_absolute():
        raise SystemExit("Expected a full commit ID and Node executable")
    history = make_history(folder, head, "", bounded=True, node=executable, expanded=expanded,
                           prepare_sources=prepare_sources)
    data = json.dumps(history, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) > (EXPANDED_JSON if expanded else MAX_JSON) or history["commits"][-1]["oid"] != head:
        raise SystemExit("Map could not be verified within the limit")
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5) or (len(sys.argv) == 5 and sys.argv[4] != "--expanded"):
        raise SystemExit("Expected checkout, full commit ID, Node executable and optional --expanded")
    serve(*sys.argv[1:4], expanded=len(sys.argv) == 5)
