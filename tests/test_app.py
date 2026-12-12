import json
import os
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import app


class LocalServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.use_patch(patch.object(app, "ROOT", root))
        self.use_patch(patch.dict(os.environ, DEEPSEEK_API_KEY="mock-private-key"))
        https = self.use_patch(patch("assistant.http.client.HTTPSConnection"))
        self.remote = https.return_value.getresponse.return_value
        self.server = app.create_server(root / "parts.db", port=0)
        self.addCleanup(self.server.server_close)
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        thread = Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def use_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def request(self, path, body=None, status=200, **overrides):
        headers = {"X-Inventory": "1"}
        method = "GET" if body is None else "POST"
        if body is not None:
            headers["Origin"] = self.origin
            if isinstance(body, bytes):
                headers["Content-Type"] = "application/octet-stream"
            else:
                headers["Content-Type"] = "application/json"
                body = json.dumps(body).encode()
        headers.update(overrides)
        headers = {k: v for k, v in headers.items() if v is not None}
        with closing(HTTPConnection(*self.server.server_address, timeout=5)) as client:
            client.request(method, path, body, headers)
            response = client.getresponse()
            data = response.read()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            self.assertNotIn(b"mock-private-key", data)
            if response.headers.get_content_type() == "text/csv":
                return data.decode("utf-8-sig")
            return json.loads(data)

    def test_access_checks(self):
        self.request("/api/state", status=403, Host="example.invalid")
        self.request("/api/state", status=403, Origin="https://example.invalid")
        self.request("/api/export", status=403, **{"X-Inventory": None})
        self.request("/api/add", {}, 403, Origin=None)
        self.request("/api/add", {}, 403, Origin="null")
        self.request("/api/add", {}, 403, **{"X-Inventory": "0"})
        for path in ("/parts.db", "/.env", "/app.py", "/../parts.db", "/%2E%2E/parts.db"):
            self.request(path, status=404)

    def test_edit_adjust_and_confirm_delete(self):
        part = {"name": "贴片电阻", "quantity": 10}
        self.assertEqual(self.request("/api/add", {"items": [part]}), {"count": 1})
        [item] = self.request("/api/state")["items"]
        key = {"id": item["id"]}
        self.request("/api/update", {**key, "original": item, "item": {**part, "package": "0603"}})
        self.request("/api/adjust", {**key, "delta": -3})
        [item] = self.request("/api/state")["items"]
        key["original"] = item
        self.request("/api/delete", key, 400)
        self.request("/api/delete", {**key, "confirmed": 1}, 400)
        self.assertEqual((item["quantity"], item["package"]), (7, "0603"))
        self.request("/api/delete", {**key, "confirmed": True})
        self.assertEqual(self.request("/api/state")["items"], [])
        self.request("/api/adjust", {**key, "delta": 2}, 404)

    @patch("inventory._now", return_value="2026-01-01 12:00:00")
    def test_stale_edit_and_delete_preserve_new_quantity(self, _):
        self.request("/api/add", {"items": [{"name": "电阻", "quantity": 6}]})
        [original] = self.request("/api/state")["items"]
        key = {"id": original["id"]}
        self.request("/api/adjust", {**key, "delta": -1})
        self.request("/api/update", {**key, "item": original}, 400)
        self.request("/api/delete", {**key, "confirmed": True}, 400)
        key["original"] = original
        self.request("/api/update", {**key, "item": {**original, "notes": "旧表单"}}, 409)
        self.request("/api/delete", {**key, "confirmed": True}, 409)
        [latest] = self.request("/api/state")["items"]
        self.assertEqual(latest, {**original, "quantity": 5})

    def test_csv_and_upload_errors(self):
        csv = "类别,名称,数量\n电容,贴片电容,5\n".encode()
        self.assertEqual(self.request("/api/csv", csv), {"count": 1})
        self.assertIn("电容,贴片电容", self.request("/api/export"))
        self.request("/api/csv", b"invalid", 400)
        self.request("/api/csv", {"unexpected": "x" * 262144}, 415)
        self.request("/api/bom", b"invalid", 400)
        self.request("/api/bom", b"", 413)
        self.request("/api/add", [], 400)
        self.request("/api/add", b"{", 400, **{"Content-Type": "application/json"})
        self.request("/api/unknown", {}, 404)
        self.assertEqual(len(self.request("/api/state")["items"]), 1)

    def test_chat_and_error_privacy(self):
        self.assertTrue(self.request("/api/state")["ai_ready"])
        self.remote.status = 200
        self.remote.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
        self.assertEqual(self.request("/api/chat", {"text": "测试"})["answer"], "ok")
        self.remote.status = 401
        self.remote.read.return_value = b"mock-private-key"
        self.assertIn("error", self.request("/api/chat", {"text": "测试"}, 502))
