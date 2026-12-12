"""本地元件库存与中文 CSV 交换格式。"""

import csv
import io
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path


CATEGORIES = ["电阻", "电容", "芯片", "模块", "连接器", "其他"]
SOURCES = ["淘宝", "立创", "其他"]
LOW_STOCK_THRESHOLD = 5
MAX_QUANTITY = 2_147_483_647

FIELDS = {
    "category": "类别",
    "name": "名称",
    "spec": "参数",
    "package": "封装",
    "quantity": "数量",
    "location": "存放位置",
    "source": "购买来源",
    "link": "商品链接",
    "purchase_date": "购买日期",
    "notes": "备注",
}
CSV_COLUMNS = {"id": "编号", **FIELDS, "created_at": "创建时间", "updated_at": "更新时间"}
SELECT_PARTS = f"SELECT {', '.join(CSV_COLUMNS)} FROM parts"


class StalePart(Exception):
    """其他页面已更改或删除此记录。"""


def _integer(value: object) -> int:
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,10}", value.strip()):
        value = int(value)
    if type(value) is not int or abs(value) > MAX_QUANTITY:
        raise ValueError(f"数量必须是整数，最大为 {MAX_QUANTITY}。")
    return value


def normalize_part(item: dict) -> dict:
    """只接收可编辑字段，不允许导入时指定数据库编号或时间戳。"""
    if not isinstance(item, dict):
        raise ValueError("元件记录格式不正确。")
    part = {}
    for key, title in FIELDS.items():
        value = item.get(key)
        if key == "quantity":
            part[key] = _integer(value)
            if part[key] < 0:
                raise ValueError("数量不能小于零。")
            continue
        if value is None:
            value = ""
        if not isinstance(value, str) or len(value) > 10_000 or re.search(r"[\0\ud800-\udfff]", value):
            raise ValueError(f"{title}必须是 10000 字以内的文本。")
        part[key] = value.strip()
    if not part["name"]:
        raise ValueError("名称不能为空。")
    if part["category"] not in CATEGORIES:
        part["category"] = "其他"
    if part["source"] not in SOURCES:
        part["source"] = "其他"
    return part


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


class Inventory:
    def __init__(self, path: Path | str):
        self.path = path
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS parts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL, name TEXT NOT NULL, spec TEXT, package TEXT,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    location TEXT, source TEXT, link TEXT, purchase_date TEXT, notes TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                )
            """)

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def all(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(SELECT_PARTS + " ORDER BY updated_at DESC, id DESC")
            return [dict(row) for row in rows]

    def add(self, items: list[dict]) -> int:
        if not isinstance(items, list) or not items:
            raise ValueError("没有可导入的元件。")
        now = _now()
        with self._connect() as db:
            db.executemany(
                f"INSERT INTO parts ({', '.join(FIELDS)}, created_at, updated_at) "
                f"VALUES ({', '.join(':' + key for key in FIELDS)}, :now, :now)",
                ({**normalize_part(item), "now": now} for item in items),
            )
        return len(items)

    def _change(self, part_id: int, sql: str, *, original=None, **params) -> None:
        if type(part_id) is not int or not 0 < part_id < 2**63:
            raise ValueError("元件编号不正确。")
        with self._connect() as db:
            if original is not None:
                # 旧数据库的更新时间精度只有秒，比较整行并锁定到写入完成。
                db.execute("BEGIN IMMEDIATE")
                current = db.execute(SELECT_PARTS + " WHERE id = ?", (part_id,)).fetchone()
                if current is None or dict(current) != original:
                    raise StalePart
            result = db.execute(sql, {**params, "id": part_id, "now": _now()})
            if not result.rowcount:
                if db.execute("SELECT 1 FROM parts WHERE id = ?", (part_id,)).fetchone():
                    raise ValueError(f"库存数量不能超过 {MAX_QUANTITY}。")
                raise LookupError("找不到该元件，请刷新库存。")

    def update(self, part_id: int, item: dict, *, original: dict) -> None:
        fields = ", ".join(f"{key} = :{key}" for key in FIELDS)
        self._change(
            part_id,
            f"UPDATE parts SET {fields}, updated_at = :now WHERE id = :id",
            original=original,
            **normalize_part(item),
        )

    def adjust(self, part_id: int, delta: int) -> None:
        delta = _integer(delta)
        if not delta:
            raise ValueError("调整数量不能为零。")
        self._change(
            part_id,
            """UPDATE parts SET quantity = MAX(0, quantity + :delta), updated_at = :now
               WHERE id = :id AND quantity + :delta <= :maximum""",
            delta=delta,
            maximum=MAX_QUANTITY,
        )

    def delete(self, part_id: int, *, original: dict) -> None:
        self._change(part_id, "DELETE FROM parts WHERE id = :id", original=original)


# 让表格软件按文本读取潜在公式。原本以单引号开头的值也转义，便于往返。
def _needs_quote(value: str) -> bool:
    return value.lstrip().startswith(("=", "+", "-", "@", "'", "＝", "＋", "－", "＠"))


def csv_bytes(items: list[dict]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_COLUMNS.values())
    for item in items:
        cells = [item.get(key, "") for key in CSV_COLUMNS]
        writer.writerow("'" + v if isinstance(v, str) and _needs_quote(v) else v for v in cells)
    return output.getvalue().encode("utf-8-sig")


def parse_csv(data: bytes) -> list[dict]:
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        headers = [title.strip() for title in next(reader, [])]
        if not {"类别", "名称", "数量"}.issubset(headers):
            raise ValueError("CSV 必须包含类别、名称、数量三列。")
        if len(set(headers)) != len(headers):
            raise ValueError("CSV 列名不能重复。")
        items = []
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(headers):
                raise ValueError(f"CSV 第 {reader.line_num} 行与表头列数不同。")
            row = dict(zip(headers, cells))
            item = {}
            for key, title in FIELDS.items():
                value = row.get(title, "")
                if value.startswith("'") and _needs_quote(value[1:]):
                    value = value[1:]
                item[key] = value
            try:
                items.append(normalize_part(item))
            except ValueError as exc:
                raise ValueError(f"CSV 第 {reader.line_num} 行有误，{exc}") from exc
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("无法解析 CSV，请检查文件格式和 UTF-8 编码。") from exc
    if not items:
        raise ValueError("CSV 没有可导入的元件。")
    return items
