"""On-demand odds pull. Reads data/requests/pull.json, saves data/live/latest.json, data/live/status.json and the day's picks.

Request fields (all optional except mode):
  mode         "balance" (free: only reports credits left) or "pull"
  hours        pull games starting within this many hours (default 20)
  teams        only games with one of these words in a team name, e.g. ["Lakers"]
  max_credits  never spend more than this in one pull (default 130)
  reserve      never go below this many credits (default 1000), so the game-day scans keep working
"""
import datetime as dt
import json
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(__file__))
from closing_lines import BOOKS, SPORTS, get, iso  # noqa: E402

SPORT = "basketball_nba"
ALTERNATES = ["player_points_alternate", "player_rebounds_alternate", "player_assists_alternate", "player_threes_alternate"]
MARKETS = SPORTS[SPORT] + ALTERNATES      # 1 credit each per game
REQUEST = pathlib.Path("data/requests/pull.json")
OUT = pathlib.Path("data/live")


def choose(events, teams, max_credits, left, reserve):
    """Games to pull, soonest first, within the spending limit and the reserve."""
    if teams:
        events = [e for e in events if any(t.lower() in (e["away_team"] + " " + e["home_team"]).lower() for t in teams)]
    events = sorted(events, key=lambda e: e["commence_time"])
    afford = max(0, min(max_credits, left - reserve)) // len(MARKETS)
    return events[:afford], events[afford:]


def main():
    req = json.loads(REQUEST.read_text())
    if not os.environ.get("ODDS_API_KEY"):
        sys.exit("The ODDS_API_KEY secret is missing.")
    now = dt.datetime.now(dt.timezone.utc)
    OUT.mkdir(parents=True, exist_ok=True)
    _, left = get("/sports")              # free call that reports the balance
    if left is None:
        sys.exit("Could not read the credit balance, so nothing was pulled.")
    before = left = int(float(left))
    status = {"mode": req.get("mode"), "at": iso(now), "credits_before": before, "pulled": [], "skipped": []}
    if req.get("mode") == "pull":
        events, _ = get(f"/sports/{SPORT}/events", commenceTimeFrom=iso(now),
                        commenceTimeTo=iso(now + dt.timedelta(hours=float(req.get("hours", 20)))))   # free call
        take, skip = choose(events or [], req.get("teams"), int(req.get("max_credits", 130)), left, int(req.get("reserve", 1000)))
        games = []
        for ev in take:
            odds, l = get(f"/sports/{SPORT}/events/{ev['id']}/odds", bookmakers=BOOKS, markets=",".join(MARKETS), oddsFormat="american")
            if l is not None:
                left = int(float(l))
            name = f"{ev['away_team']} at {ev['home_team']}"
            n = sum(len(m["outcomes"]) for b in (odds or {}).get("bookmakers", []) for m in b["markets"] if m["key"] != "h2h")
            if odds and n:
                games.append({**odds, "captured": iso(dt.datetime.now(dt.timezone.utc))})
                status["pulled"].append({"game": name, "prices": n})
            else:
                status["skipped"].append({"game": name, "why": "no props posted yet"})
        status["skipped"] += [{"game": f"{e['away_team']} at {e['home_team']}", "why": "spending limit"} for e in skip]
        (OUT / "latest.json").write_text(json.dumps({"captured": iso(now), "games": games}, separators=(",", ":")))
    status["credits_left"] = left
    (OUT / "status.json").write_text(json.dumps(status, indent=1))
    print(json.dumps(status, indent=1))
    if req.get("mode") == "pull":
        import picks
        picks.main()


if __name__ == "__main__":
    main()
