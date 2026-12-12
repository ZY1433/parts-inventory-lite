"""只在内存中提取 XLSX 第一张工作表的 BOM 三列。"""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError


MAX_BYTES = 8 * 1024 * 1024
ROW_LIMIT = 300
FIELDS = ("Comment", "Designator", "Footprint")


class _BomError(ValueError):
    pass


class _Tree(ET.TreeBuilder):
    """拒绝 DTD，并限制小 XML 标签大量展开时的内存占用。"""

    def __init__(self):
        super().__init__()
        self.remaining = 250_000

    def doctype(self, name, pubid, system):
        raise ValueError

    def start(self, tag, attrs):
        self.remaining -= 1
        if self.remaining < 0:
            raise ValueError
        return super().start(tag, attrs)


def _xml(book: ZipFile, path: str) -> ET.Element:
    info = book.getinfo(path)
    if info.file_size > MAX_BYTES or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED):
        raise ValueError
    return ET.fromstring(book.read(info), parser=ET.XMLParser(target=_Tree()))


def _first_sheet(book: ZipFile) -> ET.Element:
    # 工作簿中的显示顺序不一定与 sheet1.xml、sheet2.xml 的编号相同。
    sheet = _xml(book, "xl/workbook.xml").find("{*}sheets/{*}sheet")
    if sheet is not None:
        rid = next((v for k, v in sheet.items() if k.endswith("}id")), None)
        for rel in _xml(book, "xl/_rels/workbook.xml.rels"):
            if rid and rel.get("Id") == rid and rel.get("TargetMode", "Internal") == "Internal":
                path = rel.get("Target", "").removeprefix("/xl/")
                if path.startswith("worksheets/") and ".." not in path:
                    return _xml(book, "xl/" + path)
    raise ValueError


def _text(element: ET.Element) -> str:
    # 包括富文本分段，但不带入拼音标注等附加内容。
    nodes = element.findall("{*}t") or element.findall("{*}r/{*}t")
    return "".join(node.text or "" for node in nodes).strip()


def _value(cell: ET.Element, strings: list[str]) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        inline = cell.find("{*}is")
        return "" if inline is None else _text(inline)
    # 只读已存储的值，不计算公式。
    value = cell.findtext("{*}v", "").strip()
    if kind == "s" and value:
        if not value.isdecimal():
            raise ValueError
        return strings[int(value)]
    return value


def _cells(row: ET.Element):
    for i, cell in enumerate(row.iterfind("{*}c")):
        ref = cell.get("r")
        yield (ref.rstrip("0123456789") if ref else i), cell


def _extract(sheet: ET.Element, strings: list[str]) -> dict:
    rows = sheet.iterfind("{*}sheetData/{*}row")
    header = next(rows, ET.Element("row"))
    columns = {}
    for col, cell in _cells(header):
        name = _value(cell, strings).lower().replace(" ", "").replace("_", "")
        columns[name] = col
    if "comment" not in columns and "name" in columns:
        columns["comment"] = columns["name"]
    selected = {columns[key.lower()]: key for key in FIELDS if key.lower() in columns}
    if len(selected) != len(FIELDS):
        raise _BomError("BOM 首行需要 Comment（或 Name）、Designator 和 Footprint 三列。")

    preview = []
    total = 0
    chars = 0
    for row in rows:
        record = dict.fromkeys(FIELDS, "")
        for col, cell in _cells(row):
            if col in selected:
                record[selected[col]] = _value(cell, strings)
        if any(record.values()):
            total += 1
            if total <= ROW_LIMIT:
                chars += sum(map(len, record.values()))
                if chars > 100_000:
                    raise _BomError("BOM 预览内容超过 10 万字符，请拆分工作表。")
                preview.append(record)
    if not preview:
        raise _BomError("BOM 中没有可用的元件数据。")
    return {"rows": preview, "total": total}


def parse_bom(data: bytes) -> dict:
    """保留最多 300 行可用数据。解析错误不回显工作簿内容或文件路径。"""
    if not data or len(data) > MAX_BYTES:
        raise ValueError("请选择非空且不超过 8 MiB 的 XLSX 文件。")
    try:
        with ZipFile(BytesIO(data)) as book:
            if sum(f.file_size for f in book.infolist()) > 4 * MAX_BYTES:
                raise _BomError("BOM 解压后超过 32 MiB，请精简工作簿。")
            strings = []
            if "xl/sharedStrings.xml" in book.namelist():
                strings = [_text(si) for si in _xml(book, "xl/sharedStrings.xml")]
            return _extract(_first_sheet(book), strings)
    except _BomError:
        raise
    except (BadZipFile, ET.ParseError, EOFError, LookupError, OSError, RuntimeError,
            ValueError, OverflowError, ZlibError):
        raise ValueError("无法读取 BOM，请检查 XLSX 文件是否完整、未加密且大小合适。") from None
