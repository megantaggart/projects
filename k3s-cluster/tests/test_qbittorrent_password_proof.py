"""An API bypass must never be reported as a proven password login."""
import ast
from pathlib import Path
import unittest

source = Path(__file__).resolve().parents[1] / "tools" / "qbittorrent_local_probe.py"
tree = ast.parse(source.read_text())
function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "password_login_proven")
namespace = {}
exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)

class PasswordProof(unittest.TestCase):
    def test_only_denied_prelogin_followed_by_usable_login_proves_password(self):
        probe = namespace["password_login_proven"]
        for denied in (401, 403):self.assertTrue(probe(denied, True, True))
        for other in (200, 204, 302, 500, None):self.assertFalse(probe(other, True, True))
        self.assertFalse(probe(401, False, True))
        self.assertFalse(probe(401, True, False))
