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
