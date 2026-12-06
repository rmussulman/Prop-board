"""Projections for one upcoming game, using the season's box scores and today's injury report.

Writes data/model/<odds event id>.json with each player's projected minutes, points, rebounds,
assists and threes, plus who is listed out. The runner calls this when it scans a game.

Test:  python jobs/project.py "Phoenix Suns" "Houston Rockets"
"""
import datetime as dt
import json
import pathlib
import re
import sys
from zoneinfo import ZoneInfo

import model
from results import fetch

INJURIES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
OUT = pathlib.Path("data/model")
EASTERN = ZoneInfo("America/New_York")
_state = {}


def nick(team):
    return team.split()[-1].lower()


def state():
    """Season state built from every saved box score (cached for the life of the process)."""
    if "st" not in _state:
        games = model.load_games()
        _, st = model.walk(games, start_eval="99999999")
        _state["st"] = st
        _state["last_date"] = games[-1]["date"] if games else ""
    return _state["st"]


def injuries():
    """{team nickname: {normalized player name: status}} from ESPN's injury report."""
    out = {}
    try:
        for t in fetch(INJURIES).get("injuries", []):
            out[nick(t["displayName"])] = {model.norm(i["athlete"]["displayName"]): i.get("status", "")
                                           for i in t.get("injuries", [])}
    except Exception as e:  # the projection still runs, just without today's report
        print(f"Injury report unavailable: {e}")
    return out


def roster(st, team):
    """Players whose latest game was for this team within its last 10 games."""
    recent = sorted({h["date"] for h in st.team_games.get(team, [])})[-10:]
    return {pid: hist for pid, hist in st.player.items() if hist and hist[-1]["team"] == team and hist[-1]["date"] in recent}


def team_name(st, name):
    """Match the odds service's team name to ESPN's ('Los Angeles Clippers' vs 'LA Clippers')."""
    for t in st.team_games:
        if nick(t) == nick(name):
            return t
    return name


def project_game(away, home, date=None, inj=None):
    st = state()
    date = date or dt.datetime.now(EASTERN).strftime("%Y%m%d")
    inj = injuries() if inj is None else inj
    away, home = team_name(st, away), team_name(st, home)
    out = {"away": away, "home": home, "date": date, "box_through": _state.get("last_date"),
           "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "spread": model.SPREAD, "players": {}, "out": []}
    for team, opp, is_home in ((away, home, False), (home, away, True)):
        report = inj.get(nick(team), {})
        players = roster(st, team)
        playing = set()
        for pid, hist in players.items():
            status = report.get(model.norm(hist[-1]["name"]), "")
            if status == "Out":
                out["out"].append({"name": hist[-1]["name"], "team": team})
            else:
                playing.add(pid)
        _, missing = st.missing_share(team, date, playing)
        for pid in playing:
            hist = players[pid]
            pr = st.project(pid, team, opp, is_home, date, missing)
            if not pr or pr["min"] < 8:
                continue
            name = hist[-1]["name"]
            out["players"][model.norm(name)] = {
                "name": name, "team": team, "status": report.get(model.norm(name), ""),
                "games": len(hist), **{k: round(v, 2) for k, v in pr.items()}}
    return out


def save(event_id, away, home, date=None):
    proj = project_game(away, home, date)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{event_id}.json").write_text(json.dumps(proj, separators=(",", ":")))
    return proj


if __name__ == "__main__":
    p = project_game(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None,
                     inj=None if "--no-injuries" not in sys.argv else {})
    print(f"{p['away']} at {p['home']}, box scores through {p['box_through']}. Out: {[o['name'] for o in p['out']]}")
    for k, v in sorted(p["players"].items(), key=lambda kv: -kv[1]["pts"]):
        print(f"  {v['name']:26} {v['team'].split()[-1]:10} min {v['min']:5.1f}  pts {v['pts']:5.1f}  reb {v['reb']:4.1f}  ast {v['ast']:4.1f}  3pm {v['threes']:3.1f} {v['status']}")
