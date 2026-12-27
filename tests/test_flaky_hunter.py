import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from flaky_hunter.cli import main
from flaky_hunter.core import analyze, detect_changepoint, scrub
from flaky_hunter.render import render_html, render_markdown, render_table

BASE = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def make_history(specs):
    """specs: list of (sha, {job: (conclusion, seconds)}, day, hour)"""
    runs, jobs = [], {}
    for i, (sha, job_map, day, hour) in enumerate(specs, 1):
        created = BASE + timedelta(days=day, hours=hour - 9)
        started = created + timedelta(seconds=30)
        longest = max(s for _, s in job_map.values())
        runs.append({
            "id": i, "name": "CI", "status": "completed",
            "conclusion": "failure" if any(c == "failure" for c, _ in job_map.values())
                          else "success",
            "head_sha": sha, "head_branch": "main", "run_attempt": 1,
            "created_at": created.isoformat().replace("+00:00", "Z"),
            "run_started_at": started.isoformat().replace("+00:00", "Z"),
            "updated_at": (started + timedelta(seconds=longest)).isoformat().replace("+00:00", "Z"),
            "html_url": f"https://example.test/runs/{i}",
        })
        jobs[str(i)] = [{
            "name": name, "status": "completed", "conclusion": conclusion,
            "started_at": started.isoformat().replace("+00:00", "Z"),
            "completed_at": (started + timedelta(seconds=secs)).isoformat().replace("+00:00", "Z"),
            "steps": [{"name": "Run tests", "conclusion": conclusion}],
        } for name, (conclusion, secs) in job_map.items()]
    return runs, jobs


def flaky_history():
    specs = []
    for day in range(12):
        sha = f"{day:040d}"
        outcome = "failure" if day % 2 == 0 else "success"
        specs.append((sha, {"e2e": (outcome, 300), "unit": ("success", 60)}, day, 9))
        if outcome == "failure":  # same commit re-run passes
            specs.append((sha, {"e2e": ("success", 290), "unit": ("success", 58)}, day, 10))
    return make_history(specs)


class AnalysisTests(unittest.TestCase):
    def test_same_sha_proves_flaky(self):
        runs, jobs = flaky_history()
        report = analyze(runs, jobs, repo="example/demo")
        e2e = next(s for s in report["series"] if s["job"] == "e2e")
        self.assertEqual(e2e["verdict"], "proven flaky")
        self.assertEqual(e2e["same_sha_flaky"], 6)
        self.assertGreaterEqual(e2e["flaky_score"], 60)
        self.assertIn("CI / e2e", report["proven_flaky"])
        self.assertTrue(report["quarantine_candidates"])
        self.assertGreater(report["total_wasted_minutes"], 0)
        unit = next(s for s in report["series"] if s["job"] == "unit")
        self.assertEqual(unit["verdict"], "stable")
        self.assertEqual(unit["flaky_score"], 0)

    def test_always_failing_is_not_flaky(self):
        specs = [(f"{d:040d}", {"build": ("failure", 100)}, d, 9) for d in range(6)]
        runs, jobs = make_history(specs)
        report = analyze(runs, jobs)
        build = report["series"][0]
        self.assertEqual(build["verdict"], "always failing")
        self.assertEqual(build["flaky_score"], 0)

    def test_duration_regression_and_changepoint(self):
        specs = []
        for day in range(24):
            secs = 300 if day < 16 else 620
            specs.append((f"{day:07d}" + "a" * 33, {"build": ("success", secs)}, day, 9))
        runs, jobs = make_history(specs)
        report = analyze(runs, jobs)
        self.assertEqual(len(report["regressions"]), 1)
        reg = report["regressions"][0]
        self.assertGreater(reg["regression_pct"], 50)
        cp = reg["changepoint"]
        self.assertTrue(cp)
        self.assertEqual(cp["suspect_sha"], f"{16:07d}")
        self.assertGreater(cp["shift_pct"], 50)

    def test_no_changepoint_on_flat_durations(self):
        points = [({"run_id": i, "sha": "a" * 40, "date": "2026-12-01"}, 300.0)
                  for i in range(20)]
        self.assertEqual(detect_changepoint(points), {})

    def test_failure_clusters_and_burst(self):
        specs = [("a" * 40, {"a": ("failure", 10), "b": ("failure", 10),
                                "c": ("failure", 10)}, 0, 3)]
        runs, jobs = make_history(specs)
        report = analyze(runs, jobs)
        self.assertEqual(len(report["failure_clusters"]), 3)
        self.assertEqual(report["failure_bursts"][0]["jobs_affected"], 3)

    def test_run_level_fallback_without_jobs(self):
        runs, _ = flaky_history()
        report = analyze(runs, {}, repo="example/demo")
        self.assertEqual(report["series"][0]["job"], "(workflow)")
        self.assertGreater(report["runs_analyzed"], 0)

    def test_health_score_bounds(self):
        runs, jobs = flaky_history()
        report = analyze(runs, jobs)
        self.assertTrue(0 <= report["health_score"] <= 100)
        self.assertIn(report["health_grade"], "ABCDF")


class RenderAndCliTests(unittest.TestCase):
    def setUp(self):
        runs, jobs = flaky_history()
        self.report = analyze(runs, jobs, repo="example/<script>demo")

    def test_html_escapes_and_is_self_contained(self):
        page = render_html(self.report)
        self.assertNotIn("<script>demo", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("http://", page.replace("https://example.test", ""))
        self.assertIn("<svg", page)

    def test_table_and_markdown(self):
        self.assertIn("proven flaky", render_table(self.report))
        self.assertIn("Quarantine candidates", render_markdown(self.report))

    def test_scrub_removes_tokens(self):
        fake = "ghp_" + "A" * 20
        self.assertNotIn(fake, scrub(f"failed with {fake}", fake))
        self.assertNotIn("s3cr3t-value", scrub("x s3cr3t-value y", "s3cr3t-value"))

    def _snapshot_file(self):
        runs, jobs = flaky_history()
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump({"repo": "example/demo", "runs": runs, "jobs": jobs}, fh)
        self.addCleanup(os.unlink, path)
        return path

    def test_cli_from_json_and_gates(self):
        path = self._snapshot_file()
        out, err = io.StringIO(), io.StringIO()
        code = main(["--from-json", path, "--format", "json"],
                    environ={}, out=out, err=err)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["repo"], "example/demo")
        code = main(["--from-json", path, "--fail-on-flaky"],
                    environ={}, out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, 1)

    def test_cli_token_never_printed(self):
        path = self._snapshot_file()
        out, err = io.StringIO(), io.StringIO()
        main(["--from-json", path], environ={"GITHUB_TOKEN": "ghp_" + "B" * 20},
             out=out, err=err)
        self.assertNotIn("ghp_", out.getvalue() + err.getvalue())

    def test_cli_bad_repo_is_usage_error(self):
        code = main(["not-a-repo"], environ={}, out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
