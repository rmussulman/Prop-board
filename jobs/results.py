"""Fetch final scores and player stats for every scanned game, so the board can grade its picks.

Uses ESPN's public scoreboard and box scores (free, no key, no odds credits). Writes
data/results/<odds event id>.json once a game is final.

Test without writing anything:  python jobs/results.py --date 20261204
"""
import datetime as dt
import json
import pathlib
import re
import sys
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
SCANS = pathlib.Path("data/scans")
OUT = pathlib.Path("data/results")
EASTERN = ZoneInfo("America/New_York")
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (prop-board results job)"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.load(res)


def nick(team):
    """Team nickname, the last word: 'Los Angeles Clippers' and 'LA Clippers' both give 'clippers'."""
    return team.split()[-1].lower()


def norm(name):
    """Player name for matching across sources: no accents, punctuation or Jr./III."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.sub(r"[^a-z0-9 ]", " ", name).split() if w not in SUFFIXES]
    return " ".join(words)


def scoreboard(date):
    games = []
    for ev in fetch(f"{ESPN}/scoreboard?dates={date}").get("events", []):
        comp = ev["competitions"][0]
        side = {c["homeAway"]: c for c in comp["competitors"]}
        games.append({"espn_id": ev["id"], "completed": ev["status"]["type"].get("completed", False),
                      "home": nick(side["home"]["team"]["displayName"]), "away": nick(side["away"]["team"]["displayName"]),
                      "home_score": int(side["home"].get("score") or 0), "away_score": int(side["away"].get("score") or 0)})
    return games


def made(v):
    """'3-7' -> 3"""
    try:
        return int(str(v).split("-")[0])
    except ValueError:
        return 0


def num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def box(espn_id):
    """{normalized name: {name, pts, reb, ast, threes, stl, blk, to}}; players who did not play are left out."""
    players = {}
    for team in fetch(f"{ESPN}/summary?event={espn_id}").get("boxscore", {}).get("players", []):
        for st in team.get("statistics", []):
            labels = [l.upper() for l in st.get("labels", [])]
            col = {l: i for i, l in enumerate(labels)}
            for a in st.get("athletes", []):
                stats = a.get("stats") or []
                if a.get("didNotPlay") or not stats:
                    continue
                g = lambda label: stats[col[label]] if label in col and col[label] < len(stats) else None
                players[norm(a["athlete"]["displayName"])] = {
                    "name": a["athlete"]["displayName"], "pts": num(g("PTS")), "reb": num(g("REB")),
                    "ast": num(g("AST")), "threes": made(g("3PT")), "stl": num(g("STL")),
                    "blk": num(g("BLK")), "to": num(g("TO"))}
    return players


def test(date):
    for g in scoreboard(date):
        print(f"{g['away']} at {g['home']}: {g['away_score']}-{g['home_score']}, final={g['completed']}")
        if g["completed"]:
            p = box(g["espn_id"])
            print(f"  {len(p)} players with stats, e.g. {list(p.values())[:2]}")


def main():
    try:
        index = json.loads((SCANS / "index.json").read_text())
    except (OSError, ValueError):
        print("No scans yet.")
        return
    now = dt.datetime.now(dt.timezone.utc)
    boards = {}
    done = 0
    for e in index:
        start = dt.datetime.fromisoformat(e["commence"].replace("Z", "+00:00"))
        out = OUT / f"{e['id']}.json"
        if out.exists() or now - start < dt.timedelta(hours=2, minutes=30):
            continue
        date = start.astimezone(EASTERN).strftime("%Y%m%d")
        if date not in boards:
            boards[date] = scoreboard(date)
        match = [g for g in boards[date] if g["home"] == nick(e["home"]) and g["away"] == nick(e["away"])]
        if not match or not match[0]["completed"]:
            print(f"{e['away']} at {e['home']}: not final yet")
            continue
        g = match[0]
        result = {"id": e["id"], "espn_id": g["espn_id"], "home_score": g["home_score"],
                  "away_score": g["away_score"], "players": box(g["espn_id"])}
        OUT.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, separators=(",", ":")))
        done += 1
        print(f"{e['away']} at {e['home']}: {g['away_score']}-{g['home_score']}, {len(result['players'])} players")
    print(f"Saved {done} new results.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--date":
        test(sys.argv[2])
    else:
        main()
