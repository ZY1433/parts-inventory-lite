import codecs
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from inventory import MAX_QUANTITY, Inventory, csv_bytes, normalize_part, parse_csv


PART = {"category": "电阻", "name": "贴片电阻", "quantity": 8, "package": "0603"}


class InventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "test.db")
        self.store = Inventory(self.path)

    def test_persistence_order_update_and_delete(self):
        self.assertEqual(self.store.add([PART, {**PART, "name": "碳膜电阻"}]), 2)
        latest, first = Inventory(self.path).all()
        self.assertEqual(latest["name"], "碳膜电阻")
        self.assertEqual(first["package"], "0603")
        self.store.update(first["id"], {**first, "quantity": "10", "spec": " 1kΩ "}, original=first)
        self.store.delete(latest["id"], original=latest)
        [edited] = self.store.all()
        self.assertEqual(edited["quantity"], 10)
        self.assertEqual(edited["spec"], "1kΩ")
        self.assertEqual(edited["created_at"], first["created_at"])
        with self.assertRaises(LookupError):
            self.store.adjust(latest["id"], 1)

    def test_batch_rollback(self):
        with self.assertRaises(ValueError):
            self.store.add([PART, {**PART, "name": " "}])
        self.assertEqual(self.store.all(), [])

    def test_atomic_adjust_and_limits(self):
        self.store.add([PART])
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _: self.store.adjust(1, 1), range(12)))
        self.assertEqual(self.store.all()[0]["quantity"], 20)
        self.store.adjust(1, -21)
        self.assertEqual(self.store.all()[0]["quantity"], 0)
        self.store.adjust(1, MAX_QUANTITY)
        with self.assertRaises(ValueError):
            self.store.adjust(1, 1)
        self.assertEqual(self.store.all()[0]["quantity"], MAX_QUANTITY)

    def test_invalid_input(self):
        for quantity in (-1, True, 1.5, "2.1", "1e2", None, MAX_QUANTITY + 1):
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                normalize_part({**PART, "quantity": quantity})
        for name in ("\0", "\ud800", [], None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                normalize_part({**PART, "name": name})


class CsvTests(unittest.TestCase):
    def test_import_chinese_headers(self):
        [item] = parse_csv("类别,名称,数量,封装,购买来源\n电容,电容器,3,0805,商店\n".encode())
        self.assertEqual(item["category"], "电容")
        self.assertEqual(item["quantity"], 3)
        self.assertEqual(item["package"], "0805")
        self.assertEqual(item["source"], "其他")

    def test_spreadsheet_escaping_and_round_trip(self):
        for name in ("=1+1", "+42", "-1", "@A1", "'=1", "'原文"):
            item = normalize_part({**PART, "name": name, "notes": 'a,b\n"c"'})
            data = csv_bytes([item])
            self.assertTrue(data.startswith(codecs.BOM_UTF8))
            self.assertIn(",'" + name + ",", data.decode("utf-8-sig"))
            self.assertEqual(parse_csv(data), [item])

    def test_invalid_csv(self):
        for data in (
            b"\xff",
            "类别,名称\n电容,贴片".encode(),
            "类别,名称,数量,数量\n电容,贴片,1,2".encode(),
            "类别,名称,数量\n电容,贴片,1\n电阻,贴片,负".encode(),
            "类别,名称,数量\n电容,贴片,1,2".encode(),
            '类别,名称,数量\n电容,"贴片,1'.encode(),
            "类别,名称,数量\n".encode(),
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_csv(data)
