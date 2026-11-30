"""Temporary test for Vercel (Mumbai): do PVR and District answer this server? One plain try each."""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import watch  # noqa: E402


def attempt(fn):
    try:
        return fn()
    except urllib.error.HTTPError as e:
        return f"REFUSED (HTTP {e.code})"
    except Exception as e:
        return f"FAILED ({type(e).__name__}: {e})"


def pvr():
    body = {"city": watch.CITY, "mid": watch.MOVIE_ID, "lat": "0.00", "lng": "0.00", "dated": watch.DATES[0]}
    req = urllib.request.Request(watch.API + "msessions", json.dumps(body).encode(), watch.HEADERS)
    with urllib.request.urlopen(req, timeout=20) as res:
        data = json.load(res)
    shows = list(watch.walk(data["output"]["movieCinemaSessions"]))
    return f"WORKS, {sum(s.get('language') == 'English' for s in shows)} English shows on {watch.DATES[0]}"


def district():
    req = urllib.request.Request(watch.DISTRICT, headers={"User-Agent": "doomsday-watch/1.0"})
    with urllib.request.urlopen(req, timeout=25) as res:
        page = res.read().decode("utf-8", "replace")
    data = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S).group(1))
    return f"WORKS, {len(watch.parse_district(data))} English shows outside PVR/INOX"


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        out = {"region": os.environ.get("VERCEL_REGION"), "PVR": attempt(pvr), "District": attempt(district)}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        # cached for a minute, so a stranger opening the link can't hammer the sites through us
        self.send_header("Cache-Control", "public, s-maxage=60")
        self.end_headers()
        self.wfile.write(json.dumps(out, indent=1).encode())
