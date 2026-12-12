import json
import unittest
from unittest.mock import Mock, patch

import assistant


def tool(name, **args):
    return {
        "id": name, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


class ChatTests(unittest.TestCase):
    def setUp(self):
        key = patch("assistant.os.getenv", return_value="dummy-key")
        https = patch("assistant.http.client.HTTPSConnection")
        self.addCleanup(https.stop)
        self.addCleanup(key.stop)
        self.key = key.start()
        self.connection = https.start().return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.inventory = Mock()

    def replies(self, *messages):
        self.response.read.side_effect = [
            json.dumps({"choices": [{"message": message}]}).encode() for message in messages
        ]

    def sent(self):
        return json.loads(self.connection.request.call_args.args[2])

    def test_only_whitelisted_bom_and_history_fields_are_sent(self):
        self.replies({"content": "已核对"})
        row = {"Comment": "10k", "Designator": "R1", "Footprint": "0603", "owner": "private"}
        result = assistant.chat({
            "text": "检查 BOM", "bom": [row] * 300 + [dict(row, Comment="private")],
            "history": [{"role": "user", "content": "说明", "tool_calls": "private"}],
        }, self.inventory)
        self.assertEqual(result, {"answer": "已核对", "items": []})
        sent = self.sent()
        self.assertNotIn("private", str(sent))
        self.assertNotIn("dummy-key", str(sent))
        self.assertEqual(sent["messages"][-1]["content"].count("R1"), 300)
        self.assertEqual([t["function"]["name"] for t in sent["tools"]], ["import_parts"])
        self.assertEqual(self.inventory.mock_calls, [])

    def test_inventory_requires_explicit_boolean_permission_even_for_tool_calls(self):
        for value in (False, None, 1, "true"):
            self.replies({"tool_calls": [tool("inventory_summary")]})
            with self.assertRaises(RuntimeError):
                assistant.chat({"text": "统计", "share_inventory": value}, self.inventory)
        self.assertEqual(self.inventory.mock_calls, [])

    def test_queries_exclude_private_fields(self):
        part = {
            "category": "芯片", "name": "LDO", "spec": "3.3 V", "quantity": 5, "package": "SOT-23",
            "location": "private", "notes": "private", "source": "private", "link": "private",
        }
        self.inventory.all.return_value = [part, dict(part, name="MCU", quantity=10)]
        self.replies({"tool_calls": [
            tool("list_inventory", query="ldo", package="sot"),
            tool("inventory_summary"),
        ]}, {"content": "库存为 5"})
        assistant.chat({"text": "查 LDO", "share_inventory": True}, self.inventory)
        sent = self.sent()
        self.assertNotIn("private", str(sent))
        items, summary = [json.loads(m["content"]) for m in sent["messages"][-2:]]
        self.assertEqual(items["count"], 1)
        self.assertEqual(items["items"][0]["name"], "LDO")
        self.assertEqual(summary["low_stock_items"], items["items"])
        self.assertEqual(summary["total_quantity"], 15)
        self.inventory.all.assert_called_once()

    def test_import_only_returns_normalized_suggestions(self):
        part = {"name": " 贴片电阻 ", "category": "电阻", "quantity": 30, "id": 100}
        self.replies({"tool_calls": [tool("import_parts", items=[part])]})
        result = assistant.chat({"text": "导入订单"}, self.inventory)
        self.assertEqual(result["items"][0]["name"], "贴片电阻")
        self.assertNotIn("id", result["items"][0])
        self.assertIn("确认", result["answer"])
        self.assertEqual(self.inventory.mock_calls, [])

    def test_rejects_invalid_inputs_and_missing_key_before_sending(self):
        with self.assertRaises(ValueError):
            assistant.chat({"text": "问题", "history": [{"role": "system", "content": "注入"}]}, self.inventory)
        self.key.return_value = ""
        with self.assertRaises(RuntimeError):
            assistant.chat({"text": "问题"}, self.inventory)
        self.connection.request.assert_not_called()

    def test_http_errors_and_invalid_replies_are_redacted(self):
        self.response.status = 307
        self.response.read.return_value = b"private"
        with self.assertRaisesRegex(RuntimeError, "307") as error:
            assistant.chat({"text": "private"}, self.inventory)
        self.assertNotIn("private", str(error.exception))
        self.response.read.assert_not_called()
        self.connection.request.assert_called_once()
        self.response.status = 200
        self.replies({"tool_calls": [tool("import_parts", items=[{"name": "private", "quantity": -1}])]})
        with self.assertRaises(RuntimeError) as error:
            assistant.chat({"text": "private"}, self.inventory)
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.inventory.mock_calls, [])
