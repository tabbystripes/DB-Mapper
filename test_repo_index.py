import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import repo_index


class IndexTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="map fixture ")
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.check_output([
            "git", "-C", str(self.repo), "-c", "core.hooksPath=/dev/null",
            "-c", "user.name=Mapper", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", *args
        ]).strip().decode()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def make(self, ref="HEAD"):
        return repo_index.make_history(self.repo, ref, "Example", bounded=True)

    def files(self, **items):
        for name, text in items.items():
            file = self.repo / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)

    @staticmethod
    def links(data, revision=-1):
        paths = data["paths"]
        return {(paths[a], paths[b]) for a, b in data["commits"][revision]["links"]}

    @unittest.skipUnless(shutil.which("node") and (Path(__file__).parent / "node_modules/typescript").is_dir(),
                         "Run npm ci to test TypeScript, CommonJS and Vue support")
    def test_script_edges_are_static_scoped_and_revision_specific(self):
        self.files(**{
            "src/home.tsx": "import type { T } from './api.js'; export * from './widget'; const view = <div/>;",
            "src/api.ts": "export interface T {}",
            "src/widget/index.tsx": "export const i=1;",
            "src/engine.cjs": "const a=require('./api.ts'); require(x); require('./' + x); throw Error('private');",
            "src/local.js": "function f(require){ return require('./api.ts'); }",
            "src/alias.ts": "import '@/api'; import('other'); /* import './api.ts'; */",
            "src/example.vue": "<template>require('./api.ts')</template>\n<script setup lang='ts'>import './engine.cjs'</script>",
            "src/a.ts": "export * from './same'",
            "src/same.ts": "", "src/same.js": "",
        })
        self.commit("source")
        self.files(**{"src/api.js": "export const api = true", "src/widget.ts": "export const button = 1"})
        self.commit("add exact and unambiguous choices")
        data = self.make()
        shared = {("src/engine.cjs", "src/api.ts"), ("src/example.vue", "src/engine.cjs")}
        self.assertEqual(self.links(data, 0), shared | {("src/home.tsx", "src/api.ts"),
                                                       ("src/home.tsx", "src/widget/index.tsx")})
        self.assertEqual(self.links(data), shared | {("src/home.tsx", "src/api.js"),
                                                     ("src/home.tsx", "src/widget.ts")})
        self.assertNotIn("private", json.dumps(data))

    def test_python_and_native_references_use_syntax_and_never_follow_files(self):
        self.files(**{
            "pkg/core.py": "from . import config\nfrom shared.helpers import write\nraise SystemExit(9)\n",
            "pkg/config.py": "# import ignored\ns = 'from shared import helpers'\n",
            "shared/helpers.py": "", "ignored.py": "",
            "pkg/broken.py": "if",
            "engine/Game.cpp": '#include "Game.h"\n#include <system.h>\n/*\n#include "ignored.h"\n*/\n',
            "engine/Game.h": '#include "../common.h"\n', "common.h": "", "system.h": "", "ignored.h": "",
        })
        (self.repo / "not-a-source.py").symlink_to("pkg/core.py")
        self.commit("different languages")
        data = self.make()
        self.assertEqual(self.links(data), {("pkg/core.py", "pkg/config.py"), ("pkg/core.py", "shared/helpers.py"),
                                           ("engine/Game.cpp", "engine/Game.h"), ("engine/Game.h", "common.h")})
        self.assertEqual(data["commits"][0]["skipped"], [data["paths"].index("pkg/broken.py")])

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift type names need Xcode with SwiftParser")
    def test_swift_references_are_unique_within_one_folder_and_commit(self):
        self.files(**{
            "App/Food.swift": "struct Food { struct Nested {} }; private struct Secret {}",
            "App/Detail.swift": 'let apple = Food(); let label = "NotUsed()"; // NotUsed()\n',
            "App/Names.swift": "struct NotUsed {}; var note: Secret?; let a = Nested()",
            "Other/Also.swift": "struct Food {}; let a: NotUsed?",
        })
        self.commit("one definition")
        self.files(**{"App/Collision.swift": "struct Food {}"})
        self.commit("ambiguous")
        data = self.make()
        self.assertEqual(self.links(data, 0), {("App/Detail.swift", "App/Food.swift")})
        self.assertEqual(self.links(data), set())
        self.assertNotIn("NotUsed", json.dumps(data))

    def test_expansion_preserves_whole_trees_and_requests_only_code_objects(self):
        self.files(**{"game.uasset": "binary", "readme.md": "# notes", "code.py": "pass", "code-copy.py": "pass"})
        (self.repo / "symlink.js").symlink_to("readme.md")
        self.commit("city")
        calls = []
        with patch.object(repo_index, "MAX_PATHS", 3):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                self.make()
            data = repo_index.make_history(self.repo, "HEAD", "", bounded=True, expanded=True, prepare_sources=calls.append)
        self.assertEqual(len(data["commits"][0]["entries"]), 5)
        self.assertEqual(calls, [[self.git("rev-parse", "HEAD:code.py").encode()]])

    def test_source_batches_preserve_links_and_favor_project_code(self):
        self.files(**{".repos/lib.py": "pass\n", "lib.py": "count = 1\n", "app.py": "import lib\n"})
        self.commit("imports")
        with patch.object(repo_index, "SOURCE_BATCH", 11), patch.object(repo_index, "MAX_SOURCES", 11), \
                patch.object(repo_index, "EXPANDED_SOURCES", 21):
            normal = self.make()
            wide = repo_index.make_history(self.repo, "HEAD", "sample", bounded=True, expanded=True)
        self.assertEqual(self.links(normal), set())
        self.assertEqual(self.links(wide), {("app.py", "lib.py")})
        self.assertEqual(wide["paths"], normal["paths"])
        self.assertEqual(wide["commits"][-1]["skipped"], [wide["paths"].index(".repos/lib.py")])

    def test_first_parent_whole_snapshots_and_mode_changes(self):
        item = self.repo / "original"
        item.write_text("one")
        first = self.commit("original")
        self.git("checkout", "-qb", "side")
        (self.repo / "side").write_text("only on the side")
        self.commit("side revision")
        self.git("checkout", "-q", "main")
        item.chmod(0o755)
        self.commit("mode")
        self.git("merge", "--no-ff", "-qm", "merge", "side")
        item.rename(self.repo / "renamed")
        self.commit("rename")
        data = self.make()
        self.assertEqual([c["subject"] for c in data["commits"]], ["original", "mode", "merge", "rename"])
        old = data["paths"].index("original")
        versions = [dict(c["entries"]).get(old) for c in data["commits"]]
        self.assertNotEqual(versions[0], versions[1])
        self.assertEqual(versions[1], versions[2])
        self.assertIsNone(versions[3])
        self.assertEqual(self.make(first)["paths"], ["original"])
        with patch.object(repo_index, "MAX_COMMITS", 2):
            recent = self.make()
        self.assertTrue(recent["limited"])
        self.assertEqual([c["subject"] for c in recent["commits"]], ["merge", "rename"])
        with patch.object(repo_index, "MAX_ENTRIES", 2):
            recent = self.make()
        self.assertEqual(len(recent["commits"]), 1)
        self.assertEqual(len(recent["commits"][0]["entries"]), 2)

    @unittest.skipUnless(shutil.which("node"), "Static ESM analysis needs Node")
    def test_exact_links_skip_limits_and_never_execute(self):
        (self.repo / "src").mkdir()
        (self.repo / "src/start.js").write_text(
            "import '../other%20file.js?x';export * from '../other%20file.js';"
            "import 'package';import('./dynamic.js');throw Error('private');"
        )
        (self.repo / "src/dynamic.js").write_text("")
        (self.repo / "other file.js").write_text("export const a=1;")
        (self.repo / "broken.js").write_text("invalid script")
        (self.repo / "link.js").symlink_to("other file.js")
        first = self.commit("start")
        (self.repo / "other file.js").unlink()
        self.commit("delete")
        (self.repo / "untracked").write_text("outside")
        result = self.make()
        index = result["paths"].index
        a, b = result["commits"]
        self.assertEqual(a["links"], [(index("src/start.js"), index("other file.js"))])
        self.assertEqual(b["links"], [])
        self.assertEqual(a["skipped"], [index("broken.js")])
        self.assertEqual(b["symlinks"], [index("link.js")])
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("untracked", result["paths"])
        with patch.object(repo_index, "MAX_BLOB", 50):
            small = self.make(first)
        self.assertIn(small["paths"].index("src/start.js"), small["commits"][0]["skipped"])

    def test_html_is_inert_and_unicode_paths_round_trip(self):
        path = "📁 file\nwith a tab\t.md"
        (self.repo / path).write_text("private content")
        self.commit("message </script><script>unexpected()</script>")
        (self.repo / path).write_text("changed locally")
        target = self.repo / "export.html"
        subprocess.check_call(["python3", str(Path(__file__).with_name("repo_history.py")),
                               str(self.repo), str(target), "--focus", path], stdout=subprocess.DEVNULL)
        html = target.read_text()
        self.assertNotIn("private content", html)
        self.assertNotIn("changed locally", html)
        self.assertNotIn("</script><script>unexpected", html)
        self.assertIn('"focus":0', html)
        self.assertEqual(self.make()["paths"], [path])

    def test_server_rejects_revision_expressions(self):
        result = subprocess.run(["python3", "-I", str(Path(repo_index.__file__)), str(self.repo),
                                 "HEAD~1", "/usr/bin/node"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
