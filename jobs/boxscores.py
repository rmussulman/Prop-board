"""Collect every NBA box score of the season from ESPN, for the projection model.

Saves one file per day at data/box/<YYYYMMDD>.json with each finished game's player lines.
Days already saved with all games final are skipped, so daily runs only add new games.
"""
import datetime as dt
import json
import pathlib
import time
import urllib.error
from zoneinfo import ZoneInfo

from results import ESPN, fetch

OUT = pathlib.Path("data/box")
SEASON_START = dt.date(2026, 10, 15)
EASTERN = ZoneInfo("America/New_York")


def split(v):
    """'7-15' -> (7, 15)"""
    try:
        a, b = str(v).split("-")
        return int(a), int(b)
    except ValueError:
        return 0, 0


def minutes(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def game(espn_id, date):
    s = fetch(f"{ESPN}/summary?event={espn_id}")
    comp = s["header"]["competitions"][0]
    sides = {c["team"]["id"]: c for c in comp["competitors"]}
    g = {"espn_id": espn_id, "date": date, "start": comp.get("date"), "players": []}
    for c in comp["competitors"]:
        key = "home" if c["homeAway"] == "home" else "away"
        g[key] = c["team"]["displayName"]
        g[key + "_score"] = num(c.get("score"))
    for team in s.get("boxscore", {}).get("players", []):
        tid = team["team"]["id"]
        is_home = sides.get(tid, {}).get("homeAway") == "home"
        for st in team.get("statistics", []):
            col = {l.upper(): i for i, l in enumerate(st.get("labels", []))}
            for a in st.get("athletes", []):
                stats = a.get("stats") or []
                v = lambda label: stats[col[label]] if label in col and col[label] < len(stats) else None
                fgm, fga = split(v("FG"))
                tpm, tpa = split(v("3PT"))
                ftm, fta = split(v("FT"))
                dnp = bool(a.get("didNotPlay")) or not stats
                g["players"].append({
                    "id": a["athlete"].get("id"), "name": a["athlete"]["displayName"],
                    "pos": (a["athlete"].get("position") or {}).get("abbreviation", ""),
                    "team": team["team"]["displayName"], "home": is_home,
                    "starter": bool(a.get("starter")), "dnp": dnp, "reason": a.get("reason", ""),
                    "min": 0.0 if dnp else minutes(v("MIN")),
                    "pts": num(v("PTS")), "reb": num(v("REB")), "oreb": num(v("OREB")), "ast": num(v("AST")),
                    "threes": tpm, "tpa": tpa, "fgm": fgm, "fga": fga, "ftm": ftm, "fta": fta,
                    "tov": num(v("TO")), "stl": num(v("STL")), "blk": num(v("BLK"))})
    return g


def main():
    today = dt.datetime.now(EASTERN).date()
    day = SEASON_START
    added = 0
    while day < today:
        date = day.strftime("%Y%m%d")
        path = OUT / f"{date}.json"
        saved = json.loads(path.read_text()) if path.exists() else None
        if saved is None or not saved.get("complete"):
            try:
                board = fetch(f"{ESPN}/scoreboard?dates={date}").get("events", [])
                have = {g["espn_id"]: g for g in (saved or {}).get("games", [])}
                games, complete = [], True
                for ev in board:
                    if ev["id"] in have:
                        games.append(have[ev["id"]])
                    elif ev["status"]["type"].get("completed"):
                        games.append(game(ev["id"], date))
                        added += 1
                        time.sleep(0.3)
                    else:
                        complete = False  # postponed or not final yet; try again next run
                OUT.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"date": date, "complete": complete, "games": games}, separators=(",", ":")))
                print(f"{date}: {len(games)} games")
            except (urllib.error.URLError, KeyError, ValueError) as e:
                print(f"{date}: skipped this run ({e})")
        day += dt.timedelta(days=1)
    print(f"Added {added} games.")


if __name__ == "__main__":
    main()
