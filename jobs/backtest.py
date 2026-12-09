"""Backtest the projection model against the books' past prop lines.

Uses data/history (or another folder of saved odds, e.g. data/scans) and data/box. For each past line:
the market's chance (average of the books' prices with their margin removed), the model's chance
(as of that morning, same calibration as the board), and what happened. Reports who was closer,
how the model's picks would have done at $25 each, and what calibration fits best.

Run:  python jobs/backtest.py [odds folder] [books comma-separated]
"""
import datetime as dt
import glob
import json
import math
import os
import sys
from collections import defaultdict
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))
import model as M  # noqa: E402

EASTERN = ZoneInfo("America/New_York")
STAT = {"player_points": ["pts"], "player_rebounds": ["reb"], "player_assists": ["ast"], "player_threes": ["threes"],
        "player_points_rebounds_assists": ["pts", "reb", "ast"]}
# same calibration as MODEL_CAL on the board
CAL_MEAN = {"pts": 1.036, "reb": 1.028, "ast": 1.039, "threes": 1.036}
CAL_SPREAD = {"pts": 1.76, "reb": 1.17, "ast": 1.17, "threes": 1.17}
LOPSIDED = 0.75


def dec(a):
    return 1 + a / 100 if a > 0 else 1 + 100 / -a


def count_cdf(k, mu, c):
    if k < 0:
        return 0.0
    v = c * c * mu
    if v <= mu * 1.0001:
        p = math.exp(-mu); s = p
        for i in range(1, k + 1):
            p *= mu / i; s += p
        return min(1, s)
    r = mu * mu / (v - mu); q = mu / (r + mu); p = (1 - q) ** r; s = p
    for i in range(1, k + 1):
        p *= (i - 1 + r) / i * q; s += p
    return min(1, s)


def p_over(line, proj, keys):
    mu = sum(proj[k] * CAL_MEAN[k] for k in keys)
    if mu <= 0:
        return None
    var = sum(CAL_SPREAD[k] ** 2 * proj[k] * CAL_MEAN[k] for k in keys) * (1.3 if len(keys) > 1 else 1)
    c = math.sqrt(var / mu)
    lop = 1 - count_cdf(math.floor(line), mu, c)
    bell = 1 - 0.5 * (1 + math.erf((line - mu) / (c * math.sqrt(mu)) / math.sqrt(2)))
    return LOPSIDED * lop + (1 - LOPSIDED) * bell


def nick(t):
    return t.split()[-1].lower()


def load(odds_dir, params=None):
    games = M.load_games()
    rows, _ = M.walk(games, M.PARAMS if params is None else {**M.PARAMS, **params}, start_eval="20261101")
    proj = defaultdict(dict)                      # (date, name) -> {stat: projection}
    for date, name, stat, pr, actual, *_ in rows:
        proj[(date, M.norm(name))][stat] = pr
    box = {}                                      # (date, away nick, home nick) -> {name: player row}
    for g in games:
        box[(g["date"], nick(g["away"]), nick(g["home"]))] = {M.norm(p["name"]): p for p in g["players"] if not p["dnp"]}
    lines = []
    for f in sorted(glob.glob(f"{odds_dir}/*.json")):
        if f.endswith("index.json"):
            continue
        ev = json.load(open(f))
        start = dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        date = start.astimezone(EASTERN).strftime("%Y%m%d")
        played = box.get((date, nick(ev["away_team"]), nick(ev["home_team"])))
        if not played:
            continue
        by = defaultdict(dict)
        for bk in ev.get("bookmakers", []):
            for m in bk.get("markets", []):
                if m["key"] not in STAT:
                    continue
                for o in m.get("outcomes", []):
                    if o.get("point") is None or not o.get("description") or o["name"] not in ("Over", "Under"):
                        continue
                    by[(m["key"], o["description"], o["point"])].setdefault(bk["key"], {})[o["name"]] = o["price"]
        for (mk, player, point), books in by.items():
            full = {b: v for b, v in books.items() if "Over" in v and "Under" in v}
            if len(full) < 3:
                continue
            nm = M.norm(player)
            p = played.get(nm)
            pr = proj.get((date, nm))
            if not p or not pr or any(k not in pr for k in STAT[mk]):
                continue                          # player sat (bet void) or no projection
            actual = sum(p[k] for k in STAT[mk])
            if actual == point:
                continue                          # push
            fair = [(1 / dec(v["Over"])) / (1 / dec(v["Over"]) + 1 / dec(v["Under"])) for v in full.values()]
            lines.append({"game": f"{date} {ev['away_team']} at {ev['home_team']}", "date": date, "mk": mk, "player": player,
                          "point": point, "books": books, "p_mkt": sum(fair) / len(fair),
                          "p_mod": p_over(point, pr, STAT[mk]), "over": actual > point, "actual": actual})
    return lines


