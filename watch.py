"""Watch Chennai cinemas (PVR/INOX direct, the others through District) for Avengers: Doomsday.

Each check counts, per date: shows listed, and shows bookable. The latest count is compared with the
previous one, then replaces it. On Vercel, api/check.py runs this and keeps the counts in Redis.

  python watch.py --dry-run  print the message, send nothing, save nothing
  python watch.py --test     only send a test WhatsApp (needs INOUT_KEY)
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
INOUT = "https://api.inout.bot/send"
LOW_BALANCE = 4
QUIET_HOURS = 3  # after a ticket alert, hold the next ones this long, then send what is still open in one message
NEW_GAP_MIN = 30  # brand-new shows skip the quiet time, but not more often than this
# Handpicked 2026-11-30. Parts of cinema names, lower case.
TOP = ("sathyam", "pvr vr", "inox luxe", "palazzo", "escape", "aerohub", "marina mall",
       "sangam cinemas", "kamala cinemas", "cinepolis bsr")  # WhatsApp at once, then QUIET_HOURS
GOOD = ("rohini silver", "krishnaveni", "vettri theatres", "rakki cinemas omr")  # one WhatsApp a day
COOLDOWN_MIN = 30  # a seat held and released must not message every check...
BIG_REOPEN = 10  # reopenings with fewer seats than this go to the sheet only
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
                    if date in SEAT_DATES and status in BOOKABLE and s.get("encrypted"):
                        seats = seat_count(date, s["encrypted"])
                        time.sleep(0.5)
                    shows[f"pvr-{cinema['theatreId']}-{s['sessionId']}"] = {
                        "source": "PVR/INOX",
                        "date": date,
                        "cinema": " ".join(cinema["name"].split()),
                        "time": s["showTime"],
                        "lang": s.get("language") or "",
                        "format": s.get("movieFormat") or "",
                        "bookable": status in BOOKABLE and (seats is None or seats[0] > 0),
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


def tier(cinema):
    name = cinema.lower()
    return 1 if any(x in name for x in TOP) else 2 if any(x in name for x in GOOD) else 3  # 3 = sheet only


def day(d):
    return dt.date.fromisoformat(d).strftime("%a %d %b")


def short(cinema):
    """'EGA Cinemas (RGB LASER | Couple Sofa), Kilpauk, Chennai' > 'EGA Cinemas, Kilpauk'"""
    name = re.sub(r"\s*\([^)]*\)", "", cinema)
    return re.sub(r",?\s*Chennai$", "", name).strip(" ,")


def line(s):
    return f"{day(s['date'])} {s['time']}, {short(s['cinema'])}, {s['lang']} ({s['note'] if s['bookable'] else 'not bookable yet'})"


def listing(keys, shows, limit=6):
    keys = sorted(keys, key=lambda k: (shows[k]["date"], tier(shows[k]["cinema"]), shows[k]["cinema"], dt.datetime.strptime(shows[k]["time"], "%I:%M %p")))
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


def send(text):
    """WhatsApp through InOut.bot, which only messages the number its key belongs to. INOUT_KEY may hold
    several keys with commas (each person gets their own). Fails only if nobody could be reached,
    so one bad key neither blocks the rest nor repeats their message."""
    keys = [k.strip() for k in os.environ.get("INOUT_KEY", "").split(",") if k.strip()]
    if not keys:
        raise SystemExit("Settings missing: INOUT_KEY")
    problems = [p for p in (send_one(k, text) for k in keys) if p]
    if len(problems) == len(keys):
        raise SystemExit(problems[0])
    print(f"WhatsApp accepted for {len(keys) - len(problems)} of {len(keys)}.", *problems)


def flat(text, limit=900):
    """InOut.bot puts the text in a WhatsApp template, where line breaks, tabs and long gaps are not allowed."""
    parts = [" ".join(x.split()) for x in text.replace("*", "").split("\n")]
    out = " | ".join(x for x in parts if x)
    return out if len(out) <= limit else out[:limit - 3].rstrip() + "..."


BAD_WORDS = ("fail", "error", "invalid", "denied", "expired", "not sent", "unsuccess", "reject", "unauthor")


def read_reply(body):
    """(sent?, messages left) from a 200 reply. The docs show sent_result "Success", but real messages
    arrived with another value (2026-11-30), so a 200 counts as sent unless the reply says otherwise.
    The values are never printed: they can hold the phone number or a message id made from it."""
    try:
        data = json.loads(body)
    except ValueError:
        return not any(w in body.lower() for w in BAD_WORDS), None
    if not isinstance(data, dict):
        return True, None
    result = data.get("sent_result")
    if "error" in data or result is False or any(w in json.dumps(result).lower() for w in BAD_WORDS):
        return False, None
    return True, data.get("balance")


def why(error):
    """A reason in our own words: their reply can repeat the key, so it is never printed."""
    try:
        said = error.read().decode("utf-8", "replace").lower()
    except (OSError, AttributeError):
        return ""
    for word, reason in (("authentication", "key not accepted"), ("balance", "no messages left"),
                         ("window", "bot needs a message from you first")):
        if word in said:
            return ", " + reason
    return ", other reason"


def send_one(key, text):
    """Return None, or what went wrong. Never holds the key or the phone number (the reply has the number)."""
    text = flat(text)
    # Documented GET form. Their Bearer form looked unreliable (2026-11-30: it echoed back a cut-off key).
    # The key is in this URL, so the URL must never be printed.
    query = urllib.parse.urlencode({"apikey": key, "message": text, "type": "alarm_notification"})
    req = urllib.request.Request(f"{INOUT}?{query}", headers={"User-Agent": "doomsday-watch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            ok, balance = read_reply(res.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return f"InOut.bot refused the message (HTTP {e.code}{why(e)})."
    except (OSError, ValueError) as e:
        return f"Could not send through InOut.bot ({type(e).__name__})."
    if not ok:
        return "InOut.bot answered but did not send the message."
    if str(balance).isdigit():
        print(f"Messages left: {balance}" + (" (LOW: top up)" if int(balance) <= LOW_BALANCE else ""))
    return None


def save(state):
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def hold(keys, shows, prev, pending=False):
    """Not announced yet: leave these shows so that a later check announces them if they are still open."""
    for k in keys:
        shows[k]["told"], shows[k]["told_at"] = False, prev.get(k, {}).get("told_at", 0)
        if pending:
            shows[k]["pending"] = True


def history(state, prev, shows, first):
    """Openings for the sheet, whether or not they are worth a WhatsApp: shows newly listed and shows that
    became bookable. The same show is not listed again within QUIET_HOURS, so a seat held and released
    does not fill the sheet. Returns (events not yet written, last event number)."""
    log, seq = list(state.get("log", [])), state.get("seq", 0)
    when, stamp = dt.datetime.now(IST).strftime("%d %b %I:%M %p"), int(time.time())
    # worst cinema first: the newest event lands on top, so the best one of a check ends up highest
    for k, s in sorted(shows.items(), key=lambda x: (-tier(x[1]["cinema"]), x[1]["date"], x[1]["cinema"])):
        old = prev.get(k)
        s["logged_at"] = (old or {}).get("logged_at", 0)
        if s["source"] in first:
            continue  # the starting list is not news
        if old is None:
            what = "NEW SHOW, OPEN" if s["bookable"] else "NEW SHOW, not bookable yet"
        elif s["bookable"] and not old["bookable"] and stamp - s["logged_at"] >= QUIET_HOURS * 3600:
            what = "OPENED"
        else:
            continue
        seq += 1
        s["logged_at"] = stamp
        log.append({"n": seq, "when": when, "what": what,
                    **{f: s[f] for f in ("source", "date", "cinema", "time", "lang", "format", "bookable", "note")}})
    return log[-500:], seq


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
        bookable = [k for k, s in mine.items() if s["bookable"] and tier(s["cinema"]) < 3]
        texts.append("\n".join([f"Doomsday watcher started (Chennai): {', '.join(first)}."] + links(first) + ["", "*Counts now*"]
                               + count_lines(None, count(mine)) + ["", f"*Bookable now at your cinemas ({len(bookable)})*"]
                               + listing(bookable, shows)))
        new = [k for k in new if k not in mine]
    log, seq = history(state, prev, shows, first)

    waiting = [k for k in shows if prev.get(k, {}).get("pending")]  # new shows not announced yet
    new = [k for k in dict.fromkeys(new + waiting) if tier(shows[k]["cinema"]) < 3]
    opened = [k for k in opened if k not in new and tier(shows[k]["cinema"]) < 3]
    few = [k for k in opened if shows[k].get("seats") is not None and shows[k]["seats"] < BIG_REOPEN]
    hold(few, shows, prev)
    opened = [k for k in opened if k not in few]

    stamp, last_alert, held_counts = int(time.time()), state.get("last_alert", 0), state.get("held_counts")
    today, good_day = dt.datetime.now(IST).date().isoformat(), state.get("good_day")
    known = set(state.get("cinemas", []))
    top = lambda k: tier(shows[k]["cinema"]) == 1
    wait = stamp - last_alert
    go = []
    # the 2 minutes allow for a timer that fires slightly early
    if wait >= QUIET_HOURS * 3600 - 120 or (any(map(top, new)) and wait >= NEW_GAP_MIN * 60 - 120):
        go += [k for k in new + opened if top(k)]
        if go:
            last_alert = stamp
    good = [k for k in new + opened if not top(k)]
    fresh = [k for k in good if shows[k]["cinema"] not in known]
    if good and good_day != today:
        go, good_day = go + good, today
    else:
        go += fresh
    held = [k for k in new + opened if k not in go]
    if held:
        print(f"Holding {len(held)} opening(s) for later")
        hold([k for k in held if k in new], shows, prev, pending=True)
        hold([k for k in held if k in opened], shows, prev)
        held_counts = held_counts or before
    if go:
        texts.append(message(held_counts or before, after, [k for k in new if k in go], [k for k in opened if k in go], shows))
        held_counts = held_counts if held else None
        for k in go:
            shows[k].pop("pending", None)
            shows[k]["told"] = shows[k]["bookable"]
    known |= {s["cinema"] for s in shows.values() if not s.get("pending")}
    down = [n for n in SOURCES if fails[n] == FAILS_BEFORE_ALERT]
    if down:
        texts.append(f"Doomsday watcher: I can't read {' or '.join(down)} ({FAILS_BEFORE_ALERT} checks in a row failed).")

    return {"counts": after, "shows": shows, "fails": fails, "ready": sorted(ready | set(first)),
            "last_alert": last_alert, "held_counts": held_counts, "good_day": good_day, "cinemas": sorted(known),
            "log": log, "seq": seq}, texts


def sample():
    """A test message as long as a real alert, so the test proves real alerts can get through."""
    shows = {str(i): {"source": n, "date": DATES[0], "cinema": f"Sathyam Test {i}, Chennai", "time": "04:50 PM",
                      "lang": "English", "bookable": True, "note": "TEST, not real", "seats": 99}
             for i, n in enumerate(list(SOURCES) * 4)}
    return "TEST ONLY, nothing opened.\n" + message({}, count(shows), [], list(shows), shows)


def over():
    return dt.datetime.now(IST).date().isoformat() > DATES[-1]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if "--test" in sys.argv:
        return send(sample())
    if over():
        return print("The last date has passed, nothing to watch.")
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    state, texts = run(state)
    if "--dry-run" in sys.argv:
        return print("\n--- message ---\n" + ("\n".join(texts) or "(no message: nothing opened)"))
    if texts:
        send("\n".join(texts))  # if this fails the old state stays, so the next check tries again
    else:
        print("Nothing opened since the last check.")
    save(state)


if __name__ == "__main__":
    main()
