#!/usr/bin/env python3
"""Decide whether this run can collect, or must hand over to a run on a new commit.

GitHub Pages stops serving new files after about 190 deploys of the same commit,
while every deploy still reports success. One run uses most of that, so a commit
is good for one run. The run that the `next` job starts has a commit of its own,
but a run from the timer, or one started by hand, keeps the commit that was
current when it was queued. By the time it starts, that commit may be used up.

Writes handover=true or handover=false to $GITHUB_OUTPUT. If GitHub does not
answer, the run collects as usual, so a fault here cannot stop the collector.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

# A run in one of these states has not deployed anything yet.
WAITING = {"queued", "pending", "waiting", "requested"}
# More runs than this in half an hour means handing over is not helping.
RECENT = timedelta(minutes=30)
MAX_RECENT_RUNS = 4


def decide(runs: list[dict], run_id: int, attempt: int, sha: str, now: datetime) -> tuple[bool, str]:
    recent = [r for r in runs if now - datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) < RECENT]
    if len(recent) > MAX_RECENT_RUNS:
        return False, f"{len(recent)} runs in the last half hour, so not handing over again"
    if attempt > 1:
        return True, "this run was started before, on the same commit"
    for run in runs:
        if run["id"] != run_id and run["head_sha"] == sha and run["status"] not in WAITING:
            return True, f"run {run['id']} already used this commit"
    return False, "no earlier run used this commit"


def fetch_runs(repo: str) -> list[dict]:
    # The newest 100 runs go back more than a week.
    command = ["gh", "api", f"repos/{repo}/actions/workflows/collect.yml/runs?per_page=100"]
    for wait in (5, 15, 0):
        done = subprocess.run(command, capture_output=True, text=True, timeout=60)
        if done.returncode == 0:
            return json.loads(done.stdout)["workflow_runs"]
        time.sleep(wait)
    raise RuntimeError(done.stderr.strip() or "no answer")


def main() -> int:
    env = os.environ
    try:
        runs = fetch_runs(env["GITHUB_REPOSITORY"])
        now = datetime.now(timezone.utc)
        handover, why = decide(runs, int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"]), env["GITHUB_SHA"], now)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        handover, why = False, f"could not read the list of runs ({error})"
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"handover={'true' if handover else 'false'}\n")
    print(f"{'Handing over to a new commit' if handover else 'Collecting'}: {why}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
