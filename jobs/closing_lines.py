"""Save each book's prices for games about to start, so the board can compare logged bets with the close.

Runs on a schedule in GitHub Actions. Every run looks for games starting within the next WINDOW_MIN minutes
and saves their prices to data/closing/<event id>.json, overwriting any earlier save, so the last save
before tip-off is the one that stays.
"""
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.the-odds-api.com/v4"
BOOKS = "fanduel,draftkings,williamhill_us,betmgm,fanatics,espnbet,betrivers,hardrockbet"
# Each market costs 1 credit per game per save. Kept short while on the free plan (500 credits a month).
# After upgrading, add "player_threes" and "player_points_rebounds_assists" back here.
SPORTS = {
    "basketball_nba": ["h2h", "player_points", "player_rebounds", "player_assists"],
}
WINDOW_MIN = int(os.environ.get("WINDOW_MIN", "25"))
OUT = pathlib.Path(os.environ.get("DATA_DIR", "data/closing"))


def get(path, **params):
    params["apiKey"] = os.environ["ODDS_API_KEY"]
    url = API + path + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as res:
            left = res.headers.get("x-requests-remaining")
            return json.load(res), left
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        print(f"Odds service error {e.code} on {path}: {body}", file=sys.stderr)
        if e.code == 401:
            sys.exit("The ODDS_API_KEY secret was rejected. Check the key, or whether this month's credits are used up.")
        return None, None


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def already_closing(path, commence):
    """True when a save exists that was taken within 30 minutes of tip-off."""
    try:
        snap = json.loads(path.read_text())
        start = dt.datetime.fromisoformat(commence.replace("Z", "+00:00"))
        taken = dt.datetime.fromisoformat(snap["captured"].replace("Z", "+00:00"))
        return start - taken <= dt.timedelta(minutes=30)
    except (OSError, ValueError, KeyError):
        return False


def compact(ev):
    """Flatten the odds response to rows of [market, player, point, book, over, under]."""
    lines = {}
    for bk in ev.get("bookmakers", []):
        for m in bk.get("markets", []):
            for o in m.get("outcomes", []):
                if m["key"] == "h2h":
                    player, point = "Moneyline", 0
                    side = "o" if o["name"] == ev["away_team"] else "u" if o["name"] == ev["home_team"] else None
                else:
                    player, point = o.get("description"), o.get("point")
                    side = {"Over": "o", "Under": "u"}.get(o["name"])
                if side is None or player is None or point is None:
                    continue
                row = lines.setdefault((m["key"], player, point, bk["key"]), [m["key"], player, point, bk["key"], None, None])
                row[4 if side == "o" else 5] = o["price"]
    return sorted(lines.values(), key=lambda r: (r[0], r[1], r[2], r[3]))


def main():
    if not os.environ.get("ODDS_API_KEY"):
        sys.exit("The ODDS_API_KEY secret is missing. Add it under Settings > Secrets and variables > Actions.")
    now = dt.datetime.now(dt.timezone.utc)
    soon = now + dt.timedelta(minutes=WINDOW_MIN)
    saved = 0
    for sport, markets in SPORTS.items():
        events, _ = get(f"/sports/{sport}/events", commenceTimeFrom=iso(now), commenceTimeTo=iso(soon))
        for ev in events or []:
            path = OUT / f"{ev['id']}.json"
            if already_closing(path, ev["commence_time"]):
                continue  # saved once already in the last half hour before tip-off; save credits
            odds, left = get(f"/sports/{sport}/events/{ev['id']}/odds", bookmakers=BOOKS,
                             markets=",".join(markets), oddsFormat="american")
            if not odds:
                continue
            snap = {"id": ev["id"], "sport": sport, "away": ev["away_team"], "home": ev["home_team"],
                    "commence": ev["commence_time"], "captured": iso(now), "lines": compact(odds)}
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(snap, separators=(",", ":")))
            saved += 1
            print(f"Saved {ev['away_team']} at {ev['home_team']}: {len(snap['lines'])} lines. Credits left: {left}")
    if not saved:
        print(f"No games starting in the next {WINDOW_MIN} minutes.")


if __name__ == "__main__":
    main()
