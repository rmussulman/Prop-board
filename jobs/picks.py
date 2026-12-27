"""Likely props at playable prices, from data/live/latest.json. Writes data/live/picks.json.

Keeps props your books price between PRICE_CAP and PRICE_TOP, then ranks them by how likely all the books
together say they are. Last-20 record, projection and injury status are context, not part of the ranking:
in the December 2026 test, ranking by history did worse than ranking by the books.
"""
import datetime as dt
import json
import os
import pathlib
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(__file__))
import model as M  # noqa: E402
from backtest import STAT, dec, nick  # noqa: E402

PRICE_CAP = -250                           # nothing more expensive than this
PRICE_TOP = -110
MY_BOOKS = ("fanduel", "draftkings", "williamhill_us")
MIN_BOOKS = 3
ONE_SIDED = 0.94                           # rough allowance for the books' cut when only the over is offered
OUT = pathlib.Path("data/live")


def table(ev):
    by = defaultdict(dict)
    for bk in ev.get("bookmakers", []):
        for m in bk.get("markets", []):
            key = m["key"].replace("_alternate", "")
            if key not in STAT:
                continue
            for o in m.get("outcomes", []):
                if o.get("point") is None or not o.get("description") or o["name"] not in ("Over", "Under"):
                    continue
                by[(key, o["description"], o["point"])].setdefault(bk["key"], {}).setdefault(o["name"], o["price"])
    return by


def chance(books, side):
    """(chance, how many books, True if both sides were priced)."""
    full = [v for v in books.values() if len(v) == 2]
    if len(full) >= MIN_BOOKS:
        p = sum((1 / dec(v[side])) / (1 / dec(v["Over"]) + 1 / dec(v["Under"])) for v in full) / len(full)
        return p, len(full), True
    one = [1 / dec(v[side]) for v in books.values() if side in v]
    if len(one) >= MIN_BOOKS:
        return ONE_SIDED * sum(one) / len(one), len(one), False
    return None


def rank(ev, cap=PRICE_CAP, top=PRICE_TOP):
    """Every playable prop in a game, most likely first, one per player."""
    rows = []
    for (mk, player, point), books in table(ev).items():
        for side in ("Over", "Under"):
            c = chance(books, side)
            mine = [(books[b][side], b) for b in MY_BOOKS if side in books.get(b, {})]
            if not c or not mine:
                continue
            price, book = max(mine, key=lambda x: dec(x[0]))
            if not dec(cap) <= dec(price) <= dec(top):
                continue
            rows.append({"player": player, "market": mk, "side": side, "line": point, "price": price, "book": book,
                         "chance": round(c[0], 4), "books": c[1], "two_sided": c[2], "return": round(c[0] * dec(price) - 1, 4),
                         "all": {b: v.get(side) for b, v in books.items() if side in v}})
    rows.sort(key=lambda r: (-r["chance"], -r["return"]))
    seen, out = set(), []
    for r in rows:
        if r["player"] not in seen:
            seen.add(r["player"])
            out.append(r)
    return out


def main():
    import project
    live = json.loads((OUT / "latest.json").read_text())
    now = dt.datetime.now(dt.timezone.utc)
    logs = defaultdict(list)
    for g in M.load_games():
        for p in g["players"]:
            if not p["dnp"] and p["min"] > 0:
                logs[M.norm(p["name"])].append({**p, "date": g["date"]})
    inj = project.injuries()
    rows = []
    for ev in live["games"]:
        if dt.datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")) <= now:
            continue
        try:
            proj = project.project_game(ev["away_team"], ev["home_team"], inj=inj)["players"]
        except Exception as e:
            print(f"No projections: {e}")
            proj = {}
        for r in rank(ev):
            nm = M.norm(r["player"])
            h, ks = logs[nm][-20:], STAT[r["market"]]
            vals = [sum(x[k] for k in ks) for x in h]
            hit = [v > r["line"] if r["side"] == "Over" else v < r["line"] for v in vals]
            status = inj.get(nick(h[-1]["team"]), {}).get(nm, "") if h else ""
            if status in ("Out", "Doubtful"):
                continue
            r.update(game=f"{ev['away_team']} at {ev['home_team']}", start=ev["commence_time"], captured=ev["captured"],
                     last20=f"{sum(hit)}/{len(hit)}", last10=f"{sum(hit[-10:])}/{len(hit[-10:])}", recent=vals[-5:],
                     projection=round(sum(proj[nm][k] for k in ks), 1) if nm in proj else None, injury=status)
            rows.append(r)
    rows.sort(key=lambda r: (-r["chance"], -r["return"]))
    (OUT / "picks.json").write_text(json.dumps({"captured": live["captured"], "price_cap": PRICE_CAP,
                                                "injury_report": bool(inj), "picks": rows[:40]}, indent=1))
    for r in rows[:15]:
        print(f"{r['chance']:.0%} {r['player']} {r['side']} {r['line']} {r['market']} {r['price']} {r['book']} last20 {r['last20']} {r['injury']}")


if __name__ == "__main__":
    main()
