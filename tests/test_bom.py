import unittest
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import bom


def workbook(rows, *, shared="", mode="Internal", preamble=""):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as book:
        book.writestr("xl/workbook.xml", """
            <workbook xmlns:r="urn:rel"><sheets>
              <sheet r:id="first"/><sheet r:id="other"/>
            </sheets></workbook>""")
        book.writestr("xl/_rels/workbook.xml.rels", f"""
            <Relationships>
              <Relationship Id="other" Target="worksheets/sheet1.xml"/>
              <Relationship Id="first" Target="worksheets/sheet2.xml" TargetMode="{mode}"/>
            </Relationships>""")
        book.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
        book.writestr("xl/worksheets/sheet2.xml",
                      f'{preamble}<worksheet xmlns="urn:test"><sheetData>{rows}</sheetData></worksheet>')
        if shared:
            book.writestr("xl/sharedStrings.xml", f"<sst>{shared}</sst>")
    return stream.getvalue()


HEADER = """<row>
    <c r="A1" t="inlineStr"><is><t>Name</t></is></c>
    <c r="B1" t="inlineStr"><is><t> Designator </t></is></c>
    <c r="AA1" t="inlineStr"><is><t>FOOT_PRINT</t></is></c>
</row>"""


class BomTests(unittest.TestCase):
    def test_first_sheet_sparse_and_private_columns(self):
        data = workbook(HEADER + """
            <row><c r="K2"><v>private</v></c></row>
            <row><c r="A3" t="s"><v>0</v></c>
              <c r="K3"><v>private</v></c>
              <c r="AA3" t="inlineStr"><is><t>0603</t></is></c>
            </row>""", shared="<si><r><t> 10</t></r><r><t>kΩ </t></r></si>")
        self.assertEqual(bom.parse_bom(data), {
            "rows": [{"Comment": "10kΩ", "Designator": "", "Footprint": "0603"}],
            "total": 1,
        })

    def test_comment_preferred_and_preview_limited(self):
        header = HEADER.replace("</row>", '<c r="C1" t="s"><v>0</v></c></row>')
        rows = "".join(f'<row><c r="A{i}"><v>0</v></c><c r="C{i}"><v>{i}</v></c></row>'
                       for i in range(2, 303))
        result = bom.parse_bom(workbook(header + rows, shared="<si><t>Comment</t></si>"))
        self.assertEqual(result["total"], 301)
        self.assertEqual(len(result["rows"]), 300)
        self.assertEqual(result["rows"][-1]["Comment"], "301")

    def test_invalid_and_external_data_rejected(self):
        body = HEADER + '<row><c r="B2"><v>R1</v></c></row>'
        for data in [b"private", workbook("<row/>"), workbook(HEADER),
                     workbook(body, mode="External"),
                     workbook(body, preamble='<!DOCTYPE worksheet [<!ENTITY x "private">]>'),
                     workbook(HEADER + '<row><c r="A2" t="s"><v>999</v></c></row>'),
                     workbook(body, shared=" " * bom.MAX_BYTES)]:
            with self.assertRaises(ValueError) as error:
                bom.parse_bom(data)
            self.assertNotIn("private", str(error.exception))
