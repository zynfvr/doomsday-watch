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

    def test_alive_once_a_day_and_not_before_ten(self):
        self.check({"a": show()}, hour=3)
        self.assertEqual(self.check({"a": show()}, hour=9), [])
        self.assertIn("still alive", self.check({"a": show()}, hour=10)[0])
        self.assertEqual(self.check({"a": show()}, hour=11), [])
        self.assertIn("still alive", self.check({"a": show()}, hour=10, day=1, month=12)[0])


ENV = {"WHATSAPP_TOKEN": "SECRETTOKEN", "WHATSAPP_PHONE_ID": "111", "WHATSAPP_TO": "+91 98765 43210"}


class Send(unittest.TestCase):
    def test_request_and_single_line(self):
        seen = []
        reply = mock.MagicMock()
        reply.__enter__.return_value = io.BytesIO(b'{"messages":[{"id":"x"}]}')
        with mock.patch.dict("os.environ", ENV), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(watch.urllib.request, "urlopen", side_effect=lambda r, **k: seen.append(r) or reply):
            watch.send("*One*\n\nTwo\tx    y\n" + "z" * 2000)
        body = json.loads(seen[0].data)
        text = body["template"]["components"][0]["parameters"][0]["text"]
        self.assertEqual(body["to"], "919876543210")
        self.assertTrue(text.startswith("One | Two x y | zzz"))
        self.assertLessEqual(len(text), 900)
        self.assertNotRegex(text, r"[\n\t]|    ")

    def test_several_people_and_one_bad_number(self):
        seen = []

        def post(req, **k):
            seen.append(json.loads(req.data)["to"])
            if seen[-1] == "912":
                raise watch.urllib.error.HTTPError("x", 400, "x", {}, io.BytesIO(b'{"error":{"code":131030}}'))
            reply = mock.MagicMock()
            reply.__enter__.return_value = io.BytesIO(b'{"messages":[{"id":"x"}]}')
            return reply

        with mock.patch.object(watch.urllib.request, "urlopen", post), contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.dict("os.environ", {**ENV, "WHATSAPP_TO": "+91 1, 912,"}):
                watch.send("hi")
            self.assertEqual(seen, ["911", "912"])
            with mock.patch.dict("os.environ", {**ENV, "WHATSAPP_TO": "912"}), self.assertRaises(SystemExit):
                watch.send("hi")

    def test_secrets_never_printed(self):
        out = io.StringIO()
        err = watch.urllib.error.HTTPError("https://x", 401, "SECRETTOKEN", {}, io.BytesIO(
            b'{"error":{"code":190,"message":"bad SECRETTOKEN 919876543210"}}'))
        with mock.patch.dict("os.environ", ENV), contextlib.redirect_stdout(out), \
                mock.patch.object(watch.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(SystemExit) as e:
                watch.send("hi")
        said = str(e.exception) + out.getvalue()
        self.assertIn("190", said)
        self.assertNotIn("SECRETTOKEN", said)
        self.assertNotIn("9876543210", said)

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
        with mock.patch.object(cloud, "redis", self.redis), mock.patch.object(watch, "over", lambda: False), \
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
