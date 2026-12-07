"""Game-day runner: stays awake through the evening and does each game's work on time.

GitHub's scheduled timer can skip or delay runs by hours, so instead of many short scheduled runs,
one run stays up and checks the schedule every few minutes:
  - about an hour before tip-off (70 to 2 minutes before): scan the game once for the board
  - in the last 12 minutes before tip-off: save the closing prices once
It saves results for finished games when it starts. Between games it waits (checking less often),
and before GitHub's 6-hour limit it starts a fresh copy of itself, so it keeps going from one game
day to the next without relying on GitHub's timer. It stops only when no game is within 30 hours.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import boxscores  # noqa: E402
import closing_lines as cl  # noqa: E402
import project  # noqa: E402
import results  # noqa: E402

SCANS = pathlib.Path("data/scans")
CLOSING = pathlib.Path("data/closing")
SCAN_FROM_MIN, SCAN_TO_MIN = 2, 70
CLOSE_WITHIN_MIN = 12
LOOKAHEAD_HOURS = 30  # bridge the gap from the last game of one night to the next evening
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "240"))
RUN_LIMIT = dt.timedelta(minutes=int(os.environ.get("RUN_MINUTES") or 340))


def now():
    return dt.datetime.now(dt.timezone.utc)


def parse(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00"))


def git_save(message):
    def run(*args):
        try:
            r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            print(f"git {args[0]} took too long", flush=True)
            return subprocess.CompletedProcess(args, 1, "", "timeout")
        if r.returncode not in (0, 1) or (r.returncode == 1 and args[0] != "diff"):
            print(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[:300]}", flush=True)
        return r
    for d in ("rebase-merge", "rebase-apply"):  # never leave a half-finished merge behind
        if pathlib.Path(".git", d).exists():
            run("rebase", "--abort")
    run("add", "data")
    if run("diff", "--cached", "--quiet").returncode != 0:
        run("commit", "-q", "-m", f"{message} {now().strftime('%Y-%m-%dT%H:%MZ')}")
    for _ in range(4):
        r = run("pull", "-q", "--rebase", "origin", "main")
        if r.returncode != 0:
            run("rebase", "--abort")
        if run("push", "-q", "origin", "HEAD:main").returncode == 0:
            print(f"Saved to GitHub: {message}")
            return
        time.sleep(10)
    print("Could not push this save; it will go up with the next one.")


def load_index():
    try:
        return json.loads((SCANS / "index.json").read_text())
    except (OSError, ValueError):
        return []


def scan(ev, sport, markets, index):
    odds, left = cl.get(f"/sports/{sport}/events/{ev['id']}/odds", bookmakers=cl.BOOKS,
                        markets=",".join(markets), oddsFormat="american")
    if not odds:
        return False
    SCANS.mkdir(parents=True, exist_ok=True)
    (SCANS / f"{ev['id']}.json").write_text(json.dumps(odds, separators=(",", ":")))
    index.append({"id": ev["id"], "sport": sport, "away": ev["away_team"], "home": ev["home_team"],
                  "commence": ev["commence_time"], "captured": cl.iso(now())})
    index.sort(key=lambda e: e["commence"])
    (SCANS / "index.json").write_text(json.dumps(index, indent=1))
    print(f"Scanned {ev['away_team']} at {ev['home_team']}: {len(odds.get('bookmakers', []))} books. Credits left: {left}")
    try:  # the model's projections for the same game, with the injury report as of now
        proj = project.save(ev["id"], ev["away_team"], ev["home_team"])
        print(f"  Projected {len(proj['players'])} players; listed out: {', '.join(o['name'] for o in proj['out']) or 'none'}")
    except Exception as e:
        print(f"  Projections skipped: {e}")
    return True


def close(ev, sport, markets):
    odds, left = cl.get(f"/sports/{sport}/events/{ev['id']}/odds", bookmakers=cl.BOOKS,
                        markets=",".join(markets), oddsFormat="american")
    if not odds:
        return False
    snap = {"id": ev["id"], "sport": sport, "away": ev["away_team"], "home": ev["home_team"],
            "commence": ev["commence_time"], "captured": cl.iso(now()), "lines": cl.compact(odds)}
    CLOSING.mkdir(parents=True, exist_ok=True)
    (CLOSING / f"{ev['id']}.json").write_text(json.dumps(snap, separators=(",", ":")))
    print(f"Closing prices for {ev['away_team']} at {ev['home_team']}: {len(snap['lines'])} lines. Credits left: {left}")
    return True


def start_next_run():
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        return
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/runner.yml/dispatches",
                                 data=json.dumps({"ref": "main"}).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(req, timeout=30)
    print("Started a fresh run for the rest of tonight's games.")


def main():
    if not os.environ.get("ODDS_API_KEY"):
        sys.exit("The ODDS_API_KEY secret is missing. Add it under Settings > Secrets and variables > Actions.")
    began = now()
    # the merge step before each save rewrites commits, so git needs a name to sign them with
    for k, v in (("user.name", "prop-board-bot"), ("user.email", "41898282+github-actions[bot]@users.noreply.github.com")):
        subprocess.run(["git", "config", k, v])
    for step, name in ((results.main, "Results"), (boxscores.main, "Box scores")):
        try:  # bonus steps; their own daily jobs retry
            step()
            git_save(name)
        except Exception as e:
            print(f"{name} step skipped: {e}")
    while True:
        t = now()
        index = load_index()
        scanned = {e["id"] for e in index}
        upcoming = []
        changed = False
        for sport, markets in cl.SPORTS.items():
            events, _ = cl.get(f"/sports/{sport}/events", commenceTimeFrom=cl.iso(t),
                               commenceTimeTo=cl.iso(t + dt.timedelta(hours=LOOKAHEAD_HOURS)))  # free call
            for ev in events or []:
                mins = (parse(ev["commence_time"]) - t).total_seconds() / 60
                upcoming.append(mins)
                if SCAN_FROM_MIN < mins <= SCAN_TO_MIN and ev["id"] not in scanned:
                    changed |= scan(ev, sport, markets, index)
                elif ev["id"] in scanned and mins > 0 and not (project.OUT / f"{ev['id']}.json").exists():
                    try:  # scanned before projections existed: add them now (no credits used)
                        project.save(ev["id"], ev["away_team"], ev["home_team"])
                        print(f"Added projections for {ev['away_team']} at {ev['home_team']}")
                        changed = True
                    except Exception as e:
                        print(f"Projections skipped: {e}")
                if 0 < mins <= CLOSE_WITHIN_MIN and not cl.already_closing(CLOSING / f"{ev['id']}.json", ev["commence_time"]):
                    changed |= close(ev, sport, markets)
        # grade games that should be over (about 2.5 hours after tip-off) and have no result yet
        due = [e for e in index if (t - parse(e["commence"])) > dt.timedelta(hours=2, minutes=30)
               and not (results.OUT / f"{e['id']}.json").exists()
               and (t - parse(e["commence"])) < dt.timedelta(days=2)]
        if due:
            try:
                results.main()
                changed = True
            except Exception as e:
                print(f"Results step skipped: {e}")
        if changed:
            git_save("Game-day saves")
        if not upcoming:
            print(f"No games in the next {LOOKAHEAD_HOURS} hours. Stopping until the timer starts a new run.")
            return
        nearest = min(upcoming)
        wait = POLL_SECONDS if nearest <= SCAN_TO_MIN + 20 else min(1200, (nearest - SCAN_TO_MIN - 10) * 60)
        wait = max(POLL_SECONDS, int(wait))
        if now() - began + dt.timedelta(seconds=wait) > RUN_LIMIT:
            if not os.environ.get("RUN_MINUTES"):
                start_next_run()  # hand over before GitHub's time limit stops this run
            return
        print(f"{cl.iso(t)}: next tip-off in {nearest:.0f} min. Checking again in {wait // 60} min.")
        time.sleep(wait)


if __name__ == "__main__":
    main()
