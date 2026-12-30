# DB-Mapper

DB-Mapper turns a local Git repository into a 3D map. Move through a branch's history, follow imports between files and compare two revisions. File positions stay fixed across the captured history so you can keep your bearings.

## Explore a repository

Run this with Python 3 and Git, then open the generated HTML in a browser. Install Node.js 20 or newer for JavaScript dependency analysis. The viewer runs offline. Without Node, the map reports skipped JavaScript files.

```sh
python3 repo_history.py /path/to/your/repo .local/history.html --ref HEAD
```

Select a file on the map or search for its path. Follow cyan links to its imports and purple links to files that import it. Tower height increases with the number of importing files. Use `--focus path/to/file.js` to open with a file selected.

The indexer parses static imports and re-exports in regular `.js` and `.mjs` files without executing them. Links require a relative path that resolves to an exact tracked file in the selected commit. Package names, dynamic imports, CommonJS calls and aliases are outside this first pass.

Use the timeline or date picker to move through commits. Pin any commit to compare it with another revision. Use the selected path's change arrows to step through that file's history. On the map, outlines mark removed files. The timeline bars show the relative size of each commit's path changes.

The export is self-contained and uses the commits already available in the local checkout. It contains Git paths and commit metadata, which may be private. Keep exports in `.local/` for local use. The prototype uses first-parent history for one ref. It follows file paths, and a rename appears as a removal and an addition.

## Use the indexer from another application

Use `--json` with a JSON output filename to export the same data for another client. In schema version 1, `paths` is the path table. Each commit in oldest-first order has an `oid`, `date`, `subject`, `entries` pairs of path ID and version ID, `links` pairs of importer and target path IDs, and `skipped` path IDs for unanalyzed JavaScript. IDs are local to the export. Path IDs are zero-based. Version equality compares Git object identity and mode.

Each commit also lists the path IDs of `symlinks` and `submodules`. The indexer reads their Git entries without following them. The top-level `limited` flag indicates a bounded or shallow history. Treat a missing ancestor as an unknown comparison. Do not treat it as evidence that every path was added at that moment.

The portable reader consists of [repo_index.py](repo_index.py) and [imports.cjs](imports.cjs). A host can ship these two files together and call the bounded reader with a verified local checkout, full commit ID and absolute path to Node. It writes a compact JSON document to standard output. The host owns authentication, repository selection, the process timeout and response limits.

```sh
python3 -I -B repo_index.py /path/to/your/repo "$(git -C /path/to/your/repo rev-parse HEAD)" "$(command -v node)" > map.json
```

The bounded reader covers up to 100 first-parent commits, 12,000 distinct paths, 90,000 path entries and 130,000 import links. It keeps whole snapshots from the newest backward. Source analysis allows 512 KiB per blob and 24 MiB total. The response limit is 6 MiB. If the current tree cannot fit, the reader exits unsuccessfully. The standalone HTML export retains the full local history.

TNCC uses this reader behind its authenticated **Repo Map** key. The native app supplies a repository ID and an observed branch tip. The Studio verifies the checkout and supplies map data to a SwiftUI renderer. When a checkout cannot provide the tip, TNCC can show a labeled GitHub file snapshot. DB-Mapper has no TNCC runtime dependency.

## Check the reader

```sh
python3 -m unittest -v test_repo_index
```

The tests create temporary Git repositories. Keep private source data, map exports, screenshots and signing files out of the public project.
