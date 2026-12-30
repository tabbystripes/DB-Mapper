#!/usr/bin/env python3
"""Export a local, self-contained viewer for a Git ref's first-parent history."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from repo_index import make_history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--title")
    parser.add_argument("--focus", help="Path to select on opening the HTML map")
    parser.add_argument("--json", action="store_true", help="Export data for another renderer")
    args = parser.parse_args()

    repo = args.repository.resolve()
    try:
        history = make_history(repo, args.ref, args.title or repo.name)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Could not read Git history ({error.returncode}).\n")
    except ValueError as error:
        parser.exit(1, f"Could not build map. {error}\n")

    if args.focus:
        if args.focus not in history["paths"]:
            parser.error("Unknown focus path")
        history["focus"] = history["paths"].index(args.focus)
    data = json.dumps(history, separators=(",", ":"), ensure_ascii=True).replace("<", "\\u003c")
    if not args.json:
        template = Path(__file__).with_name("repo-map.html").read_text(encoding="utf-8")
        viewer = Path(__file__).with_name("repo-map.js").read_text(encoding="utf-8")
        html = template.replace('<script src="repo-map.js"></script>', f"<script>\n{viewer}\n</script>", 1)
        data = html.replace('type="application/json">null', 'type="application/json">' + data, 1)
    output = args.output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        file.write(data)
    temporary.replace(output)
    print(f"{len(history['commits'])} commits, {len(history['paths'])} paths across history → {output}")


if __name__ == "__main__":
    main()
