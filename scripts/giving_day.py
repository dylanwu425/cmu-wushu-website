#!/usr/bin/env python3
"""
Build the Giving Day page from data/giving-day.json, and put it live or take
it down again.

Everything on giving-day.html that mentions a date, a dollar figure, a donor
count or the donation URL is generated here, between the <!-- GD:NAME start -->
and <!-- GD:NAME end --> markers. Hand-editing inside those markers is
pointless: the next run overwrites it. Edit data/giving-day.json instead.

    python3 scripts/giving_day.py                 rebuild the page
    python3 scripts/giving_day.py --dry-run       show what would change
    python3 scripts/giving_day.py --publish       link it from the whole site
    python3 scripts/giving_day.py --unpublish     unlink it again
    python3 scripts/giving_day.py --close         keep it up, stop the asking

Publishing is the only step that touches any other page. It adds a banner
strip and a footer link to all six, adds the page to the sitemap, and drops
the noindex tag. Unpublishing removes every one of those again, so the site
goes back exactly to how it was.
"""

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONFIG = os.path.join(ROOT, "data", "giving-day.json")
PAGE = os.path.join(ROOT, "giving-day.html")
SITEMAP = os.path.join(ROOT, "sitemap.xml")

# The six pages that carry the shared header and footer.
SITE_PAGES = ["index.html", "about.html", "schedule.html", "events.html",
              "booking.html", "contact.html"]

PAGE_URL = "https://cmuwushu.org/giving-day"
STATUSES = ("draft", "live", "closed")


# ---------------------------------------------------------------- helpers

def die(msg):
    sys.exit("ERROR: " + msg)


def load():
    with open(CONFIG, encoding="utf-8") as fh:
        cfg = json.load(fh)

    if cfg.get("status") not in STATUSES:
        die("status must be one of %s, not %r" % ("/".join(STATUSES), cfg.get("status")))

    for key in ("opensAt", "closesAt"):
        try:
            cfg[key + "_dt"] = dt.datetime.fromisoformat(cfg[key])
        except (KeyError, ValueError):
            die("%s is not an ISO timestamp like 2026-12-01T00:00:00-05:00" % key)

    if cfg["closesAt_dt"] <= cfg["opensAt_dt"]:
        die("closesAt is not after opensAt")

    # Optional: the moment the donation form started taking gifts, which on
    # GiveCampus is days before the day itself. Absent, giving opens with the
    # day and nothing below changes.
    raw = (cfg.get("givingOpensAt") or "").strip()
    if raw:
        try:
            cfg["givingOpensAt_dt"] = dt.datetime.fromisoformat(raw)
        except ValueError:
            die("givingOpensAt is not an ISO timestamp like 2026-11-23T00:00:00-05:00")
        if cfg["givingOpensAt_dt"] > cfg["opensAt_dt"]:
            die("givingOpensAt is after opensAt. Early giving starts before the day, not after.")
    else:
        cfg["givingOpensAt_dt"] = cfg["opensAt_dt"]

    # Optional: when CMU's matching actually begins. It can run ahead of the
    # day. Absent, the matching is assumed to start with the day.
    raw = ((cfg.get("challenge") or {}).get("startsAt") or "").strip()
    if raw:
        try:
            cfg["matchStartsAt_dt"] = dt.datetime.fromisoformat(raw)
        except ValueError:
            die("challenge.startsAt is not an ISO timestamp like 2026-11-30T00:00:00-05:00")
    else:
        cfg["matchStartsAt_dt"] = cfg["opensAt_dt"]

    return cfg


def match_live(cfg):
    """True once CMU's matching has begun and before the campaign closes."""
    now = dt.datetime.now(cfg["matchStartsAt_dt"].tzinfo)
    return cfg["matchStartsAt_dt"] <= now <= cfg["closesAt_dt"]


def giving_open(cfg):
    """
    True when the donation form is taking gifts right now — which starts
    before the day itself if CMU opened the campaign early. Says nothing
    about whether the day has arrived; that is still opensAt.
    """
    if not (cfg.get("donateUrl") or "").strip():
        return False
    now = dt.datetime.now(cfg["givingOpensAt_dt"].tzinfo)
    return cfg["givingOpensAt_dt"] <= now <= cfg["closesAt_dt"]


def esc(text):
    """
    Escape for text content. Quotes are left alone and a straight apostrophe
    becomes &rsquo;, so a line generated from the JSON is indistinguishable
    from the hand-written copy on every other page.
    """
    return html.escape(str(text), quote=False).replace("'", "&rsquo;")


def attr(text):
    """Escape for an attribute value, where the quotes do matter."""
    return html.escape(str(text), quote=True)


def money(n):
    """1500 -> $1,500. Whole dollars only; nobody pledges cents."""
    return "$%s" % format(int(round(n)), ",d")


def long_date(when):
    # "December 1, 2026" — no leading zero, which strftime gives us on neither
    # platform consistently, so strip it by hand.
    return "%s %d, %d" % (when.strftime("%B"), when.day, when.year)


def donate_url(cfg, placement, amount=None):
    """
    The donation URL with the placement tagged on, so the platform's own
    referral report shows whether the film or the tiers did the work.
    Returns None when there is no URL yet, which is what makes every button
    on the page render as a dead-but-honest 'coming soon' chip.
    """
    base = (cfg.get("donateUrl") or "").strip()
    if not base:
        return None

    parts = urlparse(base)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({
        "utm_source": "cmuwushu.org",
        "utm_medium": "website",
        "utm_campaign": "giving-day-%d" % cfg["opensAt_dt"].year,
        "utm_content": placement,
    })

    param = (cfg.get("amountParam") or "").strip()
    if amount and param:
        query[param] = str(int(amount))

    return urlunparse(parts._replace(query=urlencode(query)))


def put(page, name, body):
    """Replace one marked region. The markers themselves always survive."""
    pattern = re.compile(
        r"(<!-- %s start -->)(.*?)(<!-- %s end -->)" % (re.escape(name), re.escape(name)),
        re.S)
    if not pattern.search(page):
        die("marker %s is missing from giving-day.html" % name)
    return pattern.sub(lambda m: m.group(1) + body + m.group(3), page, count=1)


def pad(body, spaces):
    """Shift every non-blank line right, for dropping a fragment inside another."""
    prefix = " " * spaces
    return "\n".join(prefix + ln if ln.strip() else ln for ln in body.split("\n"))


def indent(body, spaces):
    """
    Lay a generated block between its markers at the right depth: the block's
    own relative indentation is kept, the whole thing is shifted in by
    `spaces`, and the closing marker is left sitting at that same depth.
    """
    return "\n" + pad(body.strip("\n"), spaces) + "\n" + " " * spaces


