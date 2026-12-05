"""Free tests: no network, no WhatsApp.  python -m unittest"""
import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import watch

P, O = "PVR/INOX", "Other cinemas"


def show(bookable=False, source=P, cinema="PVR Sathyam", seats=None):
    return {"source": source, "date": "2026-12-17", "cinema": cinema, "time": "06:00 AM", "lang": "English",
            "format": "3D", "bookable": bookable, "note": "Available", "seats": seats}


class Watch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state.json"
        self.sent = []
        self.clock = 1_000_000
        quiet = mock.patch.multiple(watch, QUIET_HOURS=0, NEW_GAP_MIN=0)  # off, except in the quiet-time tests
        quiet.start()
        self.addCleanup(quiet.stop)

    def check(self, pvr, other=None, send=None, minutes=10, hour=3, day=30, month=11):
        self.clock += minutes * 60
        src = {n: mock.Mock(side_effect=v) if isinstance(v, Exception) else mock.Mock(return_value=v)
               for n, v in ((P, pvr), (O, other or {}))}
        n = len(self.sent)
        fake_dt = mock.Mock(wraps=watch.dt)
        fake_dt.datetime = mock.Mock(wraps=datetime.datetime)
        fake_dt.datetime.now.return_value = datetime.datetime(2026, month, day, hour)
        out = mock.Mock(wraps=io.StringIO(), reconfigure=lambda **k: None)
        with mock.patch.object(watch, "STATE", self.state), mock.patch.object(watch, "SOURCES", src), \
                mock.patch.object(watch, "send", send or self.sent.append), mock.patch("sys.argv", ["watch.py"]), \
                mock.patch.object(watch.sys, "stdout", out), mock.patch.object(watch, "dt", fake_dt), \
                mock.patch.object(watch.time, "time", lambda: self.clock):
            watch.main()
        return self.sent[n:]

    def test_first_run_reports_then_quiet(self):
        self.assertIn("started", self.check({"a": show(True)})[0])
        self.assertEqual(self.check({"a": show(True)}), [])

    def test_new_show_alerts_once_and_count_rolls_forward(self):
        self.check({"a": show()})
        msg = self.check({"a": show(), "b": show(True)})[0]
        self.assertIn("Time to book, boy", msg)
        self.assertIn("New shows (1)", msg)
        self.assertIn("shows 1 > 2, bookable 0 > 1", msg)
        saved = json.loads(self.state.read_text(encoding="utf-8"))["counts"]["2026-12-17|" + P]
        self.assertEqual(saved, {"shows": 2, "bookable": 1})
        self.assertEqual(self.check({"a": show(), "b": show(True)}), [])

    def test_seats_open_then_fill_is_quiet(self):
        self.check({"a": show()})
        self.assertIn("Now bookable (1)", self.check({"a": show(True)})[0])
        self.assertEqual(self.check({"a": show()}), [])

    def test_both_sources_named_in_one_message(self):
        self.check({"a": show()}, {"r": show(source=O, cinema="Sangam Cinemas")})
        msg = self.check({"a": show(True)}, {"r": show(source=O, cinema="Sangam Cinemas"), "z": show(True, O, "Rohini Silver Screens", 90)})
        self.assertEqual(len(msg), 1)
        self.assertIn("Opened at: PVR Sathyam; Rohini Silver Screens", msg[0])

    def test_one_source_down_does_not_hide_the_other(self):
        self.check({"a": show()}, {"r": show(False, O, "Sangam Cinemas", 0)})
        self.assertIn("Now bookable", self.check(RuntimeError("x"), {"r": show(True, O, "Sangam Cinemas", 50)})[0])
        self.assertEqual(self.check({"a": show()}, {"r": show(True, O, "Sangam Cinemas", 50)}), [])

    def test_source_that_first_works_later_is_a_baseline(self):
        self.check({"a": show()}, RuntimeError("x"))
        msg = self.check({"a": show()}, {"r": show(True, O, "Sangam Cinemas", 50)})
        self.assertIn("started (Chennai): Other cinemas", msg[0])
        self.assertNotIn("Time to book", msg[0])

    def test_pvr_flapping_waits_for_cooldown(self):
        self.check({"a": show()})
        self.assertEqual(len(self.check({"a": show(True)})), 1)
        self.check({"a": show()})
        self.assertEqual(self.check({"a": show(True)}), [])
        self.assertEqual(len(self.check({"a": show(True)})), 1)

    def test_leftover_seats_go_to_the_sheet_only_until_there_are_ten(self):
        self.check({}, {"r": show(False, O, "Sangam Cinemas", 0)})
        self.assertEqual(self.check({}, {"r": show(True, O, "Sangam Cinemas", 4)}), [])
        self.assertIn("OPENED", self.log())
        self.assertEqual(len(self.check({}, {"r": show(True, O, "Sangam Cinemas", 40)})), 1)

    def test_other_cinemas_never_message_but_are_logged(self):
        self.check({"a": show()}, {"r": show(False, O, "Albert Theatre", 0)})
        self.assertEqual(self.check({"a": show()}, {"r": show(True, O, "Albert Theatre", 400), "n": show(True, O, "Albert Theatre", 400)}), [])
        self.assertEqual(sorted(self.log()), ["NEW SHOW, OPEN", "OPENED"])

    def test_good_cinemas_one_a_day_except_a_new_cinema(self):
        ro, ve = "Rohini Silver Screens", "Vettri Theatres"
        off = {"r": show(False, O, ro, 0), "s": show(False, O, ro, 0)}
        self.check({}, off)
        one = {**off, "r": show(True, O, ro, 90)}
        self.assertEqual(len(self.check({}, one)), 1)
        two = {"r": show(True, O, ro, 90), "s": show(True, O, ro, 90)}
        self.assertEqual(self.check({}, two, minutes=300), [])
        three = {**two, "v": show(True, O, ve, 90)}
        msg = self.check({}, three, minutes=10)
        self.assertEqual(len(msg), 1)
        self.assertIn("Opened at: Vettri Theatres", msg[0])
        msg = self.check({}, three, minutes=60, day=1, month=12)
        self.assertEqual(len(msg), 1)  # next day: the one held yesterday, still open
        self.assertIn("Opened at: Rohini", msg[0])
        self.assertEqual(self.check({}, three, minutes=60, day=2, month=12), [])

    def test_good_cinema_does_not_silence_a_top_one(self):
        self.check({"a": show()}, {"r": show(False, O, "Rohini Silver Screens", 0)})
        with mock.patch.object(watch, "QUIET_HOURS", 3):
            self.assertEqual(len(self.check({"a": show()}, {"r": show(True, O, "Rohini Silver Screens", 90)})), 1)
            self.assertEqual(len(self.check({"a": show(True)}, {"r": show(True, O, "Rohini Silver Screens", 90)})), 1)

    def test_pvr_seat_maps_decide_what_is_open(self):
        def seat(st):
            return {"b": "x", "s": st}
        layouts = {"ok": {"result": "success", "output": {"rows": [{"t": "area", "s": []}, {"s": [seat(1), seat(2), seat(1), {"b": None, "s": 0}]}]}},
                   "gone": {"result": "error", "msg": "Sorry, seats are no longer available."},
                   "full": {"result": "success", "output": {"rows": [{"s": [seat(2), seat(2)]}]}}}
        listing = {"movieCinemaSessions": [{"cinema": {"theatreId": "1", "name": "PVR Sathyam"}, "sessions": [
            {"sessionId": n, "showTime": "06:00 AM", "showDate": "2026-12-17", "language": "English", "status": st, "encrypted": e}
            for n, st, e in ((1, 1, "ok"), (2, 2, "gone"), (3, 1, "full"), (4, 0, "grey"), (5, 2, "broken"))]}]}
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
        self.assertEqual(sorted(asked), ["broken", "full", "gone", "ok"])  # never the grey one
        self.assertEqual(got["1"], (True, 2, "2 of 3 seats"))
        self.assertEqual(got["2"], (False, 0, "listed, but no seats"))
        self.assertEqual(got["3"], (False, 0, "0 of 2 seats"))
        self.assertEqual(got["4"][:2], (False, None))
        self.assertEqual(got["5"], (True, None, "Filling fast"))  # map unreadable: trust the listing

    def test_tiers_match_the_real_names(self):
        for name in ("PVR Sathyam Royapettah Chennai", "PVR VR Chennai Anna Nagar", "PVR Palazzo-The Nexus Vijaya Mall",
                     "INOX Luxe Phoenix Market City, Velachery (formerly Jazz Cinemas)Chennai", "PVR AEROHUB Chennai",
                     "HDFC Millennia PVR: Escape-Express Avenue Mall", "INOX The Marina Mall, OMR, Chennai",
                     "Sangam Cinemas (4K RGB Laser Dolby Atmos 64CH | Couple Sofa), Kilpauk, Chennai",
                     "Kamala Cinemas 4K RGB Laser Dolby, Vadapalani, Chennai", "Cinepolis BSR Mall OMR, Thoraipakkam, Chennai"):
            self.assertEqual(watch.tier(name), 1, name)
        for name in ("Rohini Silver Screens, Koyambedu", "Vettri Theatres RGB Laser, Chrompet"):
            self.assertEqual(watch.tier(name), 2, name)
        for name in ("EGA Cinemas, Kilpauk", "PVR, Grand Mall, Velachery", "C3 Cinemas (Rohini) Mamandur", "Seven Screen's Cinemas"):
            self.assertEqual(watch.tier(name), 3, name)

    def test_sheet_gets_only_openings(self):
        with mock.patch.object(watch, "QUIET_HOURS", 3):
            self.check({"a": show(True), "b": show()})
            self.assertEqual(self.log(), [])  # the starting list is not news
            self.check({"a": show(), "b": show(True)})
            self.assertEqual(self.log(), ["OPENED"])
            self.check({"a": show(), "b": show(True), "c": show(), "d": show(True)})
            self.assertEqual(sorted(self.log()), ["NEW SHOW, OPEN", "NEW SHOW, not bookable yet", "OPENED"])
            for _ in range(4):  # sold out, removed, nothing new
                self.check({"a": show(), "c": show()})
            self.assertEqual(len(self.log()), 3)
            s = json.loads(self.state.read_text(encoding="utf-8"))
            self.assertEqual([e["n"] for e in s["log"]], [1, 2, 3])

    def test_flapping_show_is_not_repeated_in_the_sheet(self):
        with mock.patch.object(watch, "QUIET_HOURS", 3):
            self.check({}, {"r": show(False, O, "Sangam Cinemas", 0)})
            for _ in range(4):
                self.check({}, {"r": show(True, O, "Sangam Cinemas", 2)})
                self.check({}, {"r": show(False, O, "Sangam Cinemas", 0)})
            self.assertEqual(self.log(), ["OPENED"])
            self.check({}, {"r": show(True, O, "Sangam Cinemas", 2)}, minutes=180)
            self.assertEqual(self.log(), ["OPENED", "OPENED"])

    def log(self):
        return [e["what"] for e in json.loads(self.state.read_text(encoding="utf-8"))["log"]]

    def test_swap_with_same_count_still_alerts(self):
        self.check({"a": show(), "b": show()})
        self.assertIn("New shows (1)", self.check({"a": show(), "c": show(True)})[0])

    def test_one_check_blip_is_quiet_but_real_return_alerts(self):
        self.check({"a": show(), "b": show(True)})
        self.assertEqual(self.check({"a": show()}), [])
        self.assertEqual(self.check({"a": show(), "b": show(True)}), [])
        self.check({"a": show()})
        self.check({"a": show()})
        self.assertIn("New shows (1)", self.check({"a": show(), "b": show(True)})[0])

    def test_failed_send_is_retried(self):
        self.check({"a": show()})
        with self.assertRaises(SystemExit):
            self.check({"a": show(True)}, send=mock.Mock(side_effect=SystemExit("down")))
        self.assertIn("Now bookable", self.check({"a": show(True)})[0])

    def test_outage_warns_once_and_keeps_counts(self):
        self.check({"a": show()})
        self.assertEqual([len(self.check(RuntimeError("x"))) for _ in range(5)], [0, 0, 1, 0, 0])
        self.assertEqual(self.check({"a": show()}), [])


