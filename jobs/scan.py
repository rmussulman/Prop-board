"""Scan each NBA game once, about an hour before tip-off, and save the prices for the board.

Saves the full odds response to data/scans/<event id>.json and keeps data/scans/index.json listing
recent games. The board loads these when it opens and finds the bets itself, using your settings.
"""
import datetime as dt
import json
import os
import pathlib

from closing_lines import BOOKS, SPORTS, get, iso

EARLIEST_MIN = int(os.environ.get("EARLIEST_MIN", "40"))   # scan no later than this many minutes before tip-off
LATEST_MIN = int(os.environ.get("LATEST_MIN", "100"))      # and no earlier than this
OUT = pathlib.Path(os.environ.get("SCAN_DIR", "data/scans"))


def load_index():
    try:
        return json.loads((OUT / "index.json").read_text())
    except (OSError, ValueError):
        return []


def main():
    if not os.environ.get("ODDS_API_KEY"):
        raise SystemExit("The ODDS_API_KEY secret is missing. Add it under Settings > Secrets and variables > Actions.")
    now = dt.datetime.now(dt.timezone.utc)
    index = load_index()
    done = {e["id"] for e in index}
    added = 0
    for sport, markets in SPORTS.items():
        events, _ = get(f"/sports/{sport}/events",
                        commenceTimeFrom=iso(now + dt.timedelta(minutes=EARLIEST_MIN)),
                        commenceTimeTo=iso(now + dt.timedelta(minutes=LATEST_MIN)))
        for ev in events or []:
            if ev["id"] in done:
                continue
            odds, left = get(f"/sports/{sport}/events/{ev['id']}/odds", bookmakers=BOOKS,
                             markets=",".join(markets), oddsFormat="american")
            if not odds:
                continue
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / f"{ev['id']}.json").write_text(json.dumps(odds, separators=(",", ":")))
            index.append({"id": ev["id"], "sport": sport, "away": ev["away_team"], "home": ev["home_team"],
                          "commence": ev["commence_time"], "captured": iso(now)})
            added += 1
            books = len(odds.get("bookmakers", []))
            print(f"Scanned {ev['away_team']} at {ev['home_team']}: {books} books. Credits left: {left}")
    # keep the list short: games from the last day and a half
    cutoff = now - dt.timedelta(hours=36)
    index = [e for e in index if dt.datetime.fromisoformat(e["commence"].replace("Z", "+00:00")) > cutoff]
    index.sort(key=lambda e: e["commence"])
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.json").write_text(json.dumps(index, indent=1))
    if not added:
        print(f"No new games tipping off in {EARLIEST_MIN} to {LATEST_MIN} minutes.")


if __name__ == "__main__":
    main()
