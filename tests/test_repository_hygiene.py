"""Source-tree checks only: no server import, solver run or database writes."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RepositoryHygieneTests(unittest.TestCase):
    def test_render_uses_actual_repository_root(self):
        blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
        self.assertNotRegex(blueprint, r"(?m)^\s*rootDir:")
        self.assertIn("dockerfilePath: ./Dockerfile", blueprint)
        self.assertIn("dockerContext: .", blueprint)
        self.assertTrue((ROOT / "Dockerfile").is_file())
        self.assertTrue((ROOT / "app.py").is_file())
        deployment_doc = (ROOT / "deploy/RENDER.md").read_text(encoding="utf-8")
        self.assertIn("| Root Directory | 留空", deployment_doc)
        self.assertIn("配置文件路径选 `render.yaml`", deployment_doc)

    def test_private_state_and_generated_outputs_are_ignored(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for pattern in ["/var/", ".venv*/", "__pycache__/", "*.py[cod]",
                        "/cpp_engine/bin/", "/cpp_engine/.toolchain-cache/",
                        ".env", ".env.*", "!.env.example", "*.sqlite3*"]:
            self.assertIn(pattern, ignored)

    def test_literal_runtime_static_references_still_resolve(self):
        files = [ROOT / "static/index.html", ROOT / "static/styles.css"]
        files += list((ROOT / "static/css").glob("*.css"))
        files += list((ROOT / "static/js").glob("*.js"))
        count = 0
        for source in files:
            text = source.read_text(encoding="utf-8")
            for path in re.findall(r"/static/[^\s\"'`<>\)]+", text):
                if "$" in path or "{" in path:
                    continue  # variable references are covered by gallery/module tests
                candidate = ROOT / path.lstrip("/")
                self.assertTrue(candidate.exists(), f"{source.name}: missing {path}")
                count += 1
        self.assertGreater(count, 20)

    def test_deleted_files_are_unused_and_recovery_list_is_precise(self):
        manifest = ROOT / "docs/cleanup/2026-10-08-removed-files.txt"
        deleted = manifest.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(deleted), 94)
        self.assertEqual(len(deleted), len(set(deleted)))
        self.assertTrue(all(path.startswith("static/") for path in deleted))
        for path in deleted:
            self.assertFalse((ROOT / path).exists(), path)
        self.assertTrue((ROOT / "static/js/asset-visuals.js").is_file())
        self.assertTrue((ROOT / "static/js/engineering-symbols.js").is_file())
        self.assertTrue((ROOT / "cpp_engine/third_party/boost/json.hpp").is_file())


if __name__ == "__main__":
    unittest.main()