class Quiet(Watch):
    """The 3-hour quiet time."""

    def setUp(self):
        super().setUp()
        on = mock.patch.multiple(watch, QUIET_HOURS=3, NEW_GAP_MIN=30)
        on.start()
        self.addCleanup(on.stop)

    def quiet_second_opening_is_held_then_sent(self):
        self.check({"a": show(), "b": show(cinema="PVR Palazzo")})
        self.assertEqual(len(self.check({"a": show(True), "b": show(cinema="PVR Palazzo")})), 1)
        for _ in range(17):
            self.assertEqual(self.check({"a": show(True), "b": show(True, cinema="PVR Palazzo")}), [])
        msg = self.check({"a": show(True), "b": show(True, cinema="PVR Palazzo")})
        self.assertEqual(len(msg), 1)
        self.assertIn("Opened at: PVR Palazzo", msg[0])
        self.assertIn("bookable 1 > 2", msg[0])
        self.assertEqual(self.check({"a": show(True), "b": show(True, cinema="PVR Palazzo")}, minutes=200), [])

    def quiet_new_shows_skip_the_wait_but_are_grouped(self):
        self.check({"a": show()})
        self.check({"a": show(True)})
        three = {"a": show(True), "n": show(True, cinema="PVR Palazzo")}
        self.assertEqual(self.check(three), [])  # 10 minutes after an alert
        three["m"] = show(cinema="PVR Escape")
        self.assertEqual(self.check(three), [])
        msg = self.check(three)  # 30 minutes after it
        self.assertEqual(len(msg), 1)
        self.assertIn("New shows (2)", msg[0])
        self.assertIn("PVR Escape; PVR Palazzo", msg[0])
        self.assertIn("shows 1 > 3", msg[0])
        self.assertEqual(self.check(three, minutes=200), [])

    def quiet_sold_out_meanwhile_is_not_sent(self):
        self.check({"a": show(), "b": show()})
        self.check({"a": show(True), "b": show()})
        self.check({"a": show(True), "b": show(True)})
        self.assertEqual(self.check({"a": show(True), "b": show()}, minutes=180), [])

    def quiet_alert_after_a_calm_spell_is_immediate(self):
        self.check({"a": show(), "b": show()})
        self.check({"a": show(True), "b": show()})
        self.assertEqual(len(self.check({"a": show(True), "b": show(True)}, minutes=181)), 1)

    def quiet_starting_message_does_not_start_it(self):
        self.check({"a": show()})
        self.assertEqual(len(self.check({"a": show(True)})), 1)

    def quiet_outage_warning_still_gets_through(self):
        self.check({"a": show()})
        self.check({"a": show(True)})
        self.assertEqual([len(self.check(RuntimeError("x"))) for _ in range(3)], [0, 0, 1])

    def quiet_failed_send_does_not_start_it(self):
        self.check({"a": show()})
        with self.assertRaises(SystemExit):
            self.check({"a": show(True)}, send=mock.Mock(side_effect=SystemExit("down")))
        self.assertEqual(len(self.check({"a": show(True)})), 1)


