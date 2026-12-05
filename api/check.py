"""The 10-minute check on Vercel (Mumbai). cron-job.org calls it with the secret; the counts live in Redis."""
import hmac
import json
import os
import sys
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sheet  # noqa: E402
import watch  # noqa: E402

KEY, LOCK = "doomsday:state", "doomsday:lock"


def env(*names):
    return next((os.environ[n].strip() for n in names if os.environ.get(n)), "")


def redis(*command):
    url = env("KV_REST_API_URL", "UPSTASH_REDIS_REST_URL")
    token = env("KV_REST_API_TOKEN", "UPSTASH_REDIS_REST_TOKEN")
    if not url or not token:
        raise SystemExit("Settings missing: Redis storage is not connected")
    req = urllib.request.Request(url, json.dumps(command).encode(), {
        "Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=15) as res:
        data = json.load(res)
    if "error" in data:
        raise RuntimeError("Redis refused a command")
    return data["result"]


def allowed(header):
    secret = env("CRON_SECRET")
    return bool(secret) and hmac.compare_digest((header or "").encode(), f"Bearer {secret}".encode())


def check(test=False, sheet_test=False):
    """Return (HTTP status, short text). The text never holds secrets."""
    if test:
        watch.send(watch.sample())
        return 200, "test sent"
    if sheet_test:  # reaches the sheet but adds no row and sends no WhatsApp
        problem = sheet.push({}, connection_only=True) if sheet.on() else "not set up"
        return (500, f"sheet: {problem}") if problem else (200, "sheet connection works")
    if watch.over():
        return 200, "finished: the last date has passed"
    if redis("SET", LOCK, "1", "NX", "EX", "240") is None:
        return 200, "busy: another check is running"
    try:
        state, texts = watch.run(json.loads(redis("GET", KEY) or "{}"))
        # WhatsApp is optional: a failed message (empty balance, bot down) is reported, never retried, and never
        # stops the sheet and email. WHATSAPP=off, or no INOUT_KEY, switches it off.
        whatsapp = "none to send"
        if texts and (env("WHATSAPP").lower() == "off" or not env("INOUT_KEY")):
            whatsapp = "off"
        elif texts:
            try:
                watch.send("\n".join(texts))
                whatsapp = f"{len(texts)} sent"
            except SystemExit as e:  # our own text, holds no secrets
                whatsapp = f"FAILED, not retried: {e}"
        redis("SET", KEY, json.dumps(state))  # before the sheet: a sheet problem must never repeat an alert
        rows = len(state["log"])
        problem = sheet.push(state)
        if rows and not state["log"]:
            redis("SET", KEY, json.dumps(state))  # the rows were written, so the list is empty now
        return 200, (f"ok: whatsapp: {whatsapp}, failing: {[n for n, f in state['fails'].items() if f] or 'none'}, "
                     f"sheet: {problem or (f'{rows} row(s) added' if sheet.on() else 'not set up')}")
    finally:
        redis("DEL", LOCK)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not allowed(self.headers.get("Authorization")):
            return self.reply(401, "unauthorised")
        try:
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            status, text = check("test" in query, "sheet" in query)
        except SystemExit as e:  # written by us, holds no secrets
            status, text = 500, str(e)
        except Exception as e:
            print(type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
            status, text = 500, f"check failed: {type(e).__name__}"
        self.reply(status, text)

    def reply(self, status, text):
        print(status, text)
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(text.encode())
