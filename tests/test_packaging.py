import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import codepad  # noqa: E402


class Packaging(unittest.TestCase):
    def test_one_version_everywhere(self):
        npm = json.loads((ROOT / "package.json").read_text("utf-8"))["version"]
        pip = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text("utf-8"), re.M)[1]
        self.assertEqual({npm, pip, codepad.__version__}, {codepad.__version__})
        self.assertIn(codepad.__version__, (ROOT / "codepad" / "CHANGELOG.md").read_text("utf-8"))

    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_node_launcher(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "launcher_test.js")], capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
