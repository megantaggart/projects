from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from usb_backup_coverage import boundaries, check_manifest


class NewSourceCoverage(unittest.TestCase):
    def test_split_parent_boundaries_include_root_and_all_ancestors(self):
        self.assertEqual(boundaries(["media/a", "media/b", "documents"]), [(), ("media",)])

    def test_existing_assigned_tree_needs_no_new_assignment(self):
        tree = {(): [("media", False), ("documents", False)], ("media",): [("a", False), ("b", False)]}
        self.assertEqual(check_manifest({"source_paths": ["media/a", "media/b", "documents"]}, tree.__getitem__), [])

    def test_new_root_and_split_parent_children_are_reported(self):
        tree = {(): [("media", False), ("new-folder", False)],
                ("media",): [("a", False), ("new-series", False), ("external-link", True)]}
        self.assertEqual(check_manifest({"source_paths": ["media/a"]}, tree.__getitem__),
                         ["new-folder", "media/new-series"])


if __name__ == "__main__": unittest.main()
