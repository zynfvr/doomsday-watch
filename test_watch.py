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


def show(bookable=False, source=P, cinema="PVR Test", seats=None):
    return {"source": source, "date": "2026-12-17", "cinema": cinema, "time": "06:00 AM", "lang": "English",
            "format": "3D", "bookable": bookable, "note": "Available", "seats": seats}


class Watch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state.json"
        self.sent = []
        self.clock = 1_000_000
        quiet = mock.patch.object(watch, "QUIET_HOURS", 0)  # off, except in the quiet-time tests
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
        self.check({"a": show()}, {"r": show(source=O, cinema="EGA")})
        msg = self.check({"a": show(True)}, {"r": show(source=O, cinema="EGA"), "z": show(True, O, "Rohini", 90)})
        self.assertEqual(len(msg), 1)
        self.assertIn("Opened at: PVR Test; Rohini", msg[0])

    def test_one_source_down_does_not_hide_the_other(self):
        self.check({"a": show()}, {"r": show(source=O)})
        self.assertIn("Now bookable", self.check(RuntimeError("x"), {"r": show(True, O, "EGA", 5)})[0])
        self.assertEqual(self.check({"a": show()}, {"r": show(True, O, "EGA", 5)}), [])

    def test_source_that_first_works_later_is_a_baseline(self):
        self.check({"a": show()}, RuntimeError("x"))
        msg = self.check({"a": show()}, {"r": show(True, O, "EGA", 5)})
        self.assertIn("started (Chennai): Other cinemas", msg[0])
        self.assertNotIn("Time to book", msg[0])

    def test_held_seats_do_not_spam_but_are_told_after_cooldown(self):
        self.check({}, {"r": show(False, O, "EGA", 0)})
        self.assertEqual(len(self.check({}, {"r": show(True, O, "EGA", 2)})), 1)
        self.check({}, {"r": show(False, O, "EGA", 0)})
        self.assertEqual(self.check({}, {"r": show(True, O, "EGA", 2)}), [])
        self.assertEqual(len(self.check({}, {"r": show(True, O, "EGA", 2)})), 1)

    def test_big_reopening_skips_cooldown(self):
        self.check({}, {"r": show(True, O, "EGA", 2)})
        self.check({}, {"r": show(False, O, "EGA", 0)})
        self.assertEqual(len(self.check({}, {"r": show(True, O, "EGA", 80)})), 1)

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

    def test_small_openings_are_limited_per_day_but_big_ones_are_not(self):
        sent = 0
        self.check({}, {"r": show(False, O, "EGA", 0)})
        for _ in range(6):
            sent += len(self.check({}, {"r": show(True, O, "EGA", 2)}, minutes=60))
            self.check({}, {"r": show(False, O, "EGA", 0)})
        self.assertEqual(sent, watch.SMALL_PER_DAY)
        self.assertEqual(len(self.check({}, {"r": show(True, O, "EGA", 40)}, minutes=60)), 1)
        self.check({}, {"r": show(False, O, "EGA", 0)})
        self.assertEqual(len(self.check({}, {"r": show(True, O, "EGA", 2)}, minutes=60, day=1, month=12)), 1)
        self.assertEqual(len(self.check({"p": show()}, {"r": show(True, O, "EGA", 2)})), 1)  # a new show always gets through


class Quiet(Watch):
    """The 3-hour quiet time."""

    def setUp(self):
        super().setUp()
        on = mock.patch.object(watch, "QUIET_HOURS", 3)
        on.start()
        self.addCleanup(on.stop)

    def quiet_second_opening_is_held_then_sent(self):
        self.check({"a": show(), "b": show(cinema="Rohini")})
        self.assertEqual(len(self.check({"a": show(True), "b": show(cinema="Rohini")})), 1)
        for _ in range(17):
            self.assertEqual(self.check({"a": show(True), "b": show(True, cinema="Rohini")}), [])
        msg = self.check({"a": show(True), "b": show(True, cinema="Rohini")})
        self.assertEqual(len(msg), 1)
        self.assertIn("Opened at: Rohini", msg[0])
        self.assertIn("bookable 1 > 2", msg[0])
        self.assertEqual(self.check({"a": show(True), "b": show(True, cinema="Rohini")}, minutes=200), [])

    def quiet_new_shows_are_held_and_grouped(self):
        self.check({"a": show()})
        self.check({"a": show(True)})
        three = {"a": show(True), "n": show(True, cinema="Rohini")}
        self.assertEqual(self.check(three), [])
        three["m"] = show(cinema="Vetri")
        self.assertEqual(self.check(three), [])
        msg = self.check(three, minutes=180)
        self.assertEqual(len(msg), 1)
        self.assertIn("New shows (2)", msg[0])
        self.assertIn("Rohini; Vetri", msg[0])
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
        shows = {str(i): {**show(True, O, f"Cinema {i} (4K | Sofa), Area, Chennai"), "date": "2026-12-17"} for i in range(15)}
        text = watch.flat(watch.message({}, watch.count(shows), list(shows), [], shows))
        self.assertIn(watch.DISTRICT, text)
        self.assertIn("Cinema 14, Area", text)


sys.path.insert(0, str(Path(__file__).parent / "api"))
import check as cloud  # noqa: E402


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

    def go(self, shows, send=None):
        with mock.patch.object(watch, "QUIET_HOURS", 0), mock.patch.object(cloud, "redis", self.redis), mock.patch.object(watch, "over", lambda: False), \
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

    def test_failed_send_keeps_old_state_and_frees_lock(self):
        self.go({"a": show()})
        with self.assertRaises(SystemExit):
            self.go({"a": show(True)}, send=mock.Mock(side_effect=SystemExit("x")))
        self.assertNotIn(cloud.LOCK, self.db)
        self.go({"a": show(True)})
        self.assertIn("Now bookable", self.sent[-1])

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
