"""NBA player projection model: points, rebounds, assists and threes.

Each projection uses only games played before the one being projected:
  minutes   recent minutes, weighted toward the latest games, cut on the second night of a back-to-back
  rate      the player's per-minute production, weighted toward recent games and pulled toward the
            average for his position until he has enough minutes for his own numbers to be trusted
  opponent  how much of that stat the opponent has allowed compared with the league
  pace      how many possessions the two teams usually play
  home      a small home-court adjustment
  teammates when regulars on his team sit out, his minutes and shot volume go up

Run directly to backtest on the season so far:  python jobs/model.py
"""
import glob
import json
import math
import re
import unicodedata
from collections import defaultdict

STATS = ["pts", "reb", "ast", "threes"]
USAGE_STATS = {"pts": 1.0, "ast": 0.6, "threes": 1.0, "reb": 0.2}  # how strongly each stat follows extra shot volume
SEASON_START = "20261020"  # regular season; earlier dates are preseason

# tuned on the season so far by backtest() below
PARAMS = {
    "hl_min": 8.0,        # half-life in games for minutes
    "hl_rate": 50.0,      # half-life in games for per-minute rates
    "prior_min": 30.0,    # minutes of position-average production mixed into each player's rate
    "opp_games": 20.0,    # opponent games before its numbers count half
    "home": 0.0,          # home bump to production (the backtest found none worth keeping)
    "b2b_min": -0.03,     # minutes change on the second night of a back-to-back
    "k_min": 0.5,         # minutes boost per share of team usage missing beyond the team's recent normal
    "k_rate": 0.35,       # rate boost per share of team usage missing (scaled by USAGE_STATS)
}
# game-to-game spread around a projection: variance = SPREAD[stat]^2 * projection (refit by backtest()).
# The board applies its own calibration on top (MODEL_CAL in prop-edge-board.html): projections x ~1.035,
# spread 1.76/1.17/1.17/1.17, and a 75/25 mix of a count model and a bell curve.
SPREAD = {"pts": 1.95, "reb": 1.30, "ast": 1.17, "threes": 1.17}


def norm(name):
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(w for w in re.sub(r"[^a-z0-9 ]", " ", name).split() if w not in {"jr", "sr", "ii", "iii", "iv", "v"})


def usage(p):
    return p["fga"] + 0.44 * p["fta"] + p["tov"]


def load_games(path="data/box"):
    games = []
    for f in sorted(glob.glob(f"{path}/*.json")):
        for g in json.load(open(f))["games"]:
            if g["date"] >= SEASON_START and g["players"]:
                games.append(g)
    games.sort(key=lambda g: (g["date"], g.get("start") or ""))
    return games


def day_number(date):
    import datetime as dt
    return dt.date(int(date[:4]), int(date[4:6]), int(date[6:])).toordinal()


def decayed(values, half_life):
    """Weighted average with the latest value weighted most."""
    tw = tv = 0.0
    for i, v in enumerate(reversed(values)):
        w = 0.5 ** (i / half_life)
        tw += w
        tv += w * v
    return tv / tw if tw else 0.0


