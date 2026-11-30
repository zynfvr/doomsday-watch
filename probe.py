"""One-time test: can this machine read PVR, District and BookMyShow? No tricks, one try each, sends nothing.

BookMyShow is opened in an ordinary headless Chrome. If it shows a bot check we record that and stop.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import watch

BMS = ("https://in.bookmyshow.com/movies/chennai/avengers-doomsday/buytickets/ET00526306/20261217"
       "?etCodes=*&language=english&refEventCode=ET00526306")
CHROMES = ["google-chrome", "chromium", "chromium-browser",
           r"C:\Program Files\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]


def scripts():
    out = []
    for name, fetch in watch.SOURCES.items():
        try:
            shows = fetch()
            out += [f"{name}: WORKS"] + ["  " + x for x in watch.count_lines(None, watch.count(shows))]
        except Exception as e:
            out.append(f"{name}: FAILED ({e})")
    return "\n".join(out)


def bms():
    chrome = next((p for c in CHROMES if (p := shutil.which(c) or (c if os.path.isfile(c) else None))), None)
    if not chrome:
        return "BookMyShow: NOT TESTED (no Chrome on this machine)"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
               "--virtual-time-budget=20000", "--dump-dom", BMS]
        try:
            html = subprocess.run(cmd, capture_output=True, timeout=90).stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return "BookMyShow: FAILED (Chrome timed out)"
    title = re.search(r"<title[^>]*>([^<]*)", html)
    title = title.group(1).strip() if title else "no title"
    times = re.findall(r">\s*(\d{2}:\d{2} [AP]M)\s*<", html)
    if "just a moment" in title.lower() or "cf-challenge" in html or "attention required" in title.lower():
        verdict = "BLOCKED by the bot check"
    elif times:
        verdict = f"WORKS, {len(times)} show times found for 17 Dec"
    else:
        verdict = "UNCLEAR, page loaded without show times"
    return f"BookMyShow: {verdict} (title: {title[:80]!r}, {len(html)} characters)"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    report = scripts() + "\n" + bms()
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("```\n" + report + "\n```\n")
