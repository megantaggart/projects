import copy
import json
from pathlib import Path
import unittest

from healthdb.legacy import parse_legacy
from healthdb.reconcile import compare_workbook


BP = ["Date", "h", "s", "d", "Comments"]
BODY = ["Date", "Weight (kg)", "Fat mass(kg)", "Bone mass(kg)",
        "Muscle mass(kg)", "Hydration(kg)", "Comments"]


def workbook(headers, data):
    rows = []
    for number, values in enumerate([headers] + data, 1):
        cells = {}
        for index, value in enumerate(values):
            cells[chr(65 + index)] = value if isinstance(value, dict) else {"value": value}
        rows.append({"row_number": number, "cells": cells})
    return {"sheets": [{"name": "Synthetic", "rows": rows}]}


def collection(csv_text, name="synthetic", filename="readings.csv"):
    parsed = parse_legacy(Path(filename), csv_text.encode("utf-8"))
    return {"collection_id": name, "observations": parsed["observations"]}


def bp_source(date="03/04/2025 06:07", pulse="71", systolic="121", diastolic="79", name="synthetic"):
    return collection(f"Date,Pulse(bpm),Systolic(mmHg),Diastolic(mmHg),Comments\n{date},{pulse},{systolic},{diastolic},synthetic note\n", name)


def body_source(date="03/04/2025", weight="70", water="30", name="synthetic"):
    return collection("Date,Weight(kg),Fat mass(kg),Lean mass(kg),water mass(kg),bone mass(kg),muscle mass(kg)\n"
                      f"{date},{weight},14,56,{water},3,53\n", name)