# only the quiet_* checks belong to Quiet, not the inherited test_* ones
for _n in [n for n in dir(Quiet) if n.startswith("test_")]:
    setattr(Quiet, _n, None)
for _n in [n for n in dir(Quiet) if n.startswith("quiet_")]:
    setattr(Quiet, "test_" + _n, getattr(Quiet, _n))


def reply(body):
    r = mock.MagicMock()
    r.__enter__.return_value = io.BytesIO(json.dumps(body).encode())
    return r


class Send(unittest.TestCase):
    def send(self, keys, answers):
        """answers: one per request, a dict to return or an exception to raise. Returns (requests, printed)."""
        seen, out, answers = [], io.StringIO(), iter(answers)

        def post(req, **k):
            seen.append(req)
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return reply(a)

        with mock.patch.dict("os.environ", {"INOUT_KEY": keys}), contextlib.redirect_stdout(out), \
                mock.patch.object(watch.urllib.request, "urlopen", post):
            try:
                watch.send("Hi\nthere")
                failed = ""
            except SystemExit as e:
                failed = str(e)
        return seen, out.getvalue(), failed

    OK = {"phone": "919876543210", "sent_result": "Success", "balance": "10"}

    def test_request(self):
        seen, out, failed = self.send("SECRETKEY", [self.OK])
        self.assertEqual(failed, "")
        sent = cloud.parse_qs(cloud.urlparse(seen[0].full_url).query)
        self.assertEqual((sent["apikey"], sent["message"]), (["SECRETKEY"], ["Hi | there"]))
        self.assertNotIn("SECRETKEY", out)
        self.assertIn("Messages left: 10", out)
        self.assertNotIn("9876543210", out)

    def test_low_balance_is_flagged(self):
        self.assertIn("LOW", self.send("k", [{**self.OK, "balance": 3}])[1])

    def test_not_sent_counts_as_failure(self):
        self.assertIn("did not send", self.send("k", [{**self.OK, "sent_result": "Failed"}])[2])
        self.assertIn("INOUT_KEY", self.send(" ", [])[2])

    def test_unknown_result_word_counts_as_sent_but_bad_ones_do_not(self):
        for good in ("Success", "accepted", "wamid.ABC", True, None, {"id": "x"}):
            self.assertTrue(watch.read_reply(json.dumps({"sent_result": good, "balance": 9}))[0], good)
        for bad in ("Failed", "Error 131047", "not sent", False, {"error": "x"}):
            self.assertFalse(watch.read_reply(json.dumps({"sent_result": bad}))[0], bad)
        self.assertFalse(watch.read_reply('{"error":{"message":"x"}}')[0])
        self.assertTrue(watch.read_reply("OK")[0])
        self.assertFalse(watch.read_reply("Error: no")[0])

    def test_sample_is_one_line_and_fits(self):
        text = watch.flat(watch.sample())
        self.assertNotRegex(text, r"[\n\t*]|    ")
        self.assertTrue(text.startswith("TEST ONLY"))
        self.assertGreater(len(text), 500)
        self.assertLessEqual(len(text), 900)

    def test_several_people_and_one_bad_key(self):
        bad = watch.urllib.error.HTTPError("x", 410, "SECRET", {}, io.BytesIO(b'{"error":{"message":"Wrong Authentication SECRET"}}'))
        seen, out, failed = self.send("a, SECRET,", [self.OK, bad])
        self.assertEqual((len(seen), failed), (2, ""))
        self.assertIn("1 of 2", out)
        self.assertNotIn("SECRET", out)
        failed = self.send("SECRET", [bad])[2]
        self.assertIn("410", failed)
        self.assertIn("key not accepted", self.send("SECRET", [watch.urllib.error.HTTPError(
            "x?apikey=SECRET", 410, "SECRET", {}, io.BytesIO(b"Wrong Authentication SECRET"))])[2])
        self.assertNotIn("SECRET", failed)

    def test_long_alert_keeps_places_and_link(self):
        shows = {str(i): {**show(True, O, f"Sangam Cinemas {i} (4K | Sofa), Area, Chennai"), "date": "2026-12-17"} for i in range(15)}
        text = watch.flat(watch.message({}, watch.count(shows), list(shows), [], shows))
        self.assertIn(watch.DISTRICT, text)
        self.assertIn("Sangam Cinemas 14, Area", text)


