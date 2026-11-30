#!/bin/zsh
# One scheduled pass: read the totals off CMU, and if they moved, publish.
#
# Driven by the LaunchAgent org.cmuwushu.givingday-sync. It runs as you, on
# your Mac, because CMU's Cloudflare check only lets a real Chrome window
# through -- see the header of scripts/giving_day_sync.py. It therefore does
# nothing useful while the machine is asleep or the screen is locked, which
# is a limit of the site, not of the schedule.
#
# Outside the campaign window the Python exits immediately, so this can stay
# loaded after the day is over.
#
#   launchctl unload ~/Library/LaunchAgents/org.cmuwushu.givingday-sync.plist
#
# stops it for good. Log: scripts/../.giving-day-sync.log

set -u
cd "$(dirname "$0")/.." || exit 1

PY=/usr/local/bin/python3           # the one with Pillow and playwright
LOG="$PWD/.giving-day-sync.log"
stamp() { date "+%Y-%m-%d %H:%M:%S"; }

echo "[$(stamp)] run" >> "$LOG"

# Don't fight a hand edit: if the tree is dirty beyond what we own, stay out.
if [ -n "$(git status --porcelain -- ':!data/giving-day.json' ':!giving-day.html' ':!.giving-day-sync.log')" ]; then
  echo "[$(stamp)] working tree has other changes; skipping" >> "$LOG"
  exit 0
fi

"$PY" scripts/giving_day_sync.py >> "$LOG" 2>&1

if [ -n "$(git status --porcelain data/giving-day.json giving-day.html)" ]; then
  git add data/giving-day.json giving-day.html
  git commit -q -m "Giving Day: totals from CMU [skip ci]" >> "$LOG" 2>&1
  if git push -q origin main >> "$LOG" 2>&1; then
    echo "[$(stamp)] pushed" >> "$LOG"
  else
    # Someone else pushed first. Rebase onto them and try once more; if that
    # fails too, leave it for the next run rather than forcing anything.
    git pull --rebase -q origin main >> "$LOG" 2>&1 \
      && git push -q origin main >> "$LOG" 2>&1 \
      && echo "[$(stamp)] pushed after rebase" >> "$LOG" \
      || echo "[$(stamp)] push failed; leaving it for the next run" >> "$LOG"
  fi
else
  echo "[$(stamp)] no change" >> "$LOG"
fi