class ReconcileTests(unittest.TestCase):
    def compare(self, headers, values, sources):
        result = compare_workbook(workbook(headers, [values]), sources)
        self.assertEqual(result["summary"]["header"], 1)
        self.assertEqual(result["summary"]["total_rows"], 2)
        json.dumps(result)
        return result["rows"][1]

    def test_abbreviations_and_missing_bp_units_never_automerge(self):
        row = self.compare(BP, ["03/04/2025 06:07", "71.00", 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "probable_duplicate")
        match = row["matched_sources"][0]
        self.assertTrue(match["values_match"])
        self.assertTrue(all(c["inferred_mapping"] for c in match["comparisons"]))
        self.assertEqual(match["collection_id"], "synthetic")
        self.assertEqual(match["source_row"], 2)
        self.assertEqual(len(match["record_ids"]), 3)

    def test_direct_explicit_units_match_and_hydration_alias_is_probable(self):
        values = ["03/04/2025", "70.000", "14.0", "3", "53", "30", ""]
        row = self.compare(BODY, values, [body_source()])
        self.assertEqual(row["status"], "probable_duplicate")
        values[5] = ""
        row = self.compare(BODY, values, [body_source(water="")])
        self.assertEqual(row["status"], "already_present")

    def test_date_value_and_day_first_text_preserve_precision(self):
        row = self.compare(BP, [{"value": "45750", "date_value": "2025-04-03"}, 71, 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "date_only_match")
        self.assertEqual(row["measured_at"], "2025-04-03")
        self.assertEqual(row["time_precision"], "day")
        self.assertEqual(row["matched_sources"][0]["time_precision"], "minute")
        row = self.compare(BP, ["03/04/2025 06:07:00", 71, 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "probable_duplicate")
        self.assertEqual(row["time_precision"], "second")

    def test_changed_values_at_same_time_are_conflicts(self):
        row = self.compare(BP, ["03/04/2025 06:07", 71, 122, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "conflict")
        self.assertIn("different_value", row["matched_sources"][0]["reasons"])

    def test_blank_is_not_zero_or_a_partial_match(self):
        row = self.compare(BP, ["03/04/2025 06:07", "", 121, 79, ""], [bp_source(pulse="0")])
        self.assertEqual(row["status"], "conflict")
        self.assertIn("blank_vs_value", row["matched_sources"][0]["reasons"])
        row = self.compare(BP, ["03/04/2025 06:07", 0, 121, 79, ""], [bp_source(pulse="0")])
        self.assertEqual(row["status"], "probable_duplicate")

    def test_formula_cached_numeric_is_reviewed(self):
        row = self.compare(BP, ["03/04/2025 06:07", {"value": 71, "formula": "70+1"}, 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("formula", row["reasons"])

    def test_reader_error_evidence_and_date_formatted_measurements_are_reviewed(self):
        row = self.compare(BP, [{"value": "2025-04-03", "type": "date_error"}, 71, 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("invalid_cell_evidence", row["reasons"])
        row = self.compare(BP, ["03/04/2025 06:07", {"value": "71", "date_value": "1900-03-11"}, 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("date_formatted_measurement", row["reasons"])

    def test_formula_header_does_not_authorize_following_rows(self):
        headers = copy.deepcopy(BP)
        headers[1] = {"value": "h", "formula": '"h"'}
        result = compare_workbook(workbook(headers, [["03/04/2025 06:07", 71, 121, 79, ""]]), [bp_source()])
        self.assertEqual([row["status"] for row in result["rows"]], ["needs_review", "needs_review"])
        self.assertIn("formula_header", result["rows"][1]["reasons"])

    def test_different_comments_prevent_already_present(self):
        row = self.compare(BODY, ["03/04/2025", 70, 14, 3, 53, "", "new synthetic context"], [body_source(water="")])
        self.assertEqual(row["status"], "probable_duplicate")
        self.assertIn("different_comments", row["reasons"])
        self.assertFalse(row["matched_sources"][0]["comments_match"])

    def test_nonnumeric_invalid_dates_and_missing_columns_need_review(self):
        row = self.compare(BP, ["31/02/2025", "unknown", 121, 79, ""], [bp_source()])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["reasons"], ["invalid_date", "nonnumeric_measurement"])
        row = self.compare(["Date", "h", "s"], ["03/04/2025 06:07", 71, 121], [bp_source()])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["missing_columns"], ["d"])

    def test_different_units_never_convert(self):
        source = body_source(water="")
        source["observations"][0].update(metric="Weight(lb)", unit="lb", value="70")
        row = self.compare(BODY, ["03/04/2025", 70, 14, 3, 53, "", ""], [source])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("different_units", row["matched_sources"][0]["reasons"])

    def test_duplicate_collections_are_all_preserved_and_disagreements_surface(self):
        row = self.compare(BP, ["03/04/2025 06:07", 71, 121, 79, ""], [bp_source(name="first"), bp_source(name="second")])
        self.assertEqual(row["status"], "probable_duplicate")
        self.assertEqual([m["collection_id"] for m in row["matched_sources"]], ["first", "second"])
        self.assertIn("multiple_source_rows", row["reasons"])
        row = self.compare(BP, ["03/04/2025 06:07", 71, 121, 79, ""], [bp_source(), bp_source(systolic="122", name="changed")])
        self.assertEqual(row["status"], "conflict")
        self.assertEqual([m["values_match"] for m in row["matched_sources"]], [True, False])

    def test_not_found_does_not_match_unrelated_metrics_or_another_clock_time(self):
        for source in (bp_source(date="04/04/2025 06:07"),
                       bp_source(date="03/04/2025 06:08"),
                       collection("Date,Steps(steps)\n03/04/2025 06:07,100\n")):
            row = self.compare(BP, ["03/04/2025 06:07", 71, 121, 79, ""], [source])
            self.assertEqual(row["status"], "not_found")
            self.assertEqual(row["matched_sources"], [])

    def test_bounds_and_ambiguous_source_metrics_need_review(self):
        source = bp_source(systolic="<121")
        row = self.compare(BP, ["03/04/2025 06:07", 71, 121, 79, ""], [source])
        self.assertEqual(row["status"], "needs_review")
        source = bp_source()
        source["observations"].append(copy.deepcopy(source["observations"][0]))
        row = self.compare(BP, ["03/04/2025 06:07", 71, 121, 79, ""], [source])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("ambiguous_source_metric", row["matched_sources"][0]["reasons"])

    def test_every_row_preserved_and_inputs_unchanged(self):
        book = workbook(BP, [["03/04/2025 06:07", 71, 121, 79, ""], [], ["", "", "", "", "comment only"]])
        sources = [bp_source()]
        originals = copy.deepcopy((book, sources))
        result = compare_workbook(book, sources)
        self.assertEqual([r["row"] for r in result["rows"]], [1, 2, 3, 4])
        self.assertEqual([r["status"] for r in result["rows"]], ["header", "probable_duplicate", "blank", "needs_review"])
        self.assertEqual((book, sources), originals)
        self.assertEqual(result["summary"]["total_rows"], 4)


if __name__ == "__main__":
    unittest.main()