class State:
    """Everything known before a given date: player histories, team histories, league averages."""

    def __init__(self):
        self.player = defaultdict(list)          # pid -> [dict(min, stats..., usage, date, team)]
        self.team_games = defaultdict(list)      # team -> [dict(date, poss, usage, allowed{stat})]
        self.pos_rate = defaultdict(lambda: [0.0, 0.0])  # (pos, stat) -> [stat total, minutes]
        self.league = defaultdict(float)
        self.league_n = 0
        self.missing_hist = defaultdict(list)    # team -> missing share in each game

    def add(self, g):
        teams = {g["home"]: g["away"], g["away"]: g["home"]}
        totals = {t: defaultdict(float) for t in teams}
        for p in g["players"]:
            if p["dnp"] or p["min"] <= 0:
                continue
            t = totals[p["team"]]
            for s in STATS + ["fga", "fta", "tov", "oreb"]:
                t[s] += p[s]
            t["usage"] += usage(p)
            self.player[p["id"]].append({"min": p["min"], **{s: p[s] for s in STATS}, "usage": usage(p),
                                         "date": g["date"], "team": p["team"], "pos": p["pos"], "name": p["name"],
                                         "starter": bool(p.get("starter"))})
            for s in STATS:
                pr = self.pos_rate[(p["pos"], s)]
                pr[0] += p[s]
                pr[1] += p["min"]
        for team, opp in teams.items():
            t, o = totals[team], totals[opp]
            poss = t["fga"] + 0.44 * t["fta"] - t["oreb"] + t["tov"]
            self.team_games[team].append({"date": g["date"], "poss": poss, "usage": t["usage"],
                                          "allowed": {s: o[s] for s in STATS}})
            self.league["poss"] += poss
            for s in STATS:
                self.league[s] += o[s]
            self.league_n += 1

    # ---- pieces of a projection ----
    def regulars(self, team, date):
        """Players averaging 18+ minutes for this team in its last 10 games, with their usage per game."""
        recent = sorted({h["date"] for h in self.team_games[team]})[-10:]
        out = {}
        for pid, hist in self.player.items():
            mine = [h for h in hist if h["team"] == team and h["date"] in recent]
            if len(mine) >= 3 and sum(h["min"] for h in mine) / len(mine) >= 18:
                out[pid] = sum(h["usage"] for h in mine) / len(mine)
        return out

    def missing_share(self, team, date, playing_ids):
        """Usage share of regulars sitting out, compared with how many were out in the team's recent games.
        Positive means more of the usual rotation is missing than lately."""
        regs = self.regulars(team, date)
        team_use = decayed([h["usage"] for h in self.team_games[team]], 10) or 1.0
        share = min(sum(u for pid, u in regs.items() if pid not in playing_ids) / team_use, 0.6)
        recent = self.missing_hist[team][-6:]
        normal = sum(recent) / len(recent) if recent else 0.0
        return share, share - normal

    def project(self, pid, team, opp, is_home, date, missing, P=PARAMS, starter=None):
        hist = self.player.get(pid, [])
        if len(hist) < 3:
            return None
        pos = hist[-1]["pos"]
        mins = decayed([h["min"] for h in hist], P["hl_min"])
        if starter is not None:
            # tonight's role is known (lineups are out about 30 minutes before tip-off):
            # use his minutes from games in the same role, or scale if he rarely plays that role
            same = [h["min"] for h in hist if h.get("starter") == starter]
            usual_start = sum(1 for h in hist[-10:] if h.get("starter")) / len(hist[-10:])
            if len(same) >= 3:
                mins = decayed(same, P["hl_min"])
            elif starter and usual_start < 0.5:
                mins *= P.get("promote", 1.3)
            elif not starter and usual_start >= 0.5:
                mins *= P.get("demote", 0.75)
        last_day = day_number(hist[-1]["date"])
        if day_number(date) - last_day == 1:
            mins *= 1 + P["b2b_min"]
        mins *= 1 + P["k_min"] * missing
        mins = min(mins, 42.0)
        league_poss = self.league["poss"] / max(self.league_n, 1)
        tg, og = self.team_games.get(team, []), self.team_games.get(opp, [])
        pace = 1.0
        if tg and og:
            tp, op = decayed([h["poss"] for h in tg], 10), decayed([h["poss"] for h in og], 10)
            pace = (tp + op) / (2 * league_poss)
        out = {"min": mins}
        w = [0.5 ** (i / P["hl_rate"]) for i in range(len(hist))][::-1]
        wmin = sum(wi * h["min"] for wi, h in zip(w, hist))
        for s in STATS:
            pr = self.pos_rate.get((pos, s), [0, 1])
            prior = pr[0] / pr[1] if pr[1] else 0
            rate = (sum(wi * h[s] for wi, h in zip(w, hist)) + prior * P["prior_min"]) / (wmin + P["prior_min"])
            oppf = 1.0
            if og:
                league_allowed = self.league[s] / max(self.league_n, 1)
                allowed = decayed([h["allowed"][s] for h in og], 10)
                trust = len(og) / (len(og) + P["opp_games"])
                if league_allowed > 0:
                    oppf = 1 + trust * (allowed / league_allowed / pace - 1)
            boost = 1 + P["k_rate"] * USAGE_STATS[s] * missing
            home = 1 + (P["home"] if is_home else -P["home"])
            out[s] = mins * rate * oppf * pace * boost * home
        return out


