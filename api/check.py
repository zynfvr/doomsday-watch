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


def check(test=False):
    """Return (HTTP status, short text). The text never holds secrets."""
    if test:
        watch.send(watch.sample())
        return 200, "test sent"
    if watch.over():
        return 200, "finished: the last date has passed"
    if redis("SET", LOCK, "1", "NX", "EX", "240") is None:
        return 200, "busy: another check is running"
    try:
        state, texts = watch.run(json.loads(redis("GET", KEY) or "{}"))
        if texts:
            watch.send("\n".join(texts))  # if this fails the old state stays, so the next check tries again
        redis("SET", KEY, json.dumps(state))  # before the sheet: a sheet problem must never repeat an alert
        problem = sheet.push(state)
        if sheet.on() and not problem:
            redis("SET", KEY, json.dumps(state))  # the log was written, so it is empty now
        return 200, (f"ok: {len(texts)} alert(s) sent, failing: {[n for n, f in state['fails'].items() if f] or 'none'}, "
                     f"sheet: {problem or ('written' if sheet.on() else 'not set up')}")
    finally:
        redis("DEL", LOCK)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not allowed(self.headers.get("Authorization")):
            return self.reply(401, "unauthorised")
        try:
            status, text = check("test" in parse_qs(urlparse(self.path).query, keep_blank_values=True))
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