def stamp_assets(page):
    """Put a content fingerprint on this page's own CSS and JS links.

    Without one, a browser that has `giving-day.css` in its cache keeps
    using it, and an ordinary reload will not necessarily go back and ask.
    That is not a theoretical problem: it already produced a page that
    showed the old stylesheet against the new images — the pictures scaled
    to fill a box cut for a different ratio, and the film still wearing a
    control bar the script had been changed to remove.

    The fingerprint is the first eight characters of the file's SHA-1, so
    it only changes when the file does and a cached copy stays cached for
    as long as it is still correct. Only the two Giving Day files get one;
    styles.css and script.js are shared with every other page and are not
    this script's to rewrite.
    """
    for name in ("giving-day.css", "giving-day.js"):
        full = os.path.join(ROOT, name)
        try:
            with open(full, "rb") as fh:
                tag = hashlib.sha1(fh.read()).hexdigest()[:8]
        except OSError:
            continue
        page = re.sub(r'(href|src)="%s(?:\?v=[0-9a-f]+)?"' % re.escape(name),
                      lambda m: '%s="%s?v=%s"' % (m.group(1), name, tag),
                      page)
    return page


def jpeg_size(path):
    """Width and height of a JPEG, read from its own markers.

    Saves a Pillow dependency for the one thing the generator needs from an
    image. Returns None if the file is missing or is not a JPEG we can read,
    and the caller falls back to the ratio the cards are cut to.
    """
    try:
        with open(os.path.join(ROOT, path), "rb") as fh:
            if fh.read(2) != b"\xff\xd8":
                return None
            while True:
                b = fh.read(1)
                while b and b != b"\xff":
                    b = fh.read(1)
                marker = fh.read(1)
                while marker == b"\xff":
                    marker = fh.read(1)
                if not marker:
                    return None
                m = marker[0]
                if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
                    continue
                seg = fh.read(2)
                if len(seg) < 2:
                    return None
                length = (seg[0] << 8) | seg[1]
                # SOF0..SOF15, skipping the four that are not frame headers.
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    data = fh.read(5)
                    if len(data) < 5:
                        return None
                    h = (data[1] << 8) | data[2]
                    w = (data[3] << 8) | data[4]
                    return w, h
                fh.seek(length - 2, 1)
    except OSError:
        return None


# ------------------------------------------------------------------ the film

# The two buttons that replace the native control bar. They ship with `hidden`
# on them and the script takes it off, so a visitor without JavaScript gets the
# real control bar and never sees a pair of buttons that nothing is listening
# to. Two is the minimum that is honest: a muted film has to offer its sound,
# and anything that moves by itself for more than five seconds has to offer a
# way to stop it (WCAG 2.2.2).
FILM_BUTTONS = """
    <div class="gd-film__controls" hidden data-gd-controls>
      <button class="gd-film__btn" type="button" data-gd-toggle="play"
              aria-label="Pause the film">
        <span class="gd-film__icon gd-film__icon--pause" aria-hidden="true"></span>
      </button>
      <button class="gd-film__btn" type="button" data-gd-toggle="sound"
              aria-label="Turn the sound on" aria-pressed="false">
        <span class="gd-film__icon gd-film__icon--sound" aria-hidden="true"></span>
      </button>
    </div>"""


# ---------------------------------------------------------------- the weapons

