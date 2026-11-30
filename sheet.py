"""Adds new openings to the top of my Google Sheet, through the script pasted into it (google-sheet-script.gs)."""
import json
import os
import urllib.error
import urllib.request

import watch

TIER_NAMES = {1: "Top", 2: "Good", 3: "Other"}
HEADER = ["Found at", "What", "Show date", "Time", "Cinema", "Tier", "Language", "Format", "Seats", "Book"]


def safe(value):
    """Text from a ticket site must never run as a spreadsheet formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t") else text


def row(e):
    t = watch.tier(e["cinema"])
    cells = [e["when"], e["what"], watch.day(e["date"]), e["time"], watch.short(e["cinema"]), TIER_NAMES[t], e["lang"],
             e["format"], e["note"] if e["bookable"] else "", watch.LINK if e["source"] == "PVR/INOX" else watch.DISTRICT]
    return {"n": e["n"], "tab": "PVR-INOX" if e["source"] == "PVR/INOX" else "Non-PVR", "tier": t, "cells": [safe(c) for c in cells]}


def payload(state, secret):
    return {"secret": secret, "header": HEADER, "rows": [row(e) for e in state.get("log", [])]}


def push(state, connection_only=False):
    """Return None if written or not set up, else what went wrong. Never holds the address or the secret."""
    url, secret = os.environ.get("SHEET_URL", "").strip(), os.environ.get("SHEET_SECRET", "").strip()
    if not url and not secret:
        return None
    if not state.get("log") and not connection_only:
        return None  # nothing opened: the sheet is left alone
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
