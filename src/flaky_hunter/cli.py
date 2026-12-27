"""Flaky Hunter CLI.

Exit codes: 0 = healthy / below thresholds, 1 = flaky or regression
threshold breached (CI gate), 2 = usage or API error.
The GitHub token comes from GITHUB_TOKEN / GH_TOKEN and is never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

from . import __version__
from .core import analyze, scrub
from .github import GitHubClient, GitHubError
from .render import render_html, render_markdown, render_table

REPO_RE = re.compile(r"^([\w.-]+)/([\w.-]+)$")


def build_parser():
    p = argparse.ArgumentParser(
        prog="flaky-hunter",
        description="CI Time Machine: replay GitHub Actions history to prove "
                    "which jobs are flaky, find duration regressions and the "
                    "commit where they started, and cluster failures.")
    p.add_argument("repo", nargs="?", help="owner/repo (omit with --from-json)")
    p.add_argument("--last", type=int, default=100,
                   help="workflow runs to analyze (default 100, max useful ~1000)")
    p.add_argument("--branch", default="", help="only runs on this branch")
    p.add_argument("--workflow", default="",
                   help="workflow file name or id, e.g. ci.yml")
    p.add_argument("--no-jobs", action="store_true",
                   help="run-level only (1 API call per page, less detail)")
    p.add_argument("--from-json", metavar="FILE",
                   help="replay an exported snapshot instead of calling the API")
    p.add_argument("--export-json", metavar="FILE",
                   help="save the raw history snapshot for later replay")
    p.add_argument("--format", choices=["table", "json", "markdown", "html"],
                   default="table")
    p.add_argument("--output", metavar="FILE", help="write report to FILE")
    p.add_argument("--top", type=int, default=20, help="jobs to show (default 20)")
    p.add_argument("--fail-on-flaky", action="store_true",
                   help="exit 1 if any job is proven/likely flaky")
    p.add_argument("--max-flaky-score", type=float, default=None,
                   help="exit 1 if any job's flaky score reaches this")
    p.add_argument("--fail-on-regression-pct", type=float, default=None,
                   help="exit 1 if any job regressed by at least this %%")
    p.add_argument("--min-health", type=float, default=None,
                   help="exit 1 if health score drops below this")
    p.add_argument("--version", action="version", version=f"flaky-hunter {__version__}")
    return p


def load_snapshot(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and "runs" in data:
        return data.get("repo", ""), data["runs"], data.get("jobs", {})
    if isinstance(data, list):  # bare runs list
        return "", data, {}
    raise ValueError("snapshot must be {repo, runs, jobs} or a runs list")


def main(argv=None, client=None, environ=None, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(argv)
    token = environ.get("GITHUB_TOKEN") or environ.get("GH_TOKEN") or ""

    try:
        if args.from_json:
            repo, runs, jobs = load_snapshot(args.from_json)
            repo = args.repo or repo
        else:
            if not args.repo or not REPO_RE.match(args.repo):
                err.write("error: give owner/repo, or --from-json FILE\n")
                return 2
            if args.last < 1:
                err.write("error: --last must be >= 1\n")
                return 2
            owner, name = args.repo.split("/", 1)
            client = client or GitHubClient(token=token)
            runs, jobs = client.fetch_history(
                owner, name, limit=args.last, branch=args.branch,
                workflow=args.workflow, with_jobs=not args.no_jobs,
                progress=lambda i, n: err.write(f"\rfetching jobs {i}/{n}")
                if n > 20 else None)
            if len(runs) > 20 and not args.no_jobs:
                err.write("\n")
            repo = args.repo
            if args.export_json:
                with open(args.export_json, "w", encoding="utf-8") as fh:
                    json.dump({"repo": repo, "runs": runs, "jobs": jobs}, fh)
                err.write(f"snapshot saved to {args.export_json} "
                          f"(replay: flaky-hunter --from-json {args.export_json})\n")
    except GitHubError as exc:
        err.write(f"error: {scrub(exc, token)}\n")
        return 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err.write(f"error: {scrub(exc, token)}\n")
        return 2

    if not runs:
        err.write("error: no completed workflow runs found\n")
        return 2

    report = analyze(runs, jobs, repo=repo)
    rendered = {
        "table": lambda: render_table(report, args.top),
        "markdown": lambda: render_markdown(report, args.top),
        "html": lambda: render_html(report, max(args.top, 30)),
        "json": lambda: json.dumps(report, indent=2) + "\n",
    }[args.format]()
    rendered = scrub(rendered, token)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(rendered)
        err.write(f"report written to {args.output}\n")
    else:
        out.write(rendered)

    breached = []
    if args.fail_on_flaky and any(
            s["verdict"] in ("proven flaky", "likely flaky")
            for s in report["series"]):
        breached.append("flaky jobs present")
    if args.max_flaky_score is not None and any(
            s["flaky_score"] >= args.max_flaky_score for s in report["series"]):
        breached.append(f"flaky score >= {args.max_flaky_score}")
    if args.fail_on_regression_pct is not None and any(
            (r["regression_pct"] or 0) >= args.fail_on_regression_pct
            for r in report["regressions"]):
        breached.append(f"regression >= {args.fail_on_regression_pct}%")
    if args.min_health is not None and report["health_score"] < args.min_health:
        breached.append(f"health {report['health_score']} < {args.min_health}")
    if breached:
        err.write("gate failed: " + "; ".join(breached) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
