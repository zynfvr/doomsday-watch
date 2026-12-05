"""Watch Chennai cinemas (PVR/INOX direct, the others through District) for Avengers: Doomsday.

Each check counts, per date: shows listed, and shows bookable. The latest count is compared with the
previous one, then replaces it. On Vercel, api/check.py runs this and keeps the counts in Redis.

  python watch.py --dry-run  print what opened, save nothing
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CITY = "Chennai"
MOVIE = "DOOMSDAY"
MOVIE_ID = "35312"  # used if the Now Showing list cannot be read
DATES = ["2026-12-17", "2026-12-18", "2026-12-19"]  # Thu, Fri, Sat
LANGUAGES = ["English"]  # [] = all
CINEMAS = []  # [] = all in Chennai, or parts of names, e.g. ["Palazzo", "Sathyam"]

BOOKABLE = {1: "Available", 2: "Filling fast"}
OPENABLE = {1, 2, 3}  # green, yellow, red (Housefull) can all be opened on the site; grey cannot
GONE_AFTER = 2  # checks in a row a show must be missing before it counts as removed
# Handpicked 2026-11-30. Parts of cinema names, lower case.
TOP = ("sathyam", "pvr vr", "inox luxe", "palazzo", "escape", "aerohub", "marina mall",
       "sangam cinemas", "kamala cinemas", "cinepolis bsr")  # gold in the sheet
GOOD = ("rohini silver", "krishnaveni", "vettri theatres", "rakki cinemas omr")  # green in the sheet
DISTRICT = "https://www.district.in/movies/avengers-doomsday-movie-tickets-in-chennai-MV176735"
DISTRICT_NAME = "Other cinemas"
PVR_NAMES = ("PVR", "INOX", "HDFC MILLENNIA PVR")  # read from PVR itself, so skipped on District
API = "https://api3.pvrcinemas.com/api/v1/booking/content/"
SEATS = "https://api3.pvrcinemas.com/api/v1/booking/ticketing/seatlayout"  # read only: holding seats is a different call
SEAT_DATES = ["2026-12-17"]  # PVR shows whose seat map is opened, when the listing does not grey them out
LINK = f"https://www.pvrcinemas.com/moviesessions/{CITY}/AVENGERS-DOOMSDAY/{MOVIE_ID}"
STATE = Path(__file__).with_name("state.json")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HEADERS = {
    "Content-Type": "application/json",
    "Authorization": "Bearer",  # what the site itself sends when nobody is logged in
    "Origin": "https://www.pvrcinemas.com",
    "chain": "PVR",
    "city": CITY,
    "country": "INDIA",
    "appVersion": "1.0",
    "platform": "WEBSITE",
    "User-Agent": "doomsday-watch/1.0",
}


def post(endpoint, body):
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(API + endpoint, json.dumps(body).encode(), HEADERS)
            with urllib.request.urlopen(req, timeout=30) as res:
                data = json.load(res)
            if data.get("result") != "success":
                raise ValueError(f"PVR said: {data.get('msg')}")
            return data["output"]
        except (OSError, ValueError, KeyError) as e:
            last = e
            if attempt < 2:
                time.sleep(5)
    raise RuntimeError(f"{endpoint}: {last}")


def walk(node):
    """Yield every show (a dict with sessionId and showTime) under node."""
    if isinstance(node, dict):
        if "sessionId" in node and "showTime" in node:
            yield node
        else:
            for v in node.values():
                yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def seat_count(date, encrypted):
    """(free, total) from the show's seat map, the one the site shows before you pick seats. (0, 0) when
    PVR says nothing can be booked. None when the map could not be read: then the listing decides."""
    body = json.dumps({"dated": date, "encrypted": encrypted, "onPage": False, "layoutType": "NEW"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(SEATS, body, HEADERS), timeout=20) as res:
            data = json.load(res)
    except (OSError, ValueError):
        return None
    if data.get("result") != "success":
        return (0, 0) if "no longer available" in str(data.get("msg", "")).lower() else None
    seats = [x for row in (data.get("output") or {}).get("rows") or [] if row.get("t") != "area"
             for x in row.get("s") or [] if x.get("b")]  # s: 1 = free, 2 = taken
    return sum(x.get("s") == 1 for x in seats), len(seats)


def movie_ids():
    """PVR can list the film more than once, so match by name."""
    try:
        out = post("nowshowing", {"city": CITY, "lat": "0.000", "lng": "0.000"})
        ids = {str(m["id"]) for m in out["mv"] if MOVIE in (m.get("filmName") or "").upper()}
        return sorted(ids | {MOVIE_ID})
    except (RuntimeError, KeyError, TypeError) as e:
        print("Now Showing list failed, using the known id:", e)
        return [MOVIE_ID]


def fetch_pvr():
    """Return {show key: show}. Raises if any part could not be read."""
    shows = {}
    for mid in movie_ids():
        for date in DATES:
            out = post("msessions", {"city": CITY, "mid": mid, "lat": "0.00", "lng": "0.00", "dated": date})
            for block in out.get("movieCinemaSessions") or []:
                cinema = block["cinema"]
                if CINEMAS and not any(c.lower() in cinema["name"].lower() for c in CINEMAS):
                    continue
                for s in walk(block):
                    if s.get("showDate", date) != date:
                        continue
                    if LANGUAGES and s.get("language") not in LANGUAGES:
                        continue
                    status = int(s.get("status", -1))
                    seats = None
                    if date in SEAT_DATES and status in OPENABLE and s.get("encrypted"):
                        seats = seat_count(date, s["encrypted"])
                        time.sleep(0.5)
                    shows[f"pvr-{cinema['theatreId']}-{s['sessionId']}"] = {
                        "source": "PVR/INOX",
                        "date": date,
                        "cinema": " ".join(cinema["name"].split()),
                        "time": s["showTime"],
                        "lang": s.get("language") or "",
                        "format": s.get("movieFormat") or "",
                        "bookable": seats[0] > 0 if seats else status in BOOKABLE,  # the seat map beats the colour
                        "note": (f"{seats[0]} of {seats[1]} seats" if seats and seats[1] else "listed, but no seats")
                        if seats else BOOKABLE.get(status, ""),
                        "seats": seats[0] if seats else None,
                    }
            time.sleep(1)
    if not shows:
        raise RuntimeError("PVR returned no shows at all")
    return shows


def fetch_district():
    """Cinemas outside PVR/INOX. robots.txt disallows URLs with '?', so only the plain page is read:
    it shows one date (the first one on sale) and one language (English)."""
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(DISTRICT, headers={"User-Agent": "doomsday-watch/1.0"})
            with urllib.request.urlopen(req, timeout=40) as res:
                page = res.read().decode("utf-8", "replace")
            data = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S).group(1))
            return parse_district(data)
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:
            last = e
            if attempt < 2:
                time.sleep(5)
    raise RuntimeError(f"District: {type(last).__name__} {last}")


def parse_district(data):
    shows, seen_any = {}, False
    for block in data["props"]["pageProps"]["data"]["serverState"]["movieSessions"].values():
        for group in ("nearbyCinemas", "farCinemas"):
            for c in block["pageData"].get(group) or []:
                name = " ".join(c["cinemaInfo"]["name"].split())
                for s in c["sessions"]:
                    seen_any = True
                    if name.upper().startswith(PVR_NAMES) or s["showDate"] not in DATES:
                        continue
                    if LANGUAGES and s["lang"] not in LANGUAGES:
                        continue
                    if CINEMAS and not any(x.lower() in name.lower() for x in CINEMAS):
                        continue
                    seats = int(s["avail"])
                    shows[f"dis-{s['cid']}-{s['sid']}"] = {
                        "source": DISTRICT_NAME, "date": s["showDate"], "cinema": name, "time": s["showTimeText"],
                        "lang": s["lang"], "format": s.get("scrnFmt") or "", "bookable": seats > 0,
                        "note": f"{seats} of {s['total']} seats", "seats": seats,
                    }
    if not seen_any:
        raise RuntimeError("District listed no shows at all")
    return shows


SOURCES = {"PVR/INOX": fetch_pvr, DISTRICT_NAME: fetch_district}


def fetch_all():
    """Return ({show key: show}, {source: error})."""
    shows, errors = {}, {}
    for name, fetch in SOURCES.items():
        try:
            shows.update(fetch())
        except (RuntimeError, KeyError, TypeError, ValueError, AttributeError) as e:
            errors[name] = f"{type(e).__name__}: {e}"
    return shows, errors


def count(shows):
    c = {}
    for s in shows.values():
        row = c.setdefault(f"{s['date']}|{s['source']}", {"shows": 0, "bookable": 0})
        row["shows"] += 1
        row["bookable"] += s["bookable"]
    return c


def merge(prev, now, errors):
    """Keep a show that vanished for a single check (a blip must not read as a new show later),
    and keep everything from a source that could not be read."""
    merged = {k: dict(v) for k, v in now.items()}
    for k, s in prev.items():
        if k in now:
            continue
        missing = s.get("missing", 0) + (s["source"] not in errors)
        if missing < GONE_AFTER:
            merged[k] = {**s, "missing": missing}
    return merged


def tier(cinema):
    name = cinema.lower()
    return 1 if any(x in name for x in TOP) else 2 if any(x in name for x in GOOD) else 3  # 3 = sheet only


def day(d):
    return dt.date.fromisoformat(d).strftime("%a %d %b")


def short(cinema):
    """'EGA Cinemas (RGB LASER | Couple Sofa), Kilpauk, Chennai' > 'EGA Cinemas, Kilpauk'"""
    name = re.sub(r"\s*\([^)]*\)", "", cinema)
    return re.sub(r",?\s*Chennai$", "", name).strip(" ,")


def count_lines(before, after):
    out = []
    for key in sorted(set(after) | set(before or {})):
        d, source = key.split("|")
        a = after.get(key, {"shows": 0, "bookable": 0})
        b = (before or {}).get(key)
        if b:
            out.append(f"{day(d)} {source}: shows {b['shows']} > {a['shows']}, bookable {b['bookable']} > {a['bookable']}")
        else:
            out.append(f"{day(d)} {source}: shows {a['shows']}, bookable {a['bookable']}")
    return out


def save(state):
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def history(state, prev, shows, first):
    """Every opening goes to the sheet (and its email), every check, with no cooldown: shows newly listed,
    and shows that became bookable again. Returns (events not yet written, last event number)."""
    log, seq = list(state.get("log", [])), state.get("seq", 0)
    when = dt.datetime.now(IST).strftime("%d %b %I:%M %p")
    # worst cinema first: the newest event lands on top, so the best one of a check ends up highest
    for k, s in sorted(shows.items(), key=lambda x: (-tier(x[1]["cinema"]), x[1]["date"], x[1]["cinema"])):
        old = prev.get(k)
        if s["source"] in first:
            continue  # the starting list is not news
        if old is None:
            what = "NEW SHOW, OPEN" if s["bookable"] else "NEW SHOW, not bookable yet"
        elif s["bookable"] and not old["bookable"]:
            what = "OPENED"
        else:
            continue
        seq += 1
        log.append({"n": seq, "when": when, "what": what,
                    **{f: s[f] for f in ("source", "date", "cinema", "time", "lang", "format", "bookable", "note")}})
    return log[-500:], seq


def run(state):
    """One check: read PVR and District, log what opened. No WhatsApp, no cooldowns. Returns the new state."""
    now, errors = fetch_all()
    fails = {n: state.get("fails", {}).get(n, 0) + 1 if n in errors else 0 for n in SOURCES}
    for n, e in errors.items():
        print(f"{n} could not be read ({fails[n]} in a row): {e}")
    prev, ready = state.get("shows", {}), set(state.get("ready", []))
    shows = merge(prev, now, errors)
    after = count(shows)
    print("\n".join(count_lines(state.get("counts"), after)))
    first = [n for n in SOURCES if n not in errors and n not in ready]  # first good read: a baseline, not news
    log, seq = history(state, prev, shows, first)
    return {"counts": after, "shows": shows, "fails": fails, "ready": sorted(ready | set(first)), "log": log, "seq": seq}


def over():
    return dt.datetime.now(IST).date().isoformat() > DATES[-1]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if over():
        return print("The last date has passed, nothing to watch.")
    state = run(json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {})
    for e in state["log"]:
        print(e["when"], e["what"], short(e["cinema"]), day(e["date"]), e["time"], e["note"])
    if "--dry-run" not in sys.argv:
        save(state)


if __name__ == "__main__":
    main()
