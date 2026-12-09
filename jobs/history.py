"""Collect the books' past prop lines for this season, for the model backtest (paid plans only).

For each game from START_DATE to yesterday, saves one snapshot of every book's lines taken an hour
before tip-off (the same moment the live scans use) to data/history/<event id>.json, plus
data/history/index.json. Resumable: games already saved are skipped. Stops early to keep a reserve
of credits for the nightly scans.

Cost: 1 credit per day for the game list, 10 per market per game for the lines.
"""
import datetime as dt
import json
import os
import pathlib
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from closing_lines import BOOKS, get, iso  # noqa: E402

SPORT = "basketball_nba"
MARKETS = (os.environ.get("MARKETS") or "player_points,player_rebounds,player_assists,player_threes,player_points_rebounds_assists").split(",")
OUT = pathlib.Path(os.environ.get("OUT_DIR") or "data/history")
START = os.environ.get("START_DATE") or "2026-11-10"
RESERVE = int(os.environ.get("CREDIT_RESERVE") or 3000)
MAX_GAMES = int(os.environ.get("MAX_GAMES") or 400)
BEFORE_TIP = dt.timedelta(minutes=int(os.environ.get("BEFORE_MIN") or 60))


def parse(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00"))


def main():
    if not os.environ.get("ODDS_API_KEY"):
        sys.exit("The ODDS_API_KEY secret is missing.")
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        index = json.loads((OUT / "index.json").read_text())
    except (OSError, ValueError):
        index = []
    have = {e["id"] for e in index}
    day = dt.date.fromisoformat(START)
    today = dt.datetime.now(dt.timezone.utc).date()
    saved = 0
    left = None
    while day < today and saved < MAX_GAMES:
        # games tipping off from noon Eastern this day to the early hours of the next (UTC window)
        frm = dt.datetime(day.year, day.month, day.day, 15, tzinfo=dt.timezone.utc)
        resp, left_h = get(f"/historical/sports/{SPORT}/events", date=iso(frm),
                           commenceTimeFrom=iso(frm), commenceTimeTo=iso(frm + dt.timedelta(hours=16)))
        left = left_h or left
        events = (resp or {}).get("data", []) if isinstance(resp, dict) else []
        for ev in events:
            if ev["id"] in have:
                continue
            if left is not None and int(float(left)) < RESERVE + 60:
                print(f"Stopping with {left} credits left, to keep {RESERVE} for the nightly scans.")
                (OUT / "index.json").write_text(json.dumps(index, indent=1))
                return
            when = parse(ev["commence_time"]) - BEFORE_TIP
            snap, left_o = get(f"/historical/sports/{SPORT}/events/{ev['id']}/odds", date=iso(when),
                               bookmakers=BOOKS, markets=",".join(MARKETS), oddsFormat="american")
            left = left_o or left
            if not snap or not snap.get("data"):
                print(f"{day} {ev['away_team']} at {ev['home_team']}: no lines")
                continue
            (OUT / f"{ev['id']}.json").write_text(json.dumps(snap["data"], separators=(",", ":")))
            index.append({"id": ev["id"], "away": ev["away_team"], "home": ev["home_team"],
                          "commence": ev["commence_time"], "snapshot": snap.get("timestamp")})
            have.add(ev["id"])
            saved += 1
            books = len(snap["data"].get("bookmakers", []))
            print(f"{day} {ev['away_team']} at {ev['home_team']}: {books} books. Credits left: {left}")
            time.sleep(0.3)
        (OUT / "index.json").write_text(json.dumps(index, indent=1))
        day += dt.timedelta(days=1)
    print(f"Saved {saved} games. Credits left: {left}")


if __name__ == "__main__":
    main()
