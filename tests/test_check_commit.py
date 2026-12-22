"""Run from the repository root: python -m unittest discover tests"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_commit  # noqa: E402
import make_workflow  # noqa: E402

NOW = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
WORKFLOW = (ROOT / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")


def run(run_id, sha, status="completed", minutes_ago=330):
    created = (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": run_id, "head_sha": sha, "status": status, "created_at": created}


def decide(runs, run_id, sha, attempt=1):
    return check_commit.decide(runs, run_id, attempt, sha, NOW)[0]


class Decide(unittest.TestCase):
    def test_timer_run_that_waited_behind_a_run_on_the_same_commit_hands_over(self):
        runs = [run(3, "new", "pending", 0), run(2, "old", "in_progress", 140), run(1, "old")]
        self.assertTrue(decide(runs, 2, "old"))

    def test_run_on_its_own_commit_collects(self):
        runs = [run(3, "new", "in_progress", 0), run(2, "old", "completed", 1), run(1, "old")]
        self.assertFalse(decide(runs, 3, "new"))

    def test_nothing_running_and_the_newest_commit_is_used_up(self):
        first = [run(2, "old", "in_progress", 0), run(1, "old", minutes_ago=2000)]
        self.assertTrue(decide(first, 2, "old"))
        self.assertFalse(decide([run(3, "new", "in_progress", 0), *first], 3, "new"))

    def test_first_run_ever_collects(self):
        self.assertFalse(decide([run(1, "a", "in_progress", 0)], 1, "a"))

    def test_a_run_still_waiting_has_not_used_the_commit(self):
        for status in check_commit.WAITING:
            self.assertFalse(decide([run(2, "a", status, 0), run(1, "a", "in_progress", 5)], 1, "a"))

    def test_rerun_hands_over(self):
        self.assertTrue(decide([run(1, "a", "in_progress")], 1, "a", attempt=2))

    def test_repeated_handovers_stop(self):
        runs, started = [run(0, "stuck")], 0
        while started < 50:
            started += 1
            runs.insert(0, run(started, "stuck", "in_progress", 0))
            if not decide(runs, started, "stuck"):
                break
            runs[0]["status"] = "completed"
        self.assertEqual(started, check_commit.MAX_RECENT_RUNS + 1)

    def test_no_answer_from_github_collects(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a", "GITHUB_OUTPUT": str(out)}
            failed = subprocess.CompletedProcess([], 1, "", "HTTP 502")
            with mock.patch.dict(os.environ, env), mock.patch.object(check_commit.time, "sleep"):
                with mock.patch.object(check_commit.subprocess, "run", return_value=failed):
                    self.assertEqual(check_commit.main(), 0)
            self.assertEqual(out.read_text(), "handover=false\n")


class Workflow(unittest.TestCase):
    def job(self, name):
        return re.search(rf"^  {name}:\n(?:    .*\n|\n)+", WORKFLOW, re.M).group(0)

    def test_generated_file_is_current(self):
        self.assertEqual(make_workflow.render(), WORKFLOW)

    def test_only_the_next_job_can_write_to_the_repository(self):
        self.assertNotIn("contents: write", self.job("check"))
        self.assertNotIn("contents: write", self.job("collect"))
        self.assertIn("contents: write", self.job("next"))

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_next_job_script(self):
        script = self.job("next").split("run: |\n")[1].replace("\n          ", "\n").strip()
        fake = """
gh() {
  case "$*" in
    *"-X PUT"*) echo "commit" >> calls; return "$PUT_RESULT" ;;
    "workflow run"*) echo "start" >> calls ;;
    *) echo "abc" ;;
  esac
}
"""
        for handover, put_result, code, calls in [
            ("true", "0", 0, ["commit", "start"]),
            ("false", "0", 0, ["commit", "start"]),
            ("false", "1", 0, ["commit", "start"]),  # as before: a repeated commit beats no collector
            ("true", "1", 1, ["commit"]),  # no new commit, so no restart in a circle
        ]:
            with self.subTest(handover=handover, put_result=put_result), tempfile.TemporaryDirectory() as folder:
                env = {**os.environ, "HANDOVER": handover, "PUT_RESULT": put_result, "MARKER": "restart-marker.txt",
                       "GITHUB_REPOSITORY": "a/b", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": "1"}
                (Path(folder) / "script.sh").write_text(fake + script + "\n", encoding="utf-8", newline="\n")
                done = subprocess.run([shutil.which("bash"), "-e", "script.sh"], cwd=folder, env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertEqual((Path(folder) / "calls").read_text().split(), calls)


if __name__ == "__main__":
    unittest.main()
