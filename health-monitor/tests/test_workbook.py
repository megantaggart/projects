"""Synthetic XLSX ZIP fixtures; no health files or spreadsheet engine required."""

from io import BytesIO
from unittest import TestCase, main
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from healthdb.workbook import read_workbook


def package(cells, *, date1904=False, custom_formats="", xfs=None, shared=None, extra=None):
    if xfs is None:
        xfs = '<xf numFmtId="0"/>'
    parts = {
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="doc" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><workbookPr date1904="{int(date1904)}"/><sheets><sheet name="Synthetic" sheetId="1" r:id="sheet1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="sheet1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="external" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink" Target="https://example.invalid/never-follow" TargetMode="External"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:Z100"/><sheetData>{cells}</sheetData></worksheet>',
        "xl/styles.xml": f'<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts>{custom_formats}</numFmts><cellXfs>{xfs}</cellXfs></styleSheet>',
    }
    if shared is not None:
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{shared}</sst>'
    if extra:
        parts.update(extra)
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return output.getvalue()


class WorkbookTests(TestCase):
    def cells(self, raw):
        return read_workbook(raw)["sheets"][0]["rows"][0]["cells"]

    def test_sparse_missing_zero_and_decimal_precision_are_distinct(self):
        workbook = read_workbook(package('<row r="5"><c r="B5"><v>0</v></c><c r="D5"><v>123.123456789012345678901</v></c><c r="F5"/></row>'))
        sheet = workbook["sheets"][0]
        self.assertEqual(sheet["dimension"], "A1:Z100")
        self.assertEqual(sheet["rows"][0]["row_number"], 5)
        cells = sheet["rows"][0]["cells"]
        self.assertNotIn("C", cells)
        self.assertEqual(cells["B"]["value"], "0")
        self.assertEqual(cells["D"]["raw_value"], "123.123456789012345678901")
        self.assertIsNone(cells["F"]["value"])

    def test_shared_and_inline_rich_text_preserve_spaces_not_phonetics(self):
        cells = self.cells(package('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><r><t xml:space="preserve"> inline </t></r><r><t>text</t></r></is></c></row>', shared='<si><r><t xml:space="preserve"> Shared </t></r><r><t>text</t></r><rPh sb="0" eb="2"><t>phonetic</t></rPh></si>'))
        self.assertEqual(cells["A"]["value"], " Shared text")
        self.assertEqual(cells["A"]["raw_value"], "0")
        self.assertEqual(cells["C"]["value"], " inline text")
        self.assertIsNone(cells["C"]["raw_value"])

    def test_cached_formula_boolean_error_and_uncached_formula(self):
        cells = self.cells(package('<row r="1"><c r="A1"><f>1+1</f><v>2.000000000000000001</v></c><c r="B1" t="b"><v>0</v></c><c r="C1" t="e"><f>1/0</f><v>#DIV/0!</v></c><c r="D1"><f>HYPERLINK("https://example.invalid","x")</f></c></row>'))
        self.assertEqual(cells["A"]["formula"], "1+1")
        self.assertEqual(cells["A"]["value"], "2.000000000000000001")
        self.assertEqual(cells["B"]["value"], "FALSE")
        self.assertEqual(cells["B"]["raw_value"], "0")
        self.assertEqual(cells["C"]["value"], "#DIV/0!")
        self.assertEqual(cells["C"]["type"], "e")
        self.assertIsNone(cells["D"]["value"])
        self.assertIn("HYPERLINK", cells["D"]["formula"])

    def test_1900_epoch_date_only_and_fictitious_leap_day(self):
        cells = self.cells(package('<row r="1"><c r="A1" s="1"><v>1.75</v></c><c r="B1" s="1"><v>59</v></c><c r="C1" s="1"><v>60</v></c><c r="D1" s="1"><v>61</v></c></row>', xfs='<xf numFmtId="0"/><xf numFmtId="14"/>'))
        self.assertEqual(cells["A"]["date_value"], "1900-01-01")
        self.assertEqual(cells["B"]["date_value"], "1900-02-28")
        self.assertEqual(cells["C"]["type"], "date_error")
        self.assertIn("fictitious", cells["C"]["date_error"])
        self.assertIsNone(cells["C"]["date_value"])
        self.assertEqual(cells["C"]["raw_value"], "60")
        self.assertEqual(cells["D"]["date_value"], "1900-03-01")

    def test_1904_epoch_and_minute_display_rounding(self):
        raw = package('<row r="1"><c r="A1" s="1"><v>0</v></c><c r="B1" s="2"><v>1.5006944444444444</v></c></row>', date1904=True, custom_formats='<numFmt numFmtId="164" formatCode="dd/mm/yyyy hh:mm"/>', xfs='<xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/>')
        result = read_workbook(raw)
        self.assertTrue(result["date1904"])
        cells = result["sheets"][0]["rows"][0]["cells"]
        self.assertEqual(cells["A"]["date_value"], "1904-01-01")
        self.assertEqual(cells["B"]["date_value"], "1904-01-02T12:01")
        self.assertEqual(cells["B"]["raw_value"], "1.5006944444444444")

    def test_seconds_fraction_time_only_and_elapsed_formats(self):
        cells = self.cells(package('<row r="1"><c r="A1" s="1"><v>61.5</v></c><c r="B1" s="2"><v>0.5</v></c><c r="C1" s="3"><v>2.5</v></c></row>', custom_formats='<numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss.000"/>', xfs='<xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="20"/><xf numFmtId="46"/>'))
        self.assertEqual(cells["A"]["date_value"], "1900-03-01T12:00:00.000")
        self.assertEqual(cells["B"]["date_value"], "12:00")
        self.assertEqual(cells["C"]["date_value"], "60:00:00")

    def test_quoted_units_are_not_mistaken_for_dates(self):
        cells = self.cells(package('<row r="1"><c r="A1" s="1"><v>123.40</v></c><c r="B1" s="2"><v>0.125</v></c></row>', custom_formats='<numFmt numFmtId="164" formatCode="0.00 &quot;mmol/L&quot;"/><numFmt numFmtId="165" formatCode="[Red]0.00%"/>', xfs='<xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="165"/>'))
        self.assertIsNone(cells["A"]["date_value"])
        self.assertIsNone(cells["B"]["date_value"])
        self.assertEqual(cells["A"]["value"], "123.40")

    def test_date_overflow_nonfinite_and_excess_precision_remain_raw_errors(self):
        cells = self.cells(package('<row r="1"><c r="A1" s="1"><v>1E999999999</v></c><c r="B1" s="1"><v>NaN</v></c><c r="C1" s="2"><v>61</v></c></row>', custom_formats='<numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss.0000000000"/>', xfs='<xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/>'))
        for cell in cells.values():
            self.assertEqual(cell["type"], "date_error")
            self.assertIsNone(cell["date_value"])
            self.assertIsNotNone(cell["raw_value"])

    def test_missing_coordinates_can_be_inferred_without_dense_rows(self):
        cells = self.cells(package('<row><c><v>1</v></c><c r="E1"><v>2</v></c><c><v>3</v></c></row>'))
        self.assertEqual(list(cells), ["A", "E", "F"])

    def test_external_worksheet_is_rejected_not_followed(self):
        rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="sheet1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="https://example.invalid/sheet.xml" TargetMode="External"/></Relationships>'
        with self.assertRaisesRegex(ValueError, "External"):
            read_workbook(package("", extra={"xl/_rels/workbook.xml.rels": rels}))

    def test_archive_and_xml_resource_limits(self):
        with patch("healthdb.workbook.MAX_MEMBERS", 1):
            with self.assertRaisesRegex(ValueError, "archive limits"):
                read_workbook(package(""))
        with patch("healthdb.workbook.MAX_MEMBER_BYTES", 10):
            with self.assertRaisesRegex(ValueError, "Oversized"):
                read_workbook(package(""))
        with patch("healthdb.workbook.MAX_CELLS", 1):
            with self.assertRaisesRegex(ValueError, "cell count"):
                read_workbook(package('<row r="1"><c r="A1"><v>0</v></c><c r="B1"><v>0</v></c></row>'))
        with self.assertRaisesRegex(ValueError, "document types"):
            read_workbook(package("", extra={"xl/sharedStrings.xml": '<!DOCTYPE sst [<!ENTITY x "expand">]><sst><si><t>&x;</t></si></sst>'}))

    def test_invalid_coordinate_and_shared_string_index_are_visible_errors(self):
        with self.assertRaisesRegex(ValueError, "coordinate"):
            read_workbook(package('<row r="1"><c r="A2"><v>1</v></c></row>'))
        with self.assertRaisesRegex(ValueError, "shared string"):
            read_workbook(package('<row r="1"><c r="A1" t="s"><v>2</v></c></row>', shared='<si><t>one</t></si>'))


if __name__ == "__main__":
    main()