# One drawing per tier, sitting behind the card like a watermark. They are
# hand-built paths rather than photographs so they take the page's ink colour,
# cost nothing to load, and stay sharp at any size. viewBox is 0 0 100 100 for
# all four, so the CSS can place them identically. fill/stroke are
# currentColor, which the stylesheet sets per card.
WEAPON_ART = {
    # A folding fan, open.
    "fan": """<g transform="translate(-3.51 -19.38) scale(1.07)">
  <g>
    <mask id="gd-fan-crease">
      <rect width="100" height="100" fill="#fff"/>
      <g stroke="#000" stroke-width="0.9" fill="none">
      <path d="M33.6 70.1 L14.53 53.93"/>
      <path d="M35.77 67.88 L19.23 49.14"/>
      <path d="M38.25 66 L24.58 45.07"/>
      <path d="M40.96 64.49 L30.45 41.81"/>
      <path d="M43.87 63.39 L36.74 39.43"/>
      <path d="M46.9 62.72 L43.3 37.99"/>
      <path d="M50 62.5 L50 37.5"/>
      <path d="M53.1 62.72 L56.7 37.99"/>
      <path d="M56.13 63.39 L63.26 39.43"/>
      <path d="M59.04 64.49 L69.55 41.81"/>
      <path d="M61.75 66 L75.42 45.07"/>
      <path d="M64.23 67.88 L80.77 49.14"/>
      <path d="M66.4 70.1 L85.47 53.93"/>
      </g>
    </mask>
    <path mask="url(#gd-fan-crease)" d="M10.99 59.62 A46 46 0 0 1 89.01 59.62 L68.66 72.34 A22 22 0 0 0 31.34 72.34 Z"/>
    <g fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round">
      <path d="M33.6 70.1 L48.86 83.03"/>
      <path d="M35.77 67.88 L49.01 82.88"/>
      <path d="M38.25 66 L49.18 82.74"/>
      <path d="M40.96 64.49 L49.37 82.64"/>
      <path d="M43.87 63.39 L49.57 82.56"/>
      <path d="M46.9 62.72 L49.78 82.52"/>
      <path d="M50 62.5 L50 82.5"/>
      <path d="M53.1 62.72 L50.22 82.52"/>
      <path d="M56.13 63.39 L50.43 82.56"/>
      <path d="M59.04 64.49 L50.63 82.64"/>
      <path d="M61.75 66 L50.82 82.74"/>
      <path d="M64.23 67.88 L50.99 82.88"/>
      <path d="M66.4 70.1 L51.14 83.03"/>
    </g>
    <path d="M51.38 81.8 L12.26 57.59 L9.72 61.66 L48.62 86.2 Z"/>
    <path d="M51.38 86.2 L90.28 61.66 L87.74 57.59 L48.62 81.8 Z"/>
    <path d="M46.6 83 L47.6 91.5 L52.4 91.5 L53.4 83 Z"/>
    <circle cx="50" cy="84" r="2.4" fill="#fff" fill-opacity="0.001"/>
  </g>
</g>""",

    # A nine-section chain whip, mid-swing: handle, links, dart.
    "chainwhip": """<g transform="translate(7 -4.85) scale(0.9)">
  <g fill="none" stroke="currentColor" stroke-linecap="round">
    <path d="M5.91 72.72 L13.24 80.61" stroke-width="5.4"/>
    <path d="M13.24 80.61 L21.96 85.89" stroke-width="3.4"/>
    <path d="M21.96 85.89 L32.12 87.48" stroke-width="3.29"/>
    <path d="M32.12 87.48 L42 84.65" stroke-width="3.17"/>
    <path d="M42 84.65 L50.29 78.48" stroke-width="3.06"/>
    <path d="M50.29 78.48 L56.63 70.36" stroke-width="2.95"/>
    <path d="M56.63 70.36 L61.86 61.48" stroke-width="2.83"/>
    <path d="M61.86 61.48 L68.36 53.4" stroke-width="2.72"/>
    <path d="M68.36 53.4 L76.03 46.48" stroke-width="2.61"/>
    <path d="M76.03 46.48 L84.18 40.16" stroke-width="2.49"/>
  </g>
  <g>
    <circle cx="13.24" cy="80.61" r="3.9"/>
    <circle cx="21.96" cy="85.89" r="3.77"/>
    <circle cx="32.12" cy="87.48" r="3.64"/>
    <circle cx="42" cy="84.65" r="3.51"/>
    <circle cx="50.29" cy="78.48" r="3.38"/>
    <circle cx="56.63" cy="70.36" r="3.25"/>
    <circle cx="61.86" cy="61.48" r="3.12"/>
    <circle cx="68.36" cy="53.4" r="2.99"/>
    <circle cx="76.03" cy="46.48" r="2.86"/>
    <circle cx="84.18" cy="40.16" r="2.73"/>
  </g>
  <circle cx="2.33" cy="67.51" r="2.9" fill="none" stroke="currentColor" stroke-width="1.7"/>
  <path d="M82.99 41.06 L89.95 40.3 L96.13 31.08 L85.59 34.57 Z"/>
  <path d="M83.18 42.67 L84.03 43.24 L84.86 43.8 L85.69 44.36 L86.5 44.93 L87.29 45.5 L88.07 46.08 L88.83 46.68 L89.57 47.29 L90.31 47.92 L91.03 48.56 L91.74 49.22 L92.44 49.9 L93.14 50.59 L93.83 51.29 L95.68 49.75 L95.1 48.93 L94.52 48.11 L93.92 47.29 L93.3 46.48 L92.66 45.67 L92 44.87 L91.32 44.08 L90.62 43.3 L89.9 42.54 L89.16 41.79 L88.42 41.06 L87.66 40.33 L86.91 39.62 L86.16 38.91 Z"/>
</g>""",

    # A tasselled spear: shaft, leaf blade, horsehair.
    "spear": """<g transform="translate(4.3 1.4) scale(0.93)">
  <path d="M29.84 98.47 L64.15 30.31 L59.88 28.1 L24.16 95.53 Z"/>
  <path d="M65.04 30.77 L66.05 25.53 L62.68 23.78 L58.99 27.64 Z"/>
  <ellipse cx="62.24" cy="28.76" rx="2.99" ry="2.18" transform="rotate(27.32 62.24 28.76)"/>
  <g fill="none" stroke="currentColor" stroke-width="1.72" stroke-linecap="round">
    <path d="M60 27.6 Q54.9 31.26 48.68 35.73"/>
    <path d="M61.12 28.18 Q56.79 33.46 51.5 39.91"/>
    <path d="M62.24 28.76 Q58.68 35.66 54.33 44.09"/>
    <path d="M63.37 29.34 Q61.57 35.93 59.37 43.97"/>
    <path d="M64.49 29.92 Q64.46 36.19 64.41 43.86"/>
  </g>
  <path d="M64.14 25.1 C68.95 25.04 73.03 14.69 74 6 C67.47 11.82 62.73 18.57 64.14 25.1 Z"/>
</g>""",

    # Jian and dao, crossed: straight sword left, curved sabre right.
    "swords": """<g transform="translate(5.44 -4.09) scale(0.97)">
  <mask id="gd-dao-m">
    <rect width="100" height="100" fill="#fff"/>
    <path stroke="#000" stroke-width="0.8" fill="none" d="M71.78 66.75 L70.16 62.53 L68.32 58.4 L66.27 54.37 L64 50.45 L61.54 46.66 L58.87 42.99 L56.01 39.47 L52.98 36.1 L49.76 32.9 L46.38 29.86 L42.85 27.01 L39.17 24.34"/>
    <path stroke="#000" stroke-width="4" stroke-linejoin="round" fill="#000" d="M31.9 76.64 L35.69 71.25 L39.48 65.86 L43.26 60.47 L47.05 55.08 L50.83 49.69 L54.61 44.3 L58.38 38.9 L62.12 33.48 L65.81 28.02 L69.4 22.49 L72.83 16.84 L76 11 L76 11 L71.38 15.78 L67.02 20.74 L62.81 25.82 L58.71 30.98 L54.66 36.17 L50.63 41.38 L46.62 46.6 L42.61 51.83 L38.61 57.05 L34.6 62.28 L30.59 67.51 L26.58 72.73 Z"/>
  </mask>
  <mask id="gd-jian-m">
    <rect width="100" height="100" fill="#fff"/>
    <path stroke="#000" stroke-width="0.8" fill="none" d="M30.43 73.07 L70.67 18.25"/>
  </mask>
  <g mask="url(#gd-dao-m)">
    <path d="M75.81 72.87 L73.88 66.54 L71.53 60.35 L68.73 54.33 L65.51 48.51 L61.86 42.93 L57.81 37.62 L53.37 32.6 L48.57 27.91 L43.41 23.57 L37.94 19.62 L31.44 17.48 L24 18 L23.88 18.28 L28.77 22.69 L33.71 26.53 L38.78 30 L43.58 33.84 L48.06 38.03 L52.22 42.53 L56.02 47.33 L59.45 52.4 L62.48 57.71 L65.1 63.22 L67.3 68.91 L69.07 74.74 Z"/>
    <ellipse cx="74" cy="78" rx="7.5" ry="2.5" transform="rotate(-13.55 74 78)"/>
    <path d="M71.76 78.54 L74.87 90.13 L78.76 89.2 L76.24 77.46 Z"/>
    <circle cx="77.56" cy="92.78" r="3.4" fill="none" stroke="currentColor" stroke-width="1.8"/>
  </g>
  <g mask="url(#gd-jian-m)">
    <ellipse cx="18" cy="90" rx="4.6" ry="2.5" transform="rotate(36.29 18 90)"/>
    <path d="M20.5 89.97 L29.08 78.29 L25.86 75.92 L17.28 87.61 Z"/>
    <path d="M34.72 82.43 Q32.9 79.1 29.01 75.01 Q23.94 72.52 20.21 71.78 Q22.04 75.11 25.93 79.2 Q31 81.69 34.72 82.43 Z"/>
    <path d="M31.9 76.64 L35.69 71.25 L39.48 65.86 L43.26 60.47 L47.05 55.08 L50.83 49.69 L54.61 44.3 L58.38 38.9 L62.12 33.48 L65.81 28.02 L69.4 22.49 L72.83 16.84 L76 11 L76 11 L71.38 15.78 L67.02 20.74 L62.81 25.82 L58.71 30.98 L54.66 36.17 L50.63 41.38 L46.62 46.6 L42.61 51.83 L38.61 57.05 L34.6 62.28 L30.59 67.51 L26.58 72.73 Z"/>
    <ellipse cx="16.58" cy="91.93" rx="2.08" ry="1.52" transform="rotate(36.29 16.58 91.93)"/>
    <g fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round">
      <path d="M16.1 91.58 Q13.86 94.12 11.13 97.22"/>
      <path d="M16.58 91.93 Q13.81 95.71 10.42 100.32"/>
      <path d="M17.06 92.29 Q15.31 95.18 13.16 98.72"/>
    </g>
  </g>
</g>""",
}


