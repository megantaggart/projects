"""Path-boundary regression without executing or authenticating the API probe."""
import ast
from pathlib import Path, PurePosixPath
import unittest

source = Path(__file__).resolve().parents[1] / "tools/qbittorrent_local_probe.py"
tree = ast.parse(source.read_text())
function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "within_downloads")
namespace = {"PurePosixPath": PurePosixPath}
exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)


class DownloadPaths(unittest.TestCase):
    def test_exact_mount_and_descendants_only(self):
        for path in ("/downloads", "/downloads/", "/downloads/a/file"):
            self.assertTrue(namespace["within_downloads"](path))
        for path in ("/downloads2", "/downloads-old/file", "/downloads/../outside", "downloads/file", "/download", "\\downloads\\file", ""):
            self.assertFalse(namespace["within_downloads"](path))


if __name__ == "__main__":unittest.main()
