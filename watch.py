"""Watch Chennai cinemas (PVR/INOX direct, the others through District) for Avengers: Doomsday.

Each check counts, per date: shows listed, and shows bookable. The latest count is compared with the
previous one, then replaces it. On Vercel, api/check.py runs this and keeps the counts in Redis.

  python watch.py --dry-run  print the message, send nothing, save nothing
  python watch.py --test     only send a test WhatsApp (needs the WHATSAPP_* settings)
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
GONE_AFTER = 2  # checks in a row a show must be missing before it counts as removed
FAILS_BEFORE_ALERT = 3
GRAPH = os.environ.get("WHATSAPP_GRAPH_VERSION", "v25.0")
TEMPLATE, TEMPLATE_LANG = "doomsday_alert", "en"  # body: one variable, see WHATSAPP-TEMPLATE.md
ALIVE_HOUR = 10  # daily "still alive" message, from this hour IST
COOLDOWN_MIN = 30  # a seat held and released must not message every check...
BIG_REOPEN = 10  # ...unless at least this many seats are free
DISTRICT = "https://www.district.in/movies/avengers-doomsday-movie-tickets-in-chennai-MV176735"
DISTRICT_NAME = "Other cinemas"
PVR_NAMES = ("PVR", "INOX", "HDFC MILLENNIA PVR")  # read from PVR itself, so skipped on District
API = "https://api3.pvrcinemas.com/api/v1/booking/content/"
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
                    shows[f"pvr-{cinema['theatreId']}-{s['sessionId']}"] = {
                        "source": "PVR/INOX",
                        "date": date,
                        "cinema": " ".join(cinema["name"].split()),
                        "time": s["showTime"],
                        "lang": s.get("language") or "",
                        "format": s.get("movieFormat") or "",
                        "bookable": int(s.get("status", -1)) in BOOKABLE,
                        "note": BOOKABLE.get(int(s.get("status", -1)), ""),
                        "seats": None,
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


def compare(prev, now, stamp):
    """Return (new, opened). Also sets 'told': whether this open spell has been announced."""
    new, opened = [], []
    for k, s in now.items():
        old = prev.get(k)
        if old is None:
            new.append(k)
            s["told"], s["told_at"] = s["bookable"], stamp if s["bookable"] else 0
            continue
        s["told"], s["told_at"] = old.get("told", False), old.get("told_at", 0)
        if not s["bookable"]:
            s["told"] = False
        elif not s["told"]:
            cooled = stamp - s["told_at"] >= COOLDOWN_MIN * 60
            if cooled or (s.get("seats") or 0) >= BIG_REOPEN:
                opened.append(k)
                s["told"], s["told_at"] = True, stamp
    return new, opened


def day(d):
    return dt.date.fromisoformat(d).strftime("%a %d %b")


def short(cinema):
    """'EGA Cinemas (RGB LASER | Couple Sofa), Kilpauk, Chennai' > 'EGA Cinemas, Kilpauk'"""
    name = re.sub(r"\s*\([^)]*\)", "", cinema)
    return re.sub(r",?\s*Chennai$", "", name).strip(" ,")


def line(s):
    return f"{day(s['date'])} {s['time']}, {short(s['cinema'])}, {s['lang']} ({s['note'] if s['bookable'] else 'not bookable yet'})"


def listing(keys, shows, limit=6):
    keys = sorted(keys, key=lambda k: (shows[k]["date"], shows[k]["cinema"], dt.datetime.strptime(shows[k]["time"], "%I:%M %p")))
    out = ["- " + line(shows[k]) for k in keys[:limit]]
    if len(keys) > limit:
        out.append(f"...and {len(keys) - limit} more")
    return out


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


def links(sources):
    return [f"{n}: {u}" for n, u in (("PVR/INOX", LINK), (DISTRICT_NAME, DISTRICT)) if n in sources]


def message(before, after, new, opened, shows):
    keys = new + opened
    where = sorted({short(shows[k]["cinema"]) for k in keys})
    out = ["Okay, Doomsday open. Time to book, boy.", "", "Opened at: " + "; ".join(where)] + links({shows[k]["source"] for k in keys})
    if opened:
        out += ["", f"*Now bookable ({len(opened)})*"] + listing(opened, shows)
    if new:
        out += ["", f"*New shows ({len(new)})*"] + listing(new, shows)
    out += ["", "*Counts (before > now)*"] + count_lines(before, after)
    return "\n".join(out)


def flat(text, limit=900):
    """A WhatsApp template variable may not hold line breaks, tabs or long runs of spaces."""
    parts = [" ".join(x.split()) for x in text.replace("*", "").split("\n")]
    out = " | ".join(x for x in parts if x)
    return out if len(out) <= limit else out[:limit - 3].rstrip() + "..."


def send(text):
    """WhatsApp through Meta's official API, from Meta's test number, to the numbers in WHATSAPP_TO
    (one, or several with commas; Meta's test number allows 5). Fails only if nobody could be reached,
    so one bad number neither blocks the rest nor repeats their message."""
    need = ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_ID", "WHATSAPP_TO")
    missing = [n for n in need if not os.environ.get(n)]
    if missing:
        raise SystemExit("Settings missing: " + ", ".join(missing))
    people = [n for n in (re.sub(r"\D", "", x) for x in os.environ["WHATSAPP_TO"].split(",")) if n]
    problems = [p for p in (send_one(n, flat(text)) for n in people) if p]
    if len(problems) == len(people):
        raise SystemExit(problems[0] if problems else "WHATSAPP_TO holds no number")
    print(f"WhatsApp accepted by Meta for {len(people) - len(problems)} of {len(people)}.", *problems)


def send_one(number, text):
    """Return None, or what went wrong. Never holds the token or the number."""
    body = {
        "messaging_product": "whatsapp", "to": number, "type": "template",
        "template": {
            "name": TEMPLATE, "language": {"code": TEMPLATE_LANG},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": text}]}],
        },
    }
    url = f"https://graph.facebook.com/{GRAPH}/{os.environ['WHATSAPP_PHONE_ID'].strip()}/messages"
    req = urllib.request.Request(url, json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["WHATSAPP_TOKEN"].strip()})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            json.load(res)["messages"][0]["id"]
    except urllib.error.HTTPError as e:
        try:
            code = json.load(e)["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = "unknown"
        return f"Meta refused the WhatsApp (HTTP {e.code}, error code {code})."
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return f"Could not send through Meta ({type(e).__name__})."
    return None


def save(state):
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def run(state):
    """One check. Returns (new state, texts to send)."""
    now, errors = fetch_all()
    fails = {n: state.get("fails", {}).get(n, 0) + 1 if n in errors else 0 for n in SOURCES}
    for n, e in errors.items():
        print(f"{n} could not be read ({fails[n]} in a row): {e}")

    prev, ready = state.get("shows", {}), set(state.get("ready", []))
    shows = merge(prev, now, errors)
    before, after = state.get("counts"), count(shows)
    print("\n".join(count_lines(before, after)))
    new, opened = compare(prev, shows, int(time.time()))

    texts = []
    first = [n for n in SOURCES if n not in errors and n not in ready]  # first good read: a baseline, not news
    if first:
        mine = {k: s for k, s in shows.items() if s["source"] in first}
        bookable = [k for k, s in mine.items() if s["bookable"]]
        texts.append("\n".join([f"Doomsday watcher started (Chennai): {', '.join(first)}."] + links(first) + ["", "*Counts now*"]
                               + count_lines(None, count(mine)) + ["", f"*Bookable now ({len(bookable)})*"]
                               + listing(bookable, shows)))
        new = [k for k in new if k not in mine]
    if new or opened:
        texts.append(message(before, after, new, opened, shows))
    down = [n for n in SOURCES if fails[n] == FAILS_BEFORE_ALERT]
    if down:
        texts.append(f"Doomsday watcher: I can't read {' or '.join(down)} ({FAILS_BEFORE_ALERT} checks in a row failed).")

    local = dt.datetime.now(IST)
    alive, today = state.get("alive"), local.date().isoformat()
    if alive != today and local.hour >= ALIVE_HOUR:
        if not texts:
            texts.append("\n".join(["Doomsday watcher: still alive."] + count_lines(None, after)
                                   + [f"Cannot read right now: {', '.join(errors)}"] * bool(errors)))
        alive = today
    return {"counts": after, "shows": shows, "fails": fails, "ready": sorted(ready | set(first)), "alive": alive}, texts


def over():
    return dt.datetime.now(IST).date().isoformat() > DATES[-1]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if "--test" in sys.argv:
        return send("Doomsday watcher test: this WhatsApp works.")
    if over():
        return print("The last date has passed, nothing to watch.")
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    state, texts = run(state)
    if "--dry-run" in sys.argv:
        return print("\n--- message ---\n" + (flat("\n".join(texts)) or "(no message: nothing opened)"))
    if texts:
        send("\n".join(texts))  # if this fails the old state stays, so the next check tries again
    else:
        print("Nothing opened since the last check.")
    save(state)


if __name__ == "__main__":
    main()