# Measured ink coverage of each drawing, inverted, so that coverage times
# opacity comes out roughly the same for all four: a solid fan and a thin
# chain cover very different amounts of a card, and at one shared opacity the
# $10 card shouted while the $25 card looked like art that had failed to
# load.   fan 22.7%   chain whip 5.1%   spear 5.3%   jian+dao 9.7%
WEAPON_WEIGHT = {"fan": 0.058, "chainwhip": 0.2, "spear": 0.2, "swords": 0.125}


def weapon_svg(key):
    """The watermark behind a tier card. Unknown key -> nothing at all.

    preserveAspectRatio is left at "meet" on purpose. "slice" fills the card
    and bleeds off it consistently, which looks tidier, but it crops the
    weapon — the chain whip loses its wrist loop and the spear its point,
    which are exactly the parts that say what the thing is.
    """
    key = (key or "").strip()
    body = WEAPON_ART.get(key)
    if not body:
        return ""
    return ('<svg class="gd-tier__art" viewBox="0 0 100 100" fill="currentColor"\n'
            '     style="opacity: %s"\n'
            '     aria-hidden="true" focusable="false">\n%s\n</svg>'
            % (WEAPON_WEIGHT.get(key, 0.12), pad(body, 2)))

# ---------------------------------------------------------------- the regions

