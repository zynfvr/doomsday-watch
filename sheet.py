"""Writes the current shows to my Google Sheet, through the small script pasted into it (google-sheet-script.gs)."""
import datetime as dt
import json
import os
import urllib.error
import urllib.request

import watch

TIER_NAMES = {1: "Top", 2: "Good", 3: "Other"}
HEADER = ["Tier", "Cinema", "Time", "Language", "Format", "Status", "Seats", "First seen", "Last opened", "Times opened", "Book"]


def safe(value):
    """Text from a ticket site must never run as a spreadsheet formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t") else text


def row(s):
    link = watch.LINK if s["source"] == "PVR/INOX" else watch.DISTRICT
    status = ("OPEN" + (f" ({s['note']})" if s["seats"] is None and s["note"] else "")) if s["bookable"] else "Not bookable"
    cells = [TIER_NAMES[watch.tier(s["cinema"])], watch.short(s["cinema"]), s["time"], s["lang"], s["format"], status,
             s["note"] if s["seats"] is not None else "", s.get("first_seen", ""), s.get("last_opened", ""),
             s.get("times_opened", 0), link]
    return [safe(c) for c in cells]


def tab(shows):
    """Rows as {kind, cells}: one heading per day, open shows first, best cinemas first."""
    rows = []
    for date in watch.DATES:
        mine = [s for s in shows if s["date"] == date]
        if not mine:
            continue
        mine.sort(key=lambda s: (not s["bookable"], watch.tier(s["cinema"]), s["cinema"],
                                 dt.datetime.strptime(s["time"], "%I:%M %p")))
        head = f"{watch.day(date)}: {len(mine)} shows, {sum(s['bookable'] for s in mine)} open"
        rows.append({"kind": "day", "cells": [head] + [""] * (len(HEADER) - 1)})
        for s in mine:
            kind = "closed" if not s["bookable"] else "open1" if watch.tier(s["cinema"]) == 1 else "open"
            rows.append({"kind": kind, "cells": row(s)})
    return rows


def payload(state, secret):
    shows = list(state["shows"].values())
    down = [n for n, f in state.get("fails", {}).items() if f]
    now = dt.datetime.now(watch.IST).strftime("%a %d %b %Y, %I:%M %p")
    return {
        "secret": secret,
        "updated": f"Last checked: {now} IST" + (f". Could not read: {', '.join(down)}" if down else ""),
        "header": HEADER,
        "tabs": {"PVR-INOX": tab([s for s in shows if s["source"] == "PVR/INOX"]),
                 "Non-PVR": tab([s for s in shows if s["source"] != "PVR/INOX"])},
        "log": [[e[0]] + [safe(c) for c in e[1:]] for e in state.get("log", [])],
    }


def push(state):
    """Return None if written or not set up, else what went wrong. Never holds the address or the secret."""
    url, secret = os.environ.get("SHEET_URL", "").strip(), os.environ.get("SHEET_SECRET", "").strip()
    if not url and not secret:
        return None
    if not url.startswith("https://script.google.com/") or not secret:
        return "sheet settings are incomplete"
    req = urllib.request.Request(url, json.dumps(payload(state, secret)).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as res:
            answer = json.loads(res.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return f"sheet refused (HTTP {e.code})"
    except ValueError:
        return "sheet answered with a page instead of data: check the script is deployed for Anyone"
    except OSError as e:
        return f"sheet not reachable ({type(e).__name__})"
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        return "sheet secret not accepted" if isinstance(answer, dict) and answer.get("why") == "secret" else "sheet script failed"
    state["log"] = []
    return None


def on():
    return bool(os.environ.get("SHEET_URL", "").strip())
