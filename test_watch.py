"""Free tests: no network, no WhatsApp.  python -m unittest"""
import contextlib
import datetime
import io
import json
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

    def check(self, pvr, other=None, send=None, minutes=10):
        self.clock += minutes * 60
        src = {n: mock.Mock(side_effect=v) if isinstance(v, Exception) else mock.Mock(return_value=v)
               for n, v in ((P, pvr), (O, other or {}))}
        n = len(self.sent)
        fake_dt = mock.Mock(wraps=watch.dt)
        fake_dt.datetime = mock.Mock(wraps=datetime.datetime)
        fake_dt.datetime.now.return_value = datetime.datetime(2026, 11, 30, 12)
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

    def test_key_never_printed(self):
        out = io.StringIO()
        err = watch.urllib.error.HTTPError("https://x/?apikey=SECRET", 403, "SECRET", {}, None)
        with mock.patch.dict("os.environ", {"WHATSAPP_PHONE": "1", "CALLMEBOT_KEY": "SECRET"}), \
                mock.patch.object(watch.urllib.request, "urlopen", side_effect=err), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as e:
                watch.send("hi")
        self.assertNotIn("SECRET", str(e.exception) + out.getvalue())


if __name__ == "__main__":
    unittest.main()