def build(cfg):
    with open(PAGE, encoding="utf-8") as fh:
        page = fh.read()

    opens = cfg["opensAt_dt"]
    date_text = long_date(opens)
    name = esc(cfg.get("name") or "Giving Day")
    closed = cfg["status"] == "closed"
    challenge = cfg.get("challenge") or {}
    on = bool(challenge.get("on")) and not closed
    # Two different numbers, and the page is careful about which is which:
    # min_gift is CMU's floor for a gift to be counted at all ($5), ask is what
    # the buttons actually ask for ($10).
    min_gift = int(challenge.get("minGift") or 5)
    ask = int(cfg.get("askAmount") or min_gift)

    # ---- the date, in the three places it appears
    # GD:DATE is the only standalone date marker. The countdown and the closing
    # band print the date too, but they regenerate wholesale, so a marker
    # nested inside either one would be wiped out by its own parent's rebuild.
    page = put(page, "GD:DATE",
               '<span class="gd-date">%s &middot; %s</span>' % (name, esc(date_text)))

    # ---- the opening paragraph. The argument is the free practice, not the
    #      university's prize pool: there are hundreds of clubs in that race
    #      and we are not going to win it. The challenge gets one clause at
    #      the end, and only to explain why a small gift is a real gift.
    if closed:
        lede = (
            "Thank you. The weapons on the loaner rack, the silks, the costumes, the "
            "socials: this year they came from the people who gave on %s."
            % esc(date_text))
    elif on:
        lede = (
            "CMU Wushu practices taolu, the performance side of wushu: learning "
            "routines and performing them at cultural events around campus. "
            "Practice runs without dues, and it always will. A gift "
            "buys loaner weapons and training equipment, silks and costumes, the "
            "socials that keep the club together, and the cost of getting us to a "
            "stage. Any amount helps.")
    else:
        lede = (
            "Anyone can walk into our practice without paying a cent, and that is not "
            "going to change. Every broadsword on the loaner rack, every silk, every "
            "costume came from somewhere. For one day in %s, it comes from you."
            % opens.strftime("%B"))
    page = put(page, "GD:LEDE",
               indent('<p class="gd-lede">\n  %s\n</p>' % lede, 10))

    # ---- the countdown
    # A clock counting down to a day you can already give on is telling the
    # visitor to wait for something that is not coming. Off once the campaign
    # is closed, and off whenever the config says so.
    if closed or not cfg.get("countdown", True):
        page = put(page, "GD:COUNTDOWN", "\n          ")
    else:
        page = put(page, "GD:COUNTDOWN", indent("""
<div class="gd-countdown" data-gd-countdown
     data-opens="%s"
     data-closes="%s">
  <p class="gd-countdown__label">%s %s</p>
  <div class="gd-countdown__clock" role="timer">
    <span class="gd-unit"><b data-gd-days>--</b><i>days</i></span>
    <span class="gd-unit"><b data-gd-hours>--</b><i>hours</i></span>
    <span class="gd-unit"><b data-gd-mins>--</b><i>min</i></span>
  </div>
  <p class="gd-countdown__fallback">
    Mark your calendar for %s.
  </p>
</div>""" % (attr(cfg["opensAt"]), attr(cfg["closesAt"]), name,
         "is in" if giving_open(cfg) else "opens in",
         esc(date_text)), 10))

    # ---- donate buttons. One helper, because the pending state has to look
    #      the same everywhere or the page looks half-finished.
    def cta(placement, label, amount=None, cls="gd-btn"):
        # A closed page asks for nothing. The hero and the closing band say
        # so in their own words; everything else that would have been a
        # donate button simply is not one, because "Give" sitting under
        # "Giving CMU Day 2026 is over" sends people to a form for a day
        # that has finished.
        if closed:
            return ""
        url = donate_url(cfg, placement, amount)
        if url:
            return '<a class="%s" href="%s" target="_blank" rel="noopener">%s</a>' % (
                cls, attr(url), label)
        pending = "Soon" if cls != "gd-btn" else "Donation page coming soon"
        extra = " gd-btn--pending" if cls == "gd-btn" else " gd-btn--pending"
        return '<span class="%s%s" aria-disabled="true">%s</span>' % (cls, extra, pending)

    have_url = donate_url(cfg, "x") is not None

    if closed:
        # A span, not a p: this sits inside the .gd-cta-row paragraph, and a
        # nested <p> would be closed by the parser before it ever rendered.
        hero_cta = ('<span class="gd-cta-note">%s %d is over. Thank you to everyone '
                    'who gave.</span>' % (name, opens.year))
    elif have_url:
        # Down to the amounts rather than straight out to CMU: the tiers are
        # where the gift gets chosen, and a visitor who lands on CMU's form
        # from here has skipped the only part of the page that asks for
        # anything in particular.
        hero_cta = '<a class="gd-btn" href="#give">Give</a>'
        if on:
            # Waiting for the match was the only reason to put a gift off, so
            # the moment the matching is running the note has to say so
            # rather than still pointing at a date.
            note = ("CMU&rsquo;s matches and challenges are running now."
                    if match_live(cfg)
                    else "CMU&rsquo;s matches and challenges start on %s." % esc(date_text))
            hero_cta += '\n  <span class="gd-cta-note">%s</span>' % note 
    else:
        hero_cta = cta("hero", "")
    page = put(page, "GD:CTA-HERO",
               indent('<p class="gd-cta-row">\n  %s\n</p>' % hero_cta, 10))

    # ---- the film. Three states: a YouTube ID (lazy facade, nothing loads
    #      from Google until someone clicks), a file in the repo (played
    #      straight from the site), or neither (a "coming soon" panel).
    #      YouTube wins when both are set, because it is shareable and it is
    #      not 14 MB down somebody's phone data.
    video = cfg.get("video") or {}
    vid = (video.get("youtubeId") or "").strip()
    vfile = (video.get("file") or "").strip()
    # Empty means no cover at all: the frame sits black until the film runs.
    # There is no fallback photograph, because the last one was a still from
    # a different event and read as a mismatch sitting over the film.
    poster_file = (video.get("poster") or "").strip()
    poster = attr(poster_file)
    vtitle = attr(video.get("title") or "%s film" % name)
    vlen = (video.get("length") or "").strip()
    autoplay = bool(video.get("autoplay"))
    loop = bool(video.get("loop"))
    play_label = "Watch the film" + (" &middot; %s" % esc(vlen) if vlen else "")
    # The caption for a film that is sitting still rather than running. The
    # script swaps it in for the three cases where the film does not start
    # by itself — reduced motion, data saver, and an outright refusal — so
    # those visitors are not told to press for sound on a still frame.
    # A real middle dot, not the HTML entity: this one goes into an
    # attribute and comes back out through textContent, where "&middot;"
    # would print as those eight characters rather than as a dot.
    quiet_label = "Press to play" + (" \u00b7 %s" % vlen if vlen else "")
    # Starting with the sound on is a REQUEST, not a promise. Chrome allows
    # it only on a site the viewer has used before, Safari only when they
    # have allowed it for this site, and everywhere else it is refused. The
    # script asks, and falls back to a silent start rather than to no film.
    sound = bool(video.get("sound")) and autoplay
    if autoplay:
        # No caption over a film that is running: it was explaining a silence
        # the page is no longer choosing.
        play_label = esc(vlen) if vlen else ""

    if vid:
        page = put(page, "GD:VIDEO", indent("""
<div class="gd-film">
  <div class="gd-film__frame">
    <img class="gd-film__poster" src="%s" alt="" width="1200" height="675">
    <button class="gd-film__play" type="button"
            data-gd-play="%s" data-gd-title="%s"
            aria-label="Play the %s">
      <span class="gd-film__play-mark" aria-hidden="true"></span>
      <span class="gd-film__play-label">%s</span>
    </button>
  </div>
</div>
<noscript>
  <p class="gd-cta-note">
    <a href="https://www.youtube.com/watch?v=%s" target="_blank" rel="noopener">Watch the film on YouTube</a>
  </p>
</noscript>""" % (poster, attr(vid), vtitle, vtitle, play_label, attr(vid)), 10))
    elif vfile:
        # preload="none" so the file is not pulled down until it is asked for.
        # preload="none" even when it autoplays: the script turns preloading
        # on only once it has checked that autoplay is wanted here, so a
        # visitor on a metered connection is never handed 14 MB unasked.
        #
        # `controls` IS in the markup even though the film is meant to play
        # bare. It has to be: without JavaScript nothing starts the film and
        # nothing could start it, so the control bar is the fallback. The
        # script takes it off at the moment it decides to run the film
        # itself, and puts the two small buttons below in its place.
        page = put(page, "GD:VIDEO", indent("""
<div class="gd-film">
  <div class="gd-film__frame">
    <video class="gd-film__video" controls playsinline preload="none"%s%s%s%s%s
           title="%s" width="1920" height="1080">
      <source src="%s" type="video/mp4">
      <p class="gd-cta-note"><a href="%s">Download the film</a></p>
    </video>%s
  </div>
</div>
<p class="gd-film__caption"%s>%s</p>""" % (
            "" if sound else (" muted" if autoplay else ""),
            " loop" if loop else "",
            " data-gd-autoplay" if autoplay else "",
            " data-gd-sound" if sound else "",
            (' poster="%s"' % poster) if poster_file else "",
            vtitle, attr(vfile), attr(vfile),
            FILM_BUTTONS if autoplay else "",
            (' data-gd-caption-quiet="%s"' % attr(quiet_label)) if autoplay else "",
            play_label), 10))
    else:
        page = put(page, "GD:VIDEO", indent("""
<div class="gd-film gd-film--pending">
  <div class="gd-film__frame">
    <img class="gd-film__poster" src="%s" alt="" width="1200" height="675">
    <div class="gd-film__pending-note">
      <span class="gd-film__pending-mark" aria-hidden="true">片</span>
      <p>The Giving Day film lands here.</p>
    </div>
  </div>
</div>""" % poster, 10))

    # ---- the donate line under the film, which only exists once both the
    #      film and the donation page do
    # Nothing under the film. The hero button is three inches above it and
    # the tiers are the next thing down; a third ask in between was the page
    # talking over itself.
    page = put(page, "GD:CTA-VIDEO", "\n          ")

    # ---- the count
    goal_donors = int(cfg.get("goalDonors") or 0)
    donors = int(cfg.get("donors") or 0)
    goal_dollars = int(cfg.get("goalDollars") or 0)
    raised = int(cfg.get("raised") or 0)
    # The counter is on the page from the start: before the day it reads
    # "$0 of $2,000", which is the point of a goal.
    show_bar = goal_dollars > 0 or goal_donors > 0

    # Dollars lead and people follow. The challenge is scored on people, but
    # we are not going to win it, so the honest headline is the money.
    if goal_dollars:
        pct = min(100.0, raised / goal_dollars * 100.0)
        heading = ('<b data-gd-count="%d">%s</b> of <span>%s</span>'
                   % (raised, money(raised), money(goal_dollars)))
    else:
        pct = min(100.0, (donors / goal_donors * 100.0) if goal_donors else 0.0)
        heading = ('<b data-gd-count="%d">%d</b> of <span>%d</span> donors'
                   % (donors, donors, goal_donors))

    def people(n):
        return "from %d %s" % (n, "person" if n == 1 else "people")

    if closed:
        heading = '<b data-gd-count="%d">%s</b> raised' % (raised, money(raised))
        read = people(donors) if donors else ""
    elif donors:
        read = people(donors)
    elif raised:
        read = ""
    elif not giving_open(cfg):
        read = "Giving opens %s" % esc(date_text)
    else:
        # Giving is open and nothing has come in yet. The bar already reads
        # "$0 of $2,000", which says that by itself; a line underneath
        # explaining the zero would only be the page apologising for it.
        read = ""

    people_line = ('\n      <p class="gd-bar__read">%s</p>' % read) if read else ""

    page = put(page, "GD:BAR", indent("""
<section class="gd-bar-band"%s>
  <div class="container">
    <div class="gd-bar" data-gd-bar style="--gd-pct: %.1f%%">
      <p class="gd-bar__heading">%s</p>
      <div class="gd-bar__track"><span class="gd-bar__fill"></span></div>%s
    </div>
  </div>
</section>""" % ("" if show_bar else " hidden", pct, heading, people_line), 4))

    # ---- the challenge aside
    #
    # Its own switch, separate from challenge.on. 'on' also decides whether the
    # $10 card wears its ribbon and which lede the page gets, so turning the
    # scoring off to drop this panel would quietly take those with it.
    if on and challenge.get("aside", True):
        prizes = [money(p) for p in (challenge.get("prizes") or [])]
        if len(prizes) > 1:
            prize_text = (" win <b>" + "</b>, <b>".join(prizes[:-1]) +
                          "</b> and <b>" + prizes[-1] + "</b> on top of whatever they raise")
        elif prizes:
            prize_text = " win <b>%s</b> on top of whatever they raise" % prizes[0]
        else:
            # CMU does not tell the clubs the amounts until mid-November, so
            # until then the page describes the rule without naming a figure.
            prize_text = " win a share of a prize pool on top of whatever they raise"

        page = put(page, "GD:CHALLENGE", indent("""
<section class="section gd-challenge-section">
  <div class="container">
    <div class="gd-challenge">
      <p class="gd-challenge__kicker">Why a small gift is not a token gift</p>
      <p class="gd-challenge__body">
        Alongside %s, CMU runs matches and challenges for student organizations: the clubs
        that bring in the most <em>individual donors</em> giving %s or more%s. Hundreds of
        orgs are in that race and we are not counting on winning it. We mention it for what
        it says about the scoring &mdash; the day is counted by people, not by dollars.
      </p>
      <p class="gd-challenge__punch">
        So your %s lands on the board exactly as hard as somebody else&rsquo;s $500.
      </p>
      <p class="gd-challenge__fine">
        One gift per person: CMU counts donors by card and email address, and audits them
        afterwards. Please don&rsquo;t give on somebody else&rsquo;s behalf &mdash; ask them
        to give instead, which is worth more to us anyway.
      </p>
    </div>
  </div>
</section>""" % (name, money(min_gift), prize_text, money(ask)), 4))
    else:
        page = put(page, "GD:CHALLENGE", "\n    ")

    # ---- after the day, the people who gave get a page of their own
    legacy = cfg.get("legacy") or {}
    if legacy.get("on"):
        page = put(page, "GD:LEGACY", indent(donor_wall(cfg, closed), 4))
    else:
        page = put(page, "GD:LEGACY", "\n    ")

    # ---- the tiers. Each one is named for a weapon and carries that weapon
    #      drawn behind it; the name does the work the old "what this buys"
    #      line used to do, and the sub-line is optional.
    rows = []
    for tier in (cfg.get("tiers") or []):
        amount = int(tier["amount"])
        flagged = bool(tier.get("flag")) and on
        art = weapon_svg(tier.get("art"))
        hanzi = (tier.get("hanzi") or "").strip()
        weapon = (tier.get("weapon") or "").strip()
        label = (tier.get("label") or "").strip()

        photo = (tier.get("photo") or "").strip()
        palt = (tier.get("alt") or "").strip()

        body = ""
        if weapon:
            body += ('  <p class="gd-tier__weapon">%s%s</p>\n' % (
                ('<span class="gd-tier__hanzi" lang="zh-Hans" aria-hidden="true">%s</span>'
                 % esc(hanzi)) if hanzi else "",
                esc(weapon)))
        if label:
            body += '  <p class="gd-tier__label">%s</p>\n' % esc(label)

        # A photograph wins over a drawing when a tier has both: the photo is
        # the real thing and the drawing was only ever standing in for it.
        if photo:
            # Real pixel dimensions, read off the file. They have to be the
            # file's own, not the box's: the browser reserves space from
            # these before the image arrives, and a wrong pair makes the
            # page jump when it lands.
            pw, ph = jpeg_size(photo) or (720, 900)
            # "shift" moves the picture DOWN inside its frame, as a percentage
            # of its own height, for a card whose ribbon would otherwise land
            # on somebody's face. The file and the frame are both 4:5, so
            # there is no slack to slide into: the picture is scaled up by
            # twice the shift first, which keeps both edges covered.
            shift = float(tier.get("shift") or 0)
            style = ""
            if shift:
                style = ' style="transform:scale(%.3f) translateY(%.2f%%)"' % (
                    1 + abs(shift) / 50.0, shift)
            # A hairline down the join, so the two halves of a diptych read
            # as two people rather than as one person with an odd shoulder.
            # It is drawn over the photograph, inside the frame, and fades
            # out at both ends rather than stopping dead.
            seam = ('    <span class="gd-tier__seam" aria-hidden="true"></span>\n'
                    if tier.get("pair") else "")
            # The colour twin of the same crop, faded up on hover. It is only
            # written if the file is actually there, so a tier without one
            # simply stays in the page's two colours. scripts/
            # giving_day_tier_colour.py makes them, and makes them line up.
            colour = ""
            twin = re.sub(r"\.jpg$", "-color.jpg", photo)
            if os.path.exists(os.path.join(ROOT, twin)):
                colour = ('    <img class="gd-tier__colour" src="%s" alt=""\n'
                          '         width="%d" height="%d" loading="lazy" '
                          'decoding="async" aria-hidden="true"%s>\n'
                          % (attr(twin), pw, ph, style))
            figure = ('  <div class="gd-tier__shot">\n'
                      '    <img src="%s" alt="%s" width="%d" height="%d"%s\n'
                      '         loading="lazy" decoding="async">\n'
                      '%s%s'
                      '  </div>\n' % (attr(photo), attr(palt), pw, ph, style,
                                       colour, seam))
        elif art:
            figure = pad(art, 2) + "\n"
        else:
            figure = ""

        # A tier whose picture holds two performers side by side says so, and
        # the stylesheet gives that card a wash with two clear patches instead
        # of one in the middle — which on a diptych would be the seam.
        pair = bool(tier.get("pair")) and bool(photo)

        rows.append(
            '<li class="gd-tier%s%s%s">\n'
            '%s'
            '%s'
            '  <span class="gd-tier__amount">%s</span>\n'
            '%s%s'
            '</li>' % (
                " gd-tier--flagged" if flagged else "",
                " gd-tier--shot" if photo else "",
                " gd-tier--pair" if pair else "",
                ('  <span class="gd-tier__flag">%s</span>\n' % esc(tier["flag"])) if flagged else "",
                figure,
                money(amount),
                # The body stays even when it is empty while the page is
                # live: .gd-tier is a three-row grid and that empty div is
                # carrying a row and a gap that the spacing is tuned around.
                # On a closed page there is no button under it either, so
                # the pair of them go together and nothing is left hanging.
                ('  <div class="gd-tier__body">\n%s  </div>\n' % pad(body, 2))
                if (body or not closed) else "",
                ('  %s\n' % button) if (button := cta("tier-%d" % amount, "Give",
                                                     amount, cls="gd-tier__btn")) else "",
            ))
    page = put(page, "GD:TIERS",
               indent('<ul class="gd-tiers">\n%s\n</ul>'
                      % pad("\n".join(rows), 2), 8))

    # ---- the closing band
    if closed:
        foot = ("""
<section class="cta-band gd-cta-band">
  <div class="container">
    <h2>Thank you</h2>
    <p>%d people kept wushu free this year. Come and see what you paid for.</p>
    <a class="btn btn--ghost" href="/schedule">See Practice Times</a>
  </div>
</section>""" % donors)
    elif have_url:
        foot = ("""
<section class="cta-band gd-cta-band">
  <div class="container">
    <h2>%s is %s</h2>
    %s
  </div>
</section>""" % (name, esc(date_text),
                 cta("footer", "Give", ask)))
    else:
        foot = ("""
<section class="cta-band gd-cta-band">
  <div class="container">
    <h2>%s is %s</h2>
    <p>The donation page opens that morning. Until then, the best thing you can do is come train with us.</p>
    <a class="btn btn--ghost" href="/schedule">See Practice Times</a>
  </div>
</section>""" % (name, esc(date_text)))
    page = put(page, "GD:CTA-FOOT", indent(foot, 4))

    # ---- the sticky bar: only worth having when there is somewhere to send
    if have_url and not closed:
        page = put(page, "GD:STICKY", indent("""
<div class="gd-sticky">
  <p class="gd-sticky__read">%s</p>
  %s
</div>""" % ("Giving CMU Day &middot; %s" % esc(date_text),
             cta("sticky", "Give", ask)), 2))
    else:
        page = put(page, "GD:STICKY", "\n  ")

    # ---- noindex: on whenever nothing on the site points here, which is a
    #      draft page and equally a finished one that has been unpublished.
    #      Keyed to the same flag the strip and the sitemap entry are, so the
    #      three cannot disagree about whether the page is on the site.
    linked = cfg.get("linked")
    if linked is None:
        linked = cfg["status"] != "draft"
    if not linked:
        if 'name="robots"' not in page:
            page = page.replace(
                '  <title>',
                '  <meta name="robots" content="noindex, nofollow">\n\n  <title>', 1)
    else:
        page = re.sub(r'  <meta name="robots" content="noindex, nofollow">\n\n?', "", page)

    return page