def miss(ls, key):
    return sum((l[key] - l["over"]) ** 2 for l in ls) / len(ls)


def picks(lines, my_books, min_edge, k=1.0, stats=None):
    """Model picks as on the board: chance = market + k * (model - market); one pick per player per game."""
    best = {}
    for l in lines:
        if stats and l["mk"] not in stats:
            continue
        for side in ("Over", "Under"):
            pm = l["p_mkt"] if side == "Over" else 1 - l["p_mkt"]
            pd = l["p_mod"] if side == "Over" else 1 - l["p_mod"]
            p = pm + k * (pd - pm)
            for b in my_books:
                price = l["books"].get(b, {}).get(side)
                if price is None:
                    continue
                edge = p * dec(price) - 1
                key = (l["game"], l["player"])
                if edge >= min_edge and (key not in best or edge > best[key][0]):
                    win = l["over"] if side == "Over" else not l["over"]
                    best[key] = (edge, price, win, l["date"])
    return list(best.values())


def money(ps):
    risked = 25 * len(ps)
    pl = sum(25 * (dec(price) - 1) if win else -25 for _, price, win, _ in ps)
    return pl, risked


def report(odds_dir="data/history", my_books=("fanduel", "draftkings", "williamhill_us")):
    lines = load(odds_dir)
    games = len({l["game"] for l in lines})
    print(f"{games} games, {len(lines)} prop lines with 3+ books, a projection and a result\n")
    print("WHO WAS CLOSER (average miss, lower is better)")
    for name, sel in [("all props", lines)] + [(mk.replace("player_", ""), [l for l in lines if l["mk"] == mk]) for mk in STAT]:
        if sel:
            print(f"  {name:28} {len(sel):6} lines   market {miss(sel, 'p_mkt'):.4f}   model {miss(sel, 'p_mod'):.4f}")
    print("\nWHEN THEY DISAGREE")
    for gap in (0.05, 0.10, 0.15, 0.20):
        big = [l for l in lines if abs(l["p_mod"] - l["p_mkt"]) >= gap]
        if not big:
            continue
        hit = sum((l["over"] if l["p_mod"] > l["p_mkt"] else not l["over"]) for l in big)
        e_mkt = sum((l["p_mkt"] if l["p_mod"] > l["p_mkt"] else 1 - l["p_mkt"]) for l in big)
        e_mod = sum((l["p_mod"] if l["p_mod"] > l["p_mkt"] else 1 - l["p_mod"]) for l in big)
        sd = math.sqrt(sum(p * (1 - p) for p in [(l["p_mkt"] if l["p_mod"] > l["p_mkt"] else 1 - l["p_mkt"]) for l in big]))
        print(f"  gap {gap:.0%}+: {len(big):5} lines, model's side hit {hit} ({hit/len(big):.1%}); market expected {e_mkt:.0f}, "
              f"model expected {e_mod:.0f}; {((hit - e_mkt) / sd):+.1f} sd from market")
    # how much of the model's disagreement is real: fit k in market + k*(model - market)
    best_k = min((sum(((l["p_mkt"] + k * (l["p_mod"] - l["p_mkt"])) - l["over"]) ** 2 for l in lines), k)
                 for k in [i / 20 for i in range(0, 21)])[1]
    print(f"\nBest mix: market + {best_k:.2f} x (model - market)   (1.00 = trust the model fully, 0 = ignore it)")
    print(f"\nMODEL PICKS at {', '.join(my_books)}, $25 each, one per player per game")
    for k in sorted({1.0, best_k}):
        for me in (0.02, 0.04, 0.06, 0.10):
            ps = picks(lines, my_books, me, k)
            if ps:
                pl, risked = money(ps)
                print(f"  mix {k:.2f}, min edge {me:.0%}: {len(ps):5} picks, {sum(p[2] for p in ps)}-{sum(not p[2] for p in ps)}, "
                      f"{'+' if pl >= 0 else ''}${pl:,.0f} on ${risked:,.0f} ({pl/risked:+.1%})")
    return lines


if __name__ == "__main__":
    report(sys.argv[1] if len(sys.argv) > 1 else "data/history",
           tuple(sys.argv[2].split(",")) if len(sys.argv) > 2 else ("fanduel", "draftkings", "williamhill_us"))
