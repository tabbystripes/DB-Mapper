# DB-Mapper

DB-Mapper turns a local Git repository into an interactive 3D map. Explore a branch, follow links between files and compare two revisions. Each file keeps its place across the captured history.

## Explore a repository

Start with Python 3.9 or newer and Git. For JavaScript, TypeScript and Vue analysis, use Node.js 20 or newer and run `npm ci --ignore-scripts` in DB-Mapper once. Python and C-family analysis work without Node. Swift type references use Xcode's SwiftParser when available.

```sh
python3 repo_history.py /path/to/your/repo .local/history.html --ref HEAD
```

Open the generated HTML in a browser. Select a file on the map or search for its path. Follow cyan links out to the files it uses and purple links back to the files that use it. Tower height increases with incoming links. Use `--focus path/to/file.js` to start with a particular file selected.

Use the timeline or date picker to move through commits. Pin a commit to compare it with another revision. The selected file's arrows step between changes to that path. Outlines mark removals. The timeline bars count changed paths.

The offline export includes commit metadata and paths, which may be private. Keep exports in `.local/`. The indexer reads committed Git objects locally. It does not fetch, check out files, follow symlinks, install project packages or evaluate mapped code.

## What the links mean

| Source | What DB-Mapper can trace |
| --- | --- |
| JavaScript, TypeScript, JSX, TSX | Relative static imports, re-exports and literal CommonJS calls. Exact paths take priority. A missing extension can resolve to one matching file or index. A TypeScript import naming emitted JavaScript can resolve to the corresponding source. |
| Vue | Static imports in supported inline script blocks. |
| Python | Standard import statements that resolve to a tracked module or package at the repository root, in `src/`, or through explicit package-relative imports. |
| C, C++, Objective-C | Quoted local includes and imports relative to the source directory or the repository root. |
| Swift | A type name or capitalized reference that matches one visible top-level type declaration in the same directory in that revision. This is a syntax match. It cannot establish a compiler binding. |

These are static references. Dynamic loading, package registries, custom search paths, build flags and runtime behavior can change what a program actually uses. Ambiguous candidates are omitted. Files without a recognized link still appear on the map.

## Embed the reader

Use `--json` with an output filename to export the same data for another client. In schema version 1, `paths` holds tracked paths. Each commit in oldest-first order has an `oid`, `date`, `subject`, `entries` pairs of path ID and version ID, `links` pairs of source and target IDs, and `skipped` path IDs for source files that could not be analyzed. IDs are local to one export. Path IDs are zero-based. Version equality compares Git object identity and mode.

Each commit also lists path IDs for `symlinks` and `submodules`. A rename appears as a removal and an addition. A `limited` history has an unknown predecessor. Do not count every file as added at the start of that history.

Ship `repo_index.py`, `imports.cjs` and `swift_refs.swift` together with the pinned TypeScript dependency. A host supplies a verified local Git root, full commit ID and absolute Node executable. The bounded reader writes compact JSON to standard output.

```sh
mkdir -p .local
python3 -I -B repo_index.py /path/to/your/repo "$(git -C /path/to/your/repo rev-parse HEAD)" "$(command -v node)" > .local/map.json
```

| Limit | Default | With `--expanded` |
| --- | ---: | ---: |
| First-parent commits | 100 | 100 |
| Distinct paths across history | 12,000 | 60,000 |
| File entries across commits | 90,000 | 240,000 |
| Links across commits | 130,000 | 300,000 |
| Source bytes per blob | 512 KiB | 1 MiB |
| Total source bytes | 24 MiB | 112 MiB |
| JSON size | 6 MiB | 12 MiB |

Both modes keep whole snapshots from the newest backward. Source analysis accepts up to 12,000 distinct blobs. On oversized projects the reader prioritizes application code before vendored trees. It parses at most two 12 MiB batches concurrently and resolves links across batches. The map retains files skipped during analysis. If the current tree cannot fit, the bounded reader exits unsuccessfully. The standalone HTML export retains the full locally available history.

TNCC embeds this reader behind its authenticated **Repo Map** key. The host handles repository identity, temporary GitHub access, process timeouts and response limits. DB-Mapper can run independently.

## Check the reader

```sh
npm ci --ignore-scripts
python3 -m unittest -v test_repo_index
```

The tests create temporary Git repositories. Keep private source data, map exports, screenshots and signing files out of the project.