# ---------------------------------------------------------------- publishing

STRIP_START = "  <!-- GD:STRIP start -->"
STRIP_END = "  <!-- GD:STRIP end -->"


def donor_wall(cfg, closed):
    """
    The people who gave, named on the page itself rather than promised a page
    later. Names come from CMU's own campaign page, which is where they are
    already public; anyone who gave anonymously is anonymous here too,
    because that is the only thing CMU hands out for them.

    GiveCampus does not publish what anybody gave, so a gift amount only
    exists here if somebody typed it in from the club's own gift report.
    Donors with an amount are ranked by it, highest first, and the rest keep
    the order CMU lists them in, which is newest first.
    """
    people = [d for d in (cfg.get("donorNames") or []) if (d.get("name") or "").strip()]
    withamt = [d for d in people if d.get("amount")]
    without = [d for d in people if not d.get("amount")]
    withamt.sort(key=lambda d: -int(d["amount"]))
    people = withamt + without
    ranked = bool(withamt)

    kicker = "Our donors"
    if people:
        items = "\n".join(
            '        <li class="gd-wall__name%s">%s%s</li>' % (
                " gd-wall__name--anon" if (d.get("name") or "").strip().lower() == "anonymous" else "",
                esc(d["name"].strip()),
                ('<span class="gd-wall__amount">%s</span>' % money(int(d["amount"])))
                if d.get("amount") else "")
            for d in people)
        body = '      <ul class="gd-wall__list%s">\n%s\n      </ul>' % (
            " gd-wall__list--ranked" if ranked else "", items)
        fine = ""
    else:
        body = '      <p class="gd-wall__empty">No gifts yet.</p>'
        fine = ""

    tail = ('\n      <p class="gd-challenge__fine">%s</p>' % fine) if fine else ""
    return """
<section class="section gd-challenge-section">
  <div class="container">
    <div class="gd-challenge gd-wall">
      <p class="gd-challenge__kicker">%s</p>
%s%s
    </div>
  </div>
</section>""" % (kicker, body, tail)


