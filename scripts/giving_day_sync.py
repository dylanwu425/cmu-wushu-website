#!/usr/bin/env python3
"""
Pull the live totals for the club's Giving CMU Day campaign and put them on
the page.

CMU runs the day on GiveCampus, which refuses plain HTTP clients -- curl and
every scripted fetch get a 403 -- so this drives a real headless browser.

RUN IT FROM A NORMAL MACHINE, not from CI. GiveCampus sits behind Cloudflare
bot protection, and a GitHub runner is served a security interstitial rather
than the page however real its browser is (checked 30 Nov 2026, run
46523226814). A laptop on an ordinary connection is let through.

    pip install playwright && python -m playwright install chromium

    python3 scripts/giving_day_sync.py            # fetch, write, re-stamp
    python3 scripts/giving_day_sync.py --dry-run  # say what it would write

What it writes: `raised`, `donors`, and `donorNames` in data/giving-day.json,
then re-runs the stamper. Nothing else in that file is touched.

What it refuses to write, because this is a donation page and a wrong number
is worse than a stale one:

  * anything at all if either figure fails to parse
  * a total LOWER than the one already on the page, unless the campaign has
    closed. A half-rendered page reads as $0, and $0 must never land on top
    of a real total.
  * names, unless exactly as many came back as the donor count says there
    are. A short list would quietly drop somebody.

Outside the campaign window it exits straight away, so the schedule can stay
switched on after the day without doing anything.
"""
import argparse
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONFIG = os.path.join(ROOT, "data", "giving-day.json")
PAGE_URL = ("https://givenow.cmu.edu/schools/CarnegieMellonUniversity/"
            "giving-cmu-day-2026/pages/student-organizations/wushu")
GRACE_DAYS = 2          # keep syncing a little past the close for late gifts


def load():
    with io.open(CONFIG, encoding="utf-8") as fh:
        return json.load(fh)


def in_window(cfg):
    closes = dt.datetime.fromisoformat(cfg["closesAt"])
    opens = dt.datetime.fromisoformat(cfg.get("givingOpensAt") or cfg["opensAt"])
    now = dt.datetime.now(closes.tzinfo)
    return opens <= now <= closes + dt.timedelta(days=GRACE_DAYS), now > closes


def scrape():
    """(raised, donors, names) from the club's campaign page, or None."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("needs playwright: pip install playwright && playwright install chromium")

    with sync_playwright() as pw:
        # The Google Chrome that is installed on this machine, with a real
        # window, because nothing else gets the page. Measured on one machine
        # within the same minute, on this exact URL:
        #
        #   Chrome, window open   HTTP 200, figures read
        #   Chrome, headless      HTTP 403, Cloudflare interstitial
        #   bundled headless      HTTP 403, Cloudflare interstitial
        #
        # So the window is not optional, and this will not work over ssh or
        # on a locked screen. It is opened off the side of the display so it
        # does not take focus; that is a window position, nothing cleverer.
        browser = pw.chromium.launch(
            channel="chrome",
            headless=False,
            args=["--window-position=-2400,-2400", "--window-size=1280,1000"])
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        try:
            resp = page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3500)          # the figures arrive with the JS
            text = page.inner_text("body")
            status = resp.status if resp else "?"
            # The names live under "Most Recent Donors" inside the Donors
            # section. Not the h3s on the page: those are the advocates, the
            # match blurbs and the cookie dialog, which is how an earlier
            # version of this came back with 13 candidates for 4 donors.
            names = page.evaluate("""() => {
                var head = Array.prototype.slice
                    .call(document.querySelectorAll('h2, h3'))
                    .filter(function (e) {
                        return /^Donors\\b/i.test((e.textContent || '').trim());
                    })[0];
                if (!head) return [];
                var sec = head.closest('section') ||
                          head.parentElement.parentElement;
                var txt = sec.innerText || '';
                var mark = 'Most Recent Donors';
                var at = txt.indexOf(mark);
                if (at === -1) return [];
                return txt.slice(at + mark.length).split('\\n')
                          .map(function (s) { return s.trim(); })
                          .filter(Boolean);
            }""")
        finally:
            browser.close()

    money = re.search(r"\$([\d,]+)\s+Donated", text)
    count = re.search(r"(\d[\d,]*)\s+Donors", text)
    if not money or not count:
        # Say what came back instead of just failing: a 403 and a changed
        # heading look identical from the outside, and only one of them is
        # worth rewriting this script for.
        flat = " | ".join(line.strip() for line in text.splitlines() if line.strip())
        print("HTTP %s, %d characters of text, $ found: %s, Donors found: %s"
              % (status, len(text), bool(money), bool(count)))
        print("first 400: %s" % flat[:400])
        return None
    raised = int(money.group(1).replace(",", ""))
    donors = int(count.group(1).replace(",", ""))
    return raised, donors, names


def pick_names(names, donors):
    """The wall, but only if all of it came back. Anonymous on CMU stays
    anonymous here, which is the whole of the promise the page makes.

    The count is the guard that matters: CMU shows a limited number under
    "Most Recent Donors", so once there are more donors than it lists, these
    will not match and the wall is left alone rather than published short.
    No keyword filtering -- a list of real names is no place to be guessing
    which of them look like labels."""
    buttons = {"view all donors", "donor affiliations", "most recent donors"}
    clean = [n for n in names if n.lower() not in buttons and len(n) < 60]
    if donors and len(clean) == donors:
        return [{"name": n} for n in clean]
    return None


def write(cfg_text, raised, donors, people):
    def num(field, value):
        pat = r'("%s":\s*)\d+' % field
        assert re.search(pat, cfg_text), field
        return re.sub(pat, lambda m: m.group(1) + str(value), cfg_text, count=1)

    out = num("raised", raised)
    out = re.sub(r'("donors":\s*)\d+', lambda m: m.group(1) + str(donors), out, count=1)
    if people is not None:
        body = json.dumps(people, ensure_ascii=False)
        out = re.sub(r'("donorNames":\s*)\[[^\]]*\]',
                     lambda m: m.group(1) + body, out, count=1)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load()
    live, closed = in_window(cfg)
    if not live:
        print("outside the campaign window; nothing to do")
        return

    got = scrape()
    if not got:
        print("could not read the figures off the campaign page; left as they were")
        return
    raised, donors, names = got

    was_r, was_d = int(cfg.get("raised") or 0), int(cfg.get("donors") or 0)
    if not closed and (raised < was_r or donors < was_d):
        print("read $%d/%d donors, which is BELOW the stored $%d/%d. "
              "Treating it as a bad read and changing nothing."
              % (raised, donors, was_r, was_d))
        return

    people = pick_names(names, donors)
    if people is None and donors:
        print("donor names did not come back cleanly (%d candidates for %d donors); "
              "leaving the wall alone" % (len(names), donors))

    if raised == was_r and donors == was_d and people is None:
        print("no change: $%d from %d" % (raised, donors))
        return

    print("$%d from %d donor(s)%s"
          % (raised, donors, " + %d names" % len(people) if people else ""))
    if args.dry_run:
        print("(dry run, nothing written)")
        return

    with io.open(CONFIG, encoding="utf-8") as fh:
        text = fh.read()
    out = write(text, raised, donors, people)
    json.loads(out)                                  # must still parse
    with io.open(CONFIG, "w", encoding="utf-8") as fh:
        fh.write(out)
    subprocess.check_call([sys.executable,
                           os.path.join(HERE, "giving_day.py")])


if __name__ == "__main__":
    main()
