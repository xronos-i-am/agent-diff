"""Обмен со страницей: сервер принимает выделенные фрагменты, watch доставляет их агенту."""

import http.server
import json
import os
import secrets
import sys
import threading
import time

from page import build_page, open_window


def serve(path, open_browser, port):
    """Отдаёт страницу и принимает фрагменты с комментарием в feedback.jsonl."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    feedback = os.path.join(path, "feedback.jsonl")
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, ctype):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != f"/{token}/":
                return self.reply(404, "нет такой страницы", "text/plain; charset=utf-8")
            # Страница собирается заново на каждый запрос: правка аннотации видна после обновления
            page_html, _ = build_page(path)
            self.reply(200, page_html, "text/html; charset=utf-8")

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            if self.path != f"/{token}/note" or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply(404, "нет такого адреса", "text/plain; charset=utf-8")
            note = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            with lock:
                count = 0
                if os.path.exists(feedback):
                    with open(feedback) as f:
                        count = sum(1 for _ in f)
                record = {"id": count + 1, **{k: note.get(k) for k in ("path", "side", "start", "end", "code", "text")}}
                with open(feedback, "a") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.reply(200, json.dumps({"id": record["id"]}), "application/json")

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_port}/{token}/"
    with open(os.path.join(path, "server.url"), "w") as f:
        f.write(url + "\n")
    _, warnings = build_page(path)
    for w in warnings:
        print(f"!!! {w}")
    print(f"страница: {url}", flush=True)
    if open_browser:
        open_window(url)
    srv.serve_forever()


# Длинный фрагмент целиком лежит в feedback.jsonl: в уведомлении агенту хватает начала
WATCH_CODE_LINES = 40


def watch(path):
    """Печатает фрагменты, которые агент ещё не получил, и ждёт новых; доставленное помнит в delivered."""
    feedback = os.path.join(path, "feedback.jsonl")
    delivered = os.path.join(path, "delivered")
    seen = 0
    if os.path.exists(delivered):
        with open(delivered) as f:
            seen = int(f.read().strip() or 0)
    while True:
        if os.path.exists(feedback):
            with open(feedback) as f:
                records = [json.loads(line) for line in f if line.strip()]
            for r in records:
                if r["id"] <= seen:
                    continue
                lines = (r.get("code") or "").split("\n")
                where = f"{r.get('side')}:{r.get('start')}" + (f"–{r.get('end')}" if r.get("end") != r.get("start") else "")
                out_ = [f"◆ agent-diff #{r['id']} · {r.get('path')} {where}"]
                out_ += [f"  │ {line}" for line in lines[:WATCH_CODE_LINES]]
                if len(lines) > WATCH_CODE_LINES:
                    out_.append(f"  │ … ещё {len(lines) - WATCH_CODE_LINES} строк — #{r['id']} в {feedback}")
                out_.append(f"  комментарий: {r.get('text')}")
                print("\n".join(out_), flush=True)
                seen = r["id"]
                with open(delivered, "w") as f:
                    f.write(str(seen))
        time.sleep(0.5)