def strip_markup(cfg):
    """
    The site-wide banner. Its styles ride along inline so that putting the
    campaign up and taking it down never touches styles.css, and so the other
    five pages do not pay for a stylesheet they need for one day.
    """
    name = esc(cfg.get("name") or "Giving Day")
    date_text = esc(long_date(cfg["opensAt_dt"]))
    if cfg["status"] == "closed":
        line = "Thank you to everyone who gave on %s." % date_text
        action = "See where it went"
    elif giving_open(cfg):
        # Gifts are being taken right now, so the strip says so and the link
        # is an instruction rather than an invitation to read.
        line = "%s is %s. Donating is open now." % (name, date_text)
        action = "Donate"
    else:
        line = "%s is %s." % (name, date_text)
        action = "Read more"

    return "\n".join([
        STRIP_START,
        '  <style>',
        '    .gd-strip{background:var(--seal);background-image:var(--grain);'
        'font-family:var(--font-body);font-size:.84rem;line-height:1.4}',
        '    .gd-strip__in{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;'
        'gap:.3rem .8rem;padding:.6rem 1rem;text-align:center}',
        '    .gd-strip p{margin:0;color:var(--paper)}',
        '    .gd-strip a{color:var(--paper);text-decoration:underline;'
        'text-underline-offset:3px;font-weight:600;white-space:nowrap}',
        '    .gd-strip a:hover,.gd-strip a:focus-visible{color:var(--paper);text-decoration:none}',
        '  </style>',
        '  <aside class="gd-strip">',
        '    <div class="gd-strip__in">',
        '      <p>%s</p>' % line,
        '      <a href="/giving-day">%s</a>' % action,
        '    </div>',
        '  </aside>',
        STRIP_END,
    ])


FOOTER_LINK = '            <li><a href="/giving-day">Giving Day</a></li>\n'
FOOTER_ANCHOR = '            <li><a href="/contact">Contact / Join</a></li>\n'