sys.path.insert(0, str(Path(__file__).parent / "api"))
import check as cloud  # noqa: E402
import sheet  # noqa: E402


class Cloud(unittest.TestCase):
    """The Vercel side, with Redis and WhatsApp faked."""

    def setUp(self):
        self.db, self.sent = {}, []

    def redis(self, cmd, key, *a):
        if cmd == "SET":
            if "NX" in a and key in self.db:
                return None
            self.db[key] = a[0]
            return "OK"
        return self.db.pop(key, None) if cmd == "DEL" else self.db.get(key)

    def go(self, shows, send=None, whatsapp="k"):
        with mock.patch.dict("os.environ", {"INOUT_KEY": whatsapp}), \
                mock.patch.object(watch, "QUIET_HOURS", 0), mock.patch.object(cloud, "redis", self.redis), mock.patch.object(watch, "over", lambda: False), \
                mock.patch.object(watch, "fetch_all", lambda: (json.loads(json.dumps(shows)), {})), \
                mock.patch.object(watch, "send", send or self.sent.append), contextlib.redirect_stdout(io.StringIO()):
            return cloud.check()

    def test_state_survives_between_checks(self):
        self.go({"a": show()})
        self.go({"a": show(True)})
        self.assertIn("Time to book, boy", self.sent[-1])
        n = len(self.sent)
        self.go({"a": show(True)})
        self.assertEqual(len(self.sent), n)

    def test_failed_whatsapp_is_reported_not_retried_and_sheet_still_written(self):
        self.go({"a": show()})
        pushed = []
        with mock.patch.object(sheet, "push", lambda state, **k: pushed.append(len(state["log"])) or None):
            status, text = self.go({"a": show(True)}, send=mock.Mock(side_effect=SystemExit("InOut.bot answered but did not send the message.")))
        self.assertEqual(status, 200)
        self.assertIn("whatsapp: FAILED, not retried: InOut.bot answered", text)
        self.assertEqual(pushed, [1])  # the opening still reached the sheet (and its email)
        self.assertNotIn(cloud.LOCK, self.db)
        n = len(self.sent)
        self.assertIn("whatsapp: none to send", self.go({"a": show(True)})[1])
        self.assertEqual(len(self.sent), n)

    def test_whatsapp_can_be_switched_off(self):
        self.go({"a": show()})
        n = len(self.sent)
        self.assertIn("whatsapp: off", self.go({"a": show(True)}, whatsapp="")[1])
        with mock.patch.dict("os.environ", {"WHATSAPP": "off"}):
            self.assertIn("whatsapp: off", self.go({"a": show(True), "b": show(True)})[1])
        self.assertEqual(len(self.sent), n)

    def test_sheet_trouble_never_repeats_an_alert_and_keeps_the_log(self):
        env = {"SHEET_URL": "https://script.google.com/macros/s/x/exec", "SHEET_SECRET": "SECRET"}
        with mock.patch.dict("os.environ", env):
            with mock.patch.object(sheet.urllib.request, "urlopen", side_effect=OSError("SECRET")):
                self.go({"a": show()})
                status, text = self.go({"a": show(True)})
            self.assertEqual(status, 200)
            self.assertIn("not reachable", text)
            self.assertNotIn("SECRET", text)
            n = len(self.sent)
            self.assertEqual(len(json.loads(self.db[cloud.KEY])["log"]), 1)
            sent = []
            with mock.patch.object(sheet.urllib.request, "urlopen", lambda r, **k: sent.append(json.loads(r.data)) or reply({"ok": True})):
                self.assertIn("1 row(s) added", self.go({"a": show(True)})[1])
                self.assertIn("0 row(s) added", self.go({"a": show(True)})[1])
            self.assertEqual(len(sent), 1)  # nothing opened: the sheet is not touched
            self.assertEqual(len(self.sent), n)
            self.assertEqual(sent[0]["rows"][0]["cells"][1], "OPENED")
            self.assertEqual(json.loads(self.db[cloud.KEY])["log"], [])

    def test_sheet_replies(self):
        env = {"SHEET_URL": "https://script.google.com/macros/s/x/exec", "SHEET_SECRET": "SECRET"}
        html = mock.MagicMock()
        html.__enter__.return_value = io.BytesIO(b"<html>sign in</html>")
        with mock.patch.dict("os.environ", env):
            for answer, word in ((reply({"ok": False, "why": "secret"}), "secret not accepted"), (html, "Anyone"),
                                 (reply({"ok": False}), "failed"), (reply([1]), "failed")):
                with mock.patch.object(sheet.urllib.request, "urlopen", return_value=answer):
                    self.assertIn(word, sheet.push({"log": [self.EVENT]}))
        with mock.patch.dict("os.environ", {**env, "SHEET_URL": "https://evil.example/"}):
            self.assertIn("incomplete", sheet.push({"log": [self.EVENT]}))

    EVENT = {"n": 1, "when": "x", "what": "OPENED", "bookable": True, **{k: v for k, v in show(True).items() if k not in ("seats", "bookable")}}

    def test_sheet_connection_check_adds_nothing(self):
        env = {"SHEET_URL": "https://script.google.com/macros/s/x/exec", "SHEET_SECRET": "SECRET"}
        sent = []
        with mock.patch.dict("os.environ", env), mock.patch.object(
                sheet.urllib.request, "urlopen", lambda r, **k: sent.append(json.loads(r.data)) or reply({"ok": True})):
            self.assertEqual(cloud.check(sheet_test=True)[0], 200)
        self.assertEqual(sent[0]["rows"], [])

    def test_sheet_rows_and_no_formulas(self):
        data = sheet.payload({"log": [self.EVENT, {**self.EVENT, "n": 2, "source": O, "cinema": "=HYPERLINK(1)", "format": "+x"}]}, "s")
        a, b = data["rows"]
        self.assertEqual((a["tab"], a["tier"], b["tab"], b["tier"]), ("PVR-INOX", 1, "Non-PVR", 3))
        self.assertTrue(all(len(r["cells"]) == len(sheet.HEADER) for r in (a, b)))
        self.assertFalse([c for c in a["cells"] + b["cells"] if c.startswith(("=", "+"))])

    def test_second_check_waits(self):
        self.db[cloud.LOCK] = "1"
        self.assertIn("busy", self.go({"a": show()})[1])

    def test_only_the_secret_gets_in(self):
        with mock.patch.dict("os.environ", {"CRON_SECRET": "abc"}):
            self.assertTrue(cloud.allowed("Bearer abc"))
            for bad in (None, "", "abc", "Bearer ", "Bearer abd", "Bearer \u20b9"):
                self.assertFalse(cloud.allowed(bad))
        with mock.patch.dict("os.environ", {"CRON_SECRET": ""}):
            self.assertFalse(cloud.allowed("Bearer "))


if __name__ == "__main__":
    unittest.main()
