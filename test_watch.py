"""Free tests: no network.  python -m unittest"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import watch

sys.path.insert(0, str(Path(__file__).parent / "api"))
import check as cloud  # noqa: E402
import sheet  # noqa: E402

P, O = "PVR/INOX", "Other cinemas"
SHEET_ENV = {"SHEET_URL": "https://script.google.com/macros/s/x/exec", "SHEET_SECRET": "SECRET"}


def show(bookable=False, source=P, cinema="PVR Sathyam", seats=None):
    return {"source": source, "date": "2026-12-17", "cinema": cinema, "time": "06:00 AM", "lang": "English",
            "format": "3D", "bookable": bookable, "note": "Available" if bookable else "", "seats": seats}


def reply(body):
    r = mock.MagicMock()
    r.__enter__.return_value = io.BytesIO((body if isinstance(body, bytes) else json.dumps(body).encode()))
    return r


class Runs(unittest.TestCase):
    """watch.run on its own: what goes to the sheet."""

    def setUp(self):
        self.state = {}

    def check(self, pvr, other=None):
        src = {n: mock.Mock(side_effect=v) if isinstance(v, Exception) else mock.Mock(return_value=v)
               for n, v in ((P, pvr), (O, other or {}))}
        with mock.patch.object(watch, "SOURCES", src), contextlib.redirect_stdout(io.StringIO()):
            self.state = watch.run(json.loads(json.dumps(self.state)))
        events, self.state["log"] = self.state["log"], []  # as if the sheet took them
        return [e["what"] for e in events]

    def test_starting_list_is_not_news(self):
        self.assertEqual(self.check({"a": show(True), "b": show()}, {"r": show(True, O, "Sangam Cinemas", 50)}), [])

    def test_new_shows_and_openings_every_time_no_cooldown(self):
        self.check({"a": show()})
        self.assertEqual(self.check({"a": show(True)}), ["OPENED"])
        for _ in range(5):  # a seat freed and taken again, check after check: every opening is logged
            self.assertEqual(self.check({"a": show()}), [])
            self.assertEqual(self.check({"a": show(True)}), ["OPENED"])
        self.assertEqual(sorted(self.check({"a": show(True), "b": show(), "c": show(True)})),
                         ["NEW SHOW, OPEN", "NEW SHOW, not bookable yet"])

    def test_any_cinema_and_any_seat_count_is_logged(self):
        self.check({}, {"r": show(False, O, "Albert Theatre", 0)})
        self.assertEqual(self.check({}, {"r": show(True, O, "Albert Theatre", 1)}), ["OPENED"])

    def test_one_check_blip_does_not_make_a_fake_new_show(self):
        self.check({"a": show(), "b": show()})
        self.check({"a": show()})
        self.assertEqual(self.check({"a": show(), "b": show()}), [])
        self.check({"a": show()})
        self.check({"a": show()})  # gone for two checks: really removed
        self.assertEqual(self.check({"a": show(), "b": show()}), ["NEW SHOW, not bookable yet"])

    def test_a_source_down_keeps_its_shows_and_the_other_still_logs(self):
        self.check({"a": show()}, {"r": show(False, O, "Sangam Cinemas", 0)})
        self.assertEqual(self.check(RuntimeError("x"), {"r": show(True, O, "Sangam Cinemas", 20)}), ["OPENED"])
        self.assertEqual(self.state["fails"][P], 1)
        self.assertEqual(self.check({"a": show()}, {"r": show(True, O, "Sangam Cinemas", 20)}), [])
        self.assertEqual(self.state["fails"][P], 0)

    def test_source_that_first_works_later_is_a_baseline(self):
        self.check({"a": show()}, RuntimeError("x"))
        self.assertEqual(self.check({"a": show()}, {"r": show(True, O, "Sangam Cinemas", 5)}), [])

    def test_events_are_numbered_and_best_cinema_last(self):
        self.check({"a": show()}, {"r": show(False, O, "Albert Theatre", 0)})
        self.state["log"] = []
        src = {P: mock.Mock(return_value={"a": show(True)}), O: mock.Mock(return_value={"r": show(True, O, "Albert Theatre", 9)})}
        with mock.patch.object(watch, "SOURCES", src), contextlib.redirect_stdout(io.StringIO()):
            state = watch.run(self.state)
        self.assertEqual([e["n"] for e in state["log"]], [1, 2])
        self.assertEqual([e["cinema"] for e in state["log"]], ["Albert Theatre", "PVR Sathyam"])  # newest on top = best

    def test_pvr_seat_maps_decide_what_is_open(self):
        def seat(st):
            return {"b": "x", "s": st}
        layouts = {"ok": {"result": "success", "output": {"rows": [{"t": "area", "s": []}, {"s": [seat(1), seat(2), seat(1), {"b": None, "s": 0}]}]}},
                   "gone": {"result": "error", "msg": "Sorry, seats are no longer available."},
                   "full": {"result": "success", "output": {"rows": [{"s": [seat(2), seat(2)]}]}}}
        listing = {"movieCinemaSessions": [{"cinema": {"theatreId": "1", "name": "PVR Sathyam"}, "sessions": [
            {"sessionId": n, "showTime": "06:00 AM", "showDate": "2026-12-17", "language": "English", "status": st, "encrypted": e}
            for n, st, e in ((1, 1, "ok"), (2, 2, "gone"), (3, 1, "full"), (4, 0, "grey"), (5, 2, "broken"),
                             (6, 3, "ok"), (7, 3, "gone"), (8, 3, "broken"))]}]}
        asked = []

        def post(endpoint, body):
            return {"mv": []} if endpoint == "nowshowing" else listing if body["dated"] == "2026-12-17" else {"movieCinemaSessions": []}

        def opened(req, **k):
            e = json.loads(req.data)["encrypted"]
            asked.append(e)
            if e == "broken":
                raise OSError("down")
            return reply(layouts[e])

        with mock.patch.object(watch, "post", post), mock.patch.object(watch.urllib.request, "urlopen", opened), \
                mock.patch.object(watch.time, "sleep", lambda s: None):
            shows = watch.fetch_pvr()
        got = {k.split("pvr-1-")[1]: (v["bookable"], v["seats"], v["note"]) for k, v in shows.items()}
        self.assertEqual(sorted(asked), ["broken", "broken", "full", "gone", "gone", "ok", "ok"])  # never the grey one
        self.assertEqual(got["1"], (True, 2, "2 of 3 seats"))
        self.assertEqual(got["2"], (False, 0, "listed, but no seats"))
        self.assertEqual(got["3"], (False, 0, "0 of 2 seats"))
        self.assertEqual(got["4"][:2], (False, None))
        self.assertEqual(got["5"], (True, None, "Filling fast"))  # map unreadable: trust the listing
        self.assertEqual(got["6"][:2], (True, 2))  # red, but someone cancelled: open
        self.assertEqual(got["7"][:2], (False, 0))
        self.assertEqual(got["8"][:2], (False, None))  # red and map unreadable: not open

    def test_tiers_match_the_real_names(self):
        for name in ("PVR Sathyam Royapettah Chennai", "PVR VR Chennai Anna Nagar", "PVR Palazzo-The Nexus Vijaya Mall",
                     "INOX Luxe Phoenix Market City, Velachery (formerly Jazz Cinemas)Chennai", "PVR AEROHUB Chennai",
                     "HDFC Millennia PVR: Escape-Express Avenue Mall", "INOX The Marina Mall, OMR, Chennai",
                     "Sangam Cinemas (4K RGB Laser Dolby Atmos 64CH | Couple Sofa), Kilpauk, Chennai",
                     "Kamala Cinemas 4K RGB Laser Dolby, Vadapalani, Chennai", "Cinepolis BSR Mall OMR, Thoraipakkam, Chennai"):
            self.assertEqual(watch.tier(name), 1, name)
        for name in ("Rohini Silver Screens, Koyambedu", "Vettri Theatres RGB Laser, Chrompet"):
            self.assertEqual(watch.tier(name), 2, name)
        for name in ("EGA Cinemas, Kilpauk", "PVR, Grand Mall, Velachery", "C3 Cinemas (Rohini) Mamandur"):
            self.assertEqual(watch.tier(name), 3, name)


class Cloud(unittest.TestCase):
    """The Vercel side, with Redis and the sources faked."""

    def setUp(self):
        self.db = {}

    def redis(self, cmd, key, *a):
        if cmd == "SET":
            if "NX" in a and key in self.db:
                return None
            self.db[key] = a[0]
            return "OK"
        return self.db.pop(key, None) if cmd == "DEL" else self.db.get(key)

    def go(self, shows):
        with mock.patch.object(cloud, "redis", self.redis), mock.patch.object(watch, "over", lambda: False), \
                mock.patch.object(watch, "fetch_all", lambda: (json.loads(json.dumps(shows)), {})), \
                contextlib.redirect_stdout(io.StringIO()):
            return cloud.check()

    def test_every_run_checks_and_reports(self):
        self.assertIn("ok: 0 opening(s)", self.go({"a": show()})[1])
        self.assertIn("ok: 1 opening(s)", self.go({"a": show(True)})[1])
        self.assertNotIn(cloud.LOCK, self.db)

    def test_second_check_waits(self):
        self.db[cloud.LOCK] = "1"
        self.assertIn("busy", self.go({"a": show()})[1])

    def test_sheet_trouble_keeps_the_rows_for_next_time(self):
        with mock.patch.dict("os.environ", SHEET_ENV):
            with mock.patch.object(sheet.urllib.request, "urlopen", side_effect=OSError("SECRET")):
                self.go({"a": show()})
                status, text = self.go({"a": show(True)})
            self.assertEqual(status, 200)
            self.assertIn("not reachable", text)
            self.assertNotIn("SECRET", text)
            self.assertEqual(len(json.loads(self.db[cloud.KEY])["log"]), 1)
            sent = []
            with mock.patch.object(sheet.urllib.request, "urlopen", lambda r, **k: sent.append(json.loads(r.data)) or reply({"ok": True})):
                self.assertIn("1 row(s) added", self.go({"a": show(True)})[1])
                self.assertIn("0 row(s) added", self.go({"a": show(True)})[1])
            self.assertEqual(len(sent), 1)  # nothing opened: the sheet is not touched
            self.assertEqual(sent[0]["rows"][0]["cells"][1], "OPENED")
            self.assertEqual(json.loads(self.db[cloud.KEY])["log"], [])

    def test_sheet_connection_check_adds_nothing(self):
        sent = []
        with mock.patch.dict("os.environ", SHEET_ENV), mock.patch.object(
                sheet.urllib.request, "urlopen", lambda r, **k: sent.append(json.loads(r.data)) or reply({"ok": True})):
            self.assertEqual(cloud.check(sheet_test=True)[0], 200)
        self.assertEqual(sent[0]["rows"], [])

    def test_sheet_replies(self):
        event = {"n": 1, "when": "x", "what": "OPENED", **show(True)}
        with mock.patch.dict("os.environ", SHEET_ENV):
            for answer, word in ((reply({"ok": False, "why": "secret"}), "secret not accepted"), (reply(b"<html>sign in</html>"), "Anyone"),
                                 (reply({"ok": False}), "failed"), (reply([1]), "failed")):
                with mock.patch.object(sheet.urllib.request, "urlopen", return_value=answer):
                    self.assertIn(word, sheet.push({"log": [event]}))
        with mock.patch.dict("os.environ", {**SHEET_ENV, "SHEET_URL": "https://evil.example/"}):
            self.assertIn("incomplete", sheet.push({"log": [event]}))

    def test_sheet_rows_and_no_formulas(self):
        event = {"n": 1, "when": "x", "what": "OPENED", **show(True)}
        data = sheet.payload({"log": [event, {**event, "n": 2, "source": O, "cinema": "=HYPERLINK(1)", "format": "+x"}]}, "s")
        a, b = data["rows"]
        self.assertEqual((a["tab"], a["tier"], b["tab"], b["tier"]), ("PVR-INOX", 1, "Non-PVR", 3))
        self.assertTrue(all(len(r["cells"]) == len(sheet.HEADER) for r in (a, b)))
        self.assertFalse([c for c in a["cells"] + b["cells"] if c.startswith(("=", "+"))])

    def test_only_the_secret_gets_in(self):
        with mock.patch.dict("os.environ", {"CRON_SECRET": "abc"}):
            self.assertTrue(cloud.allowed("Bearer abc"))
            for bad in (None, "", "abc", "Bearer ", "Bearer abd", "Bearer ₹"):
                self.assertFalse(cloud.allowed(bad))
        with mock.patch.dict("os.environ", {"CRON_SECRET": ""}):
            self.assertFalse(cloud.allowed("Bearer "))


if __name__ == "__main__":
    unittest.main()