def set_published(cfg, want_live, dry_run=False):
    """Add or remove the strip, the footer link and the sitemap entry."""
    changed = []

    for name in SITE_PAGES:
        path = os.path.join(ROOT, name)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        out = src

        # The strip, immediately after <body>. The removal pattern is the exact
        # inverse of the insertion, down to the surrounding newlines, so that
        # publishing and unpublishing leaves the file byte-for-byte as it was.
        out = re.sub(r"\n%s.*?%s\n" % (re.escape(STRIP_START), re.escape(STRIP_END)),
                     "", out, flags=re.S)
        if want_live:
            out = out.replace("<body>\n", "<body>\n\n" + strip_markup(cfg) + "\n", 1)

        # the footer link
        out = out.replace(FOOTER_LINK, "")
        if want_live:
            if FOOTER_ANCHOR not in out:
                die("%s has an unexpected footer; cannot add the Giving Day link" % name)
            out = out.replace(FOOTER_ANCHOR, FOOTER_ANCHOR + FOOTER_LINK, 1)

        if out != src:
            changed.append(name)
            if not dry_run:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(out)

    # the sitemap
    with open(SITEMAP, encoding="utf-8") as fh:
        src = fh.read()
    out = re.sub(r"  <url>\s*<loc>%s</loc>.*?</url>\n" % re.escape(PAGE_URL),
                 "", src, flags=re.S)
    if want_live:
        entry = ("  <url>\n"
                 "    <loc>%s</loc>\n"
                 "    <changefreq>daily</changefreq>\n"
                 "    <priority>0.9</priority>\n"
                 "  </url>\n" % PAGE_URL)
        out = out.replace("</urlset>", entry + "</urlset>", 1)
    if out != src:
        changed.append("sitemap.xml")
        if not dry_run:
            with open(SITEMAP, "w", encoding="utf-8") as fh:
                fh.write(out)

    return changed


def set_linked(value, dry_run=False):
    """Whether the rest of the site points at the page. Separate from status
    on purpose: a finished campaign can stay finished and stop being linked,
    which status alone cannot say."""
    with open(CONFIG, encoding="utf-8") as fh:
        src = fh.read()
    word = "true" if value else "false"
    if re.search(r'"linked":\s*(true|false)', src):
        out = re.sub(r'("linked":\s*)(true|false)', r'\1%s' % word, src, count=1)
    else:
        out = re.sub(r'("status":\s*"[a-z]+",\n)',
                     r'\1  "linked": %s,\n' % word, src, count=1)
        if out == src:
            die("could not add the linked field to data/giving-day.json")
    if not dry_run:
        with open(CONFIG, "w", encoding="utf-8") as fh:
            fh.write(out)


def set_status(status, dry_run=False):
    with open(CONFIG, encoding="utf-8") as fh:
        src = fh.read()
    out = re.sub(r'("status":\s*)"[a-z]+"', r'\1"%s"' % status, src, count=1)
    if out == src:
        # Either the field is missing, or it already says what we are about to
        # write. The second is not an error: re-running --publish on a page
        # that is already live is how you refresh the banner copy everywhere.
        if not re.search(r'"status":\s*"%s"' % status, src):
            die("could not find the status field in data/giving-day.json")
        return
    if not dry_run:
        with open(CONFIG, "w", encoding="utf-8") as fh:
            fh.write(out)


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--publish", action="store_true",
                   help="link the page from the whole site and let Google index it")
    g.add_argument("--unpublish", action="store_true",
                   help="remove every link to it and hide it from Google again")
    g.add_argument("--close", action="store_true",
                   help="keep the page up, but stop asking and say thank you")
    ap.add_argument("--dry-run", action="store_true", help="change nothing, just report")
    args = ap.parse_args()

    cfg = load()

    if args.publish:
        if not (cfg.get("donateUrl") or "").strip():
            die("donateUrl in data/giving-day.json is still empty.\n"
                "       Publishing now would put donate buttons on every page with\n"
                "       nowhere to send people. Paste the donation URL in first.")
        now = dt.datetime.now(dt.timezone.utc)
        if cfg["closesAt_dt"] < now:
            die("closesAt (%s) is in the past. Check the date before publishing."
                % long_date(cfg["closesAt_dt"]))
        set_status("live", args.dry_run)
        cfg["status"] = "live"
        set_linked(True, args.dry_run)
        cfg["linked"] = True
    elif args.unpublish:
        # Taking the page off the site is not the same as rewinding the
        # campaign. A closed page that gets unpublished stays closed: it
        # keeps its thank-you and its totals and simply stops being linked.
        # Sending it back to draft would put live donate buttons back on a
        # page for a day that has already happened, which is what this did
        # until 6 Dec 2026.
        set_linked(False, args.dry_run)
        cfg["linked"] = False
        if cfg["status"] == "live":
            set_status("draft", args.dry_run)
            cfg["status"] = "draft"
    elif args.close:
        set_status("closed", args.dry_run)
        cfg["status"] = "closed"

    # the page itself
    page = stamp_assets(build(cfg))
    with open(PAGE, encoding="utf-8") as fh:
        before = fh.read()
    page_changed = page != before
    if page_changed and not args.dry_run:
        with open(PAGE, "w", encoding="utf-8") as fh:
            fh.write(page)

    # the rest of the site, only when the live/draft state is being set
    others = []
    if args.publish or args.unpublish or args.close:
        # "linked" wins when it is there; without it the old rule stands, so
        # a config written before this existed behaves exactly as it did.
        linked = cfg.get("linked")
        if linked is None:
            linked = cfg["status"] != "draft"
        others = set_published(cfg, want_live=bool(linked),
                               dry_run=args.dry_run)

    verb = "Would update" if args.dry_run else "Updated"
    print("%s giving-day.html" % verb if page_changed else "No change to giving-day.html")
    if others:
        print("%s %s" % (verb, ", ".join(others)))

    print("\nstatus      %s" % cfg["status"])
    print("date        %s" % long_date(cfg["opensAt_dt"]))
    url = donate_url(cfg, "hero")
    print("donate url  %s" % (url if url else "NOT SET — buttons show 'coming soon'"))
    video = cfg.get("video") or {}
    vid = (video.get("youtubeId") or "").strip()
    vfile = (video.get("file") or "").strip()
    if vid:
        print("film        YouTube %s" % vid)
    elif vfile:
        size = ""
        path = os.path.join(ROOT, vfile)
        if os.path.exists(path):
            size = " (%.1f MB)" % (os.path.getsize(path) / 1048576.0)
        else:
            size = "  *** MISSING — check the path in data/giving-day.json ***"
        print("film        %s%s" % (vfile, size))
    else:
        print("film        NOT SET — player shows a placeholder")
    if cfg["status"] == "draft":
        print("\nThis page is not linked from anywhere and carries noindex.")
        print("When you are ready:  python3 scripts/giving_day.py --publish")


if __name__ == "__main__":
    main()