def walk(games, P=PARAMS, start_eval="20261110"):
    """Project every player-game from what was known before it. Returns rows of (date, name, stat, projection, actual, baselines)."""
    st = State()
    rows = []
    by_date = defaultdict(list)
    for g in games:
        by_date[g["date"]].append(g)
    for date in sorted(by_date):
        if date >= start_eval:
            for g in by_date[date]:
                for team, opp, is_home in ((g["home"], g["away"], True), (g["away"], g["home"], False)):
                    playing = {p["id"] for p in g["players"] if p["team"] == team and not p["dnp"] and p["min"] > 0}
                    share, missing = st.missing_share(team, date, playing)
                    st.missing_hist[team].append(share)
                    for p in g["players"]:
                        if p["team"] != team or p["dnp"] or p["min"] <= 0:
                            continue
                        hist = st.player.get(p["id"], [])
                        if len(hist) < 5:
                            continue
                        pr = st.project(p["id"], team, opp, is_home, date, missing, P,
                                        starter=bool(p.get("starter")) if P.get("use_starters") else None)
                        if not pr:
                            continue
                        season = {s: sum(h[s] for h in hist) / len(hist) for s in STATS}
                        last10 = {s: sum(h[s] for h in hist[-10:]) / len(hist[-10:]) for s in STATS}
                        for s in STATS:
                            rows.append((date, p["name"], s, pr[s], p[s], season[s], last10[s], missing))
        if date < start_eval:
            for g in by_date[date]:
                for team in (g["home"], g["away"]):
                    playing = {p["id"] for p in g["players"] if p["team"] == team and not p["dnp"] and p["min"] > 0}
                    st.missing_hist[team].append(st.missing_share(team, date, playing)[0])
        for g in by_date[date]:
            st.add(g)
    return rows, st


def score(rows):
    out = {}
    for s in STATS:
        r = [x for x in rows if x[2] == s]
        if not r:
            continue
        mae = lambda i: sum(abs(x[i] - x[4]) for x in r) / len(r)
        out[s] = {"n": len(r), "model": mae(3), "season_avg": mae(5), "last10_avg": mae(6),
                  "bias": sum(x[3] - x[4] for x in r) / len(r)}
    return out


def spread_fit(rows):
    """Game-to-game spread around the projection, as sd = c * sqrt(projection), per stat."""
    out = {}
    for s in STATS:
        r = [x for x in rows if x[2] == s and x[3] > 0.5]
        out[s] = math.sqrt(sum((x[4] - x[3]) ** 2 / x[3] for x in r) / len(r)) if r else 1.0
    return out


def backtest():
    games = load_games()
    rows, _ = walk(games)
    res = score(rows)
    print(f"{len(games)} games. Projections from Nov 10 on, players with 5+ earlier games.\n")
    print(f"{'stat':8}{'n':>7}{'model':>9}{'season':>9}{'last 10':>9}{'bias':>8}   (average miss per player-game)")
    for s, v in res.items():
        print(f"{s:8}{v['n']:>7}{v['model']:>9.2f}{v['season_avg']:>9.2f}{v['last10_avg']:>9.2f}{v['bias']:>8.2f}")
    print("\nspread c (sd = c*sqrt(proj)):", {k: round(v, 2) for k, v in spread_fit(rows).items()})
    return res


if __name__ == "__main__":
    backtest()
