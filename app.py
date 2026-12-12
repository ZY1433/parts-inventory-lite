"""本机电子元件库存服务。运行 python app.py 后在浏览器中打开终端显示的地址。"""

import argparse
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import assistant
import bom
import inventory


ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "parts.db"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/icons.svg": ("icons.svg", "image/svg+xml"),
}
UPLOADS = ("/api/bom", "/api/csv")
MAX_BODY = 8 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        # 不记录 URL、文件名或请求内容。
        pass

    def send(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def respond(self, data, status=200):
        self.send(json.dumps(data, ensure_ascii=False).encode(), "application/json", status)

    def allowed(self):
        # 限定本机 Host，接口要求自定义请求头，不开放跨域预检。
        host = self.headers.get("Host")
        port = self.server.server_port
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        if self.command == "GET" and self.path in ASSETS:
            return True
        origin = self.headers.get("Origin")
        if origin is not None or self.command == "POST":
            if origin != f"http://{host}":
                return False
        return self.headers.get("X-Inventory") == "1"

    def do_GET(self):
        if not self.allowed():
            return self.respond({"error": "仅允许本机页面访问。"}, 403)
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.send((ROOT / "web" / name).read_bytes(), mime)
        if self.path not in ("/api/state", "/api/export"):
            return self.respond({"error": "找不到资源。"}, 404)
        try:
            items = self.server.inventory.all()
        except sqlite3.Error:
            return self.respond({"error": "读取库存失败，请检查数据库。"}, 500)
        if self.path == "/api/export":
            return self.send(inventory.csv_bytes(items), "text/csv")
        self.respond({
            "items": items,
            "categories": inventory.CATEGORIES,
            "sources": inventory.SOURCES,
            "threshold": inventory.LOW_STOCK_THRESHOLD,
            "ai_ready": bool(os.getenv("DEEPSEEK_API_KEY", "").strip()),
        })

    def do_POST(self):
        if not self.allowed():
            return self.respond({"error": "仅允许本机页面访问。"}, 403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= MAX_BODY:
            return self.respond({"error": "内容不能为空或超过 8 MiB。"}, 413)
        # 先读完大小受限的请求，避免 Windows 在仍有正文到达时重置连接。
        try:
            data = self.rfile.read(size)
        except (TimeoutError, ConnectionError):
            return
        if len(data) != size:
            return self.respond({"error": "未完整收到数据，请重试。"}, 400)
        mime = "application/octet-stream" if self.path in UPLOADS else "application/json"
        if self.headers.get_content_type() != mime:
            return self.respond({"error": "请求格式不正确。"}, 415)
        try:
            result = self.dispatch(data)
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            self.respond({"error": "无法解析请求内容。"}, 400)
        except inventory.StalePart:
            self.respond({"error": "此元件已被修改或删除，本次操作未执行。请关闭窗口，重新核对库存。"}, 409)
        except ValueError as exc:
            self.respond({"error": str(exc)}, 400)
        except LookupError:
            self.respond({"error": "找不到记录或操作，请刷新。"}, 404)
        except sqlite3.Error:
            self.respond({"error": "写入失败，请检查数据库后重试。"}, 500)
        except RuntimeError as exc:
            self.respond({"error": str(exc)}, 502)
        else:
            self.respond(result)

    def dispatch(self, data):
        db = self.server.inventory
        if self.path == "/api/bom":
            return bom.parse_bom(data)
        if self.path == "/api/csv":
            return {"count": db.add(inventory.parse_csv(data))}
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError("请求数据格式有误。")
        part_id = payload.get("id")
        original = payload.get("original")
        if self.path in ("/api/update", "/api/delete") and not isinstance(original, dict):
            raise ValueError("缺少原始记录，请刷新页面。")
        if self.path == "/api/add":
            return {"count": db.add(payload.get("items"))}
        if self.path == "/api/update":
            db.update(part_id, payload.get("item"), original=original)
        elif self.path == "/api/adjust":
            db.adjust(part_id, payload.get("delta"))
        elif self.path == "/api/delete":
            if payload.get("confirmed") is not True:
                raise ValueError("请先确认删除。")
            db.delete(part_id, original=original)
        elif self.path == "/api/chat":
            return assistant.chat(payload, db)
        else:
            raise LookupError
        return {"ok": True}


def create_server(path=DB_PATH, port=8501):
    store = inventory.Inventory(path)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.inventory = store
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="电子元件库存管理")
    parser.add_argument("--port", type=int, default=8501)
    with create_server(port=parser.parse_args().port) as server:
        print(f"请在本机打开 http://127.0.0.1:{server.server_port}/  按 Ctrl+C 退出。", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
