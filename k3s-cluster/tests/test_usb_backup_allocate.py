"""Synthetic disjoint folder allocation with exact capacity limits."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from usb_backup_allocate import allocate


class CapacityAllocation(unittest.TestCase):
    def test_every_unit_is_assigned_once_within_unequal_budgets(self):
        units = [{"path": "library/large", "bytes": 80}, {"path": "library/small", "bytes": 30},
                 {"path": "documents", "bytes": 20}, {"path": "empty", "bytes": 0}]
        result = allocate(units, [{"disk_id": "a", "budget_bytes": 90}, {"disk_id": "b", "budget_bytes": 60}])
        self.assertEqual(sorted(p for disk in result for p in disk["source_paths"]), sorted(u["path"] for u in units))
        self.assertEqual(sum(d["assigned_bytes"] for d in result), 130)
        self.assertTrue(all(d["assigned_bytes"] <= d["budget_bytes"] for d in result))

    def test_file_or_folder_cannot_be_split_across_disks(self):
        with self.assertRaises(ValueError):
            allocate([{"path": "large", "bytes": 101}], [{"disk_id": "a", "budget_bytes": 100}, {"disk_id": "b", "budget_bytes": 100}])

    def test_overlapping_units_and_duplicate_disks_are_refused(self):
        for paths in (("a", "a/b"), ("a", "a")):
            with self.assertRaises(ValueError):
                allocate([{"path": p, "bytes": 1} for p in paths], [{"disk_id": "a", "budget_bytes": 5}])
        with self.assertRaises(ValueError):
            allocate([{"path": "a", "bytes": 1}], [{"disk_id": "a", "budget_bytes": 5}] * 2)

    def test_path_traversal_and_invalid_sizes_are_refused(self):
        for path in ("/absolute", "../outside", "a/../b", "a//b", "a\\b"):
            with self.assertRaises(ValueError):
                allocate([{"path": path, "bytes": 1}], [{"disk_id": "a", "budget_bytes": 5}])
        for size in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                allocate([{"path": "a", "bytes": size}], [{"disk_id": "a", "budget_bytes": 5}])


if __name__ == "__main__": unittest.main()
