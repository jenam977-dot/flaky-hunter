"""Core analysis for Flaky Hunter.

Pure functions over plain dicts shaped like the GitHub Actions REST API
(workflow runs + jobs). No network, no I/O: everything here is testable
offline and replayable from an exported JSON snapshot ("time machine").
"""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

PASS = "success"
FAIL = {"failure", "timed_out", "startup_failure"}
NEUTRAL = {"cancelled", "skipped", "neutral", "action_required", "stale"}


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def duration_seconds(start, end):
    a, b = parse_time(start), parse_time(end)
    if a is None or b is None:
        return None
    delta = (b - a).total_seconds()
    return delta if delta >= 0 else None


def percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100) * (len(ordered) - 1)
    low, high = math.floor(rank), math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def median(values):
    return statistics.median(values) if values else None


@dataclass
class JobRecord:
    workflow: str
    job: str
    conclusion: str
    sha: str
    branch: str
    run_id: object
    attempt: int
    started_at: object  # datetime | None
    duration_s: object  # float | None
    queue_s: object
    failed_step: str = ""
    url: str = ""


@dataclass
class SeriesStats:
    workflow: str
    job: str
    runs: int = 0
    passed: int = 0
    failed: int = 0
    neutral: int = 0
    flips: int = 0
    flip_rate: float = 0.0
    failure_rate: float = 0.0
    same_sha_flaky: int = 0       # commits where this job both passed and failed
    same_sha_total: int = 0       # commits seen more than once
    flaky_score: float = 0.0      # 0..100
    verdict: str = "stable"
    median_s: object = None
    p95_s: object = None
    recent_median_s: object = None
    baseline_median_s: object = None
    regression_pct: object = None
    regression_s: object = None
    changepoint: dict = field(default_factory=dict)
    wasted_minutes: float = 0.0
    timeline: str = ""
    last_seen: str = ""
    failed_steps: list = field(default_factory=list)


def normalize_runs(raw_runs, raw_jobs_by_run):
    """Flatten API payloads into JobRecords (job level) + run summaries."""
    records = []
    run_summaries = []
    for run in raw_runs:
        if run.get("status") not in (None, "completed"):
            continue
        workflow = run.get("name") or run.get("workflow_name") or "workflow"
        sha = (run.get("head_sha") or "")[:40]
        branch = run.get("head_branch") or ""
        attempt = int(run.get("run_attempt") or 1)
        queue = duration_seconds(run.get("created_at"), run.get("run_started_at"))
        run_dur = duration_seconds(run.get("run_started_at") or run.get("created_at"),
                                   run.get("updated_at"))
        run_summaries.append({
            "id": run.get("id"), "workflow": workflow,
            "conclusion": run.get("conclusion") or "",
            "sha": sha, "branch": branch, "attempt": attempt,
            "created_at": run.get("created_at") or "",
            "duration_s": run_dur, "queue_s": queue,
            "event": run.get("event") or "",
            "url": run.get("html_url") or "",
        })
        jobs = (raw_jobs_by_run or {}).get(str(run.get("id"))) or \
               (raw_jobs_by_run or {}).get(run.get("id")) or []
        if not jobs:
            # Run-level fallback so --no-jobs still produces a useful report.
            records.append(JobRecord(
                workflow=workflow, job="(workflow)", conclusion=run.get("conclusion") or "",
                sha=sha, branch=branch, run_id=run.get("id"), attempt=attempt,
                started_at=parse_time(run.get("run_started_at") or run.get("created_at")),
                duration_s=run_dur, queue_s=queue, url=run.get("html_url") or ""))
            continue
        for job in jobs:
            if job.get("status") not in (None, "completed"):
                continue
            failed_step = ""
            for step in job.get("steps") or []:
                if step.get("conclusion") in FAIL:
                    failed_step = step.get("name") or ""
                    break
            records.append(JobRecord(
                workflow=workflow, job=job.get("name") or "job",
                conclusion=job.get("conclusion") or "", sha=sha, branch=branch,
                run_id=run.get("id"), attempt=attempt,
                started_at=parse_time(job.get("started_at")),
                duration_s=duration_seconds(job.get("started_at"), job.get("completed_at")),
                queue_s=queue, failed_step=failed_step,
                url=job.get("html_url") or run.get("html_url") or ""))
    records.sort(key=lambda r: (r.started_at or datetime.min.replace(tzinfo=timezone.utc)))
    run_summaries.sort(key=lambda r: r["created_at"])
    return records, run_summaries


def _outcome(conclusion):
    if conclusion == PASS:
        return "pass"
    if conclusion in FAIL:
        return "fail"
    return "neutral"


def detect_changepoint(points):
    """points: [(label_dict, duration)] chronological.

    Scan every split (min 3 each side); pick the split maximising the
    between-segment mean shift relative to pooled spread (a t-like score).
    Returns {} when there is not enough data or the shift is negligible.
    """
    values = [d for _, d in points]
    n = len(values)
    if n < 8:
        return {}
    best = None
    overall_sd = statistics.pstdev(values) or 1.0
    for i in range(3, n - 2):
        before, after = values[:i], values[i:]
        m1, m2 = statistics.fmean(before), statistics.fmean(after)
        shift = m2 - m1
        # weight by harmonic-ish sample size so tiny segments don't win
        score = abs(shift) / overall_sd * math.sqrt(min(i, n - i))
        if best is None or score > best[0]:
            best = (score, i, m1, m2)
    if best is None:
        return {}
    score, i, m1, m2 = best
    if m1 <= 0 or abs(m2 - m1) / m1 < 0.15 or score < 1.0:
        return {}
    label = points[i][0]
    return {
        "index": i, "of": n,
        "before_median_s": round(median(values[:i]), 1),
        "after_median_s": round(median(values[i:]), 1),
        "shift_pct": round((m2 - m1) / m1 * 100, 1),
        "confidence": round(min(99.0, score * 22), 0),
        "suspect_run_id": label.get("run_id"),
        "suspect_sha": (label.get("sha") or "")[:7],
        "suspect_date": label.get("date") or "",
        "suspect_url": label.get("url") or "",
    }


def analyze_series(workflow, job, records):
    stats = SeriesStats(workflow=workflow, job=job)
    decisive = [r for r in records if _outcome(r.conclusion) != "neutral"]
    stats.runs = len(records)
    stats.passed = sum(1 for r in records if _outcome(r.conclusion) == "pass")
    stats.failed = sum(1 for r in records if _outcome(r.conclusion) == "fail")
    stats.neutral = stats.runs - stats.passed - stats.failed
    outcomes = [_outcome(r.conclusion) for r in decisive]
    stats.flips = sum(1 for a, b in zip(outcomes, outcomes[1:]) if a != b)
    stats.flip_rate = round(stats.flips / (len(outcomes) - 1), 3) if len(outcomes) > 1 else 0.0
    stats.failure_rate = round(stats.failed / len(decisive), 3) if decisive else 0.0

    # Same-SHA proof: identical code, both outcomes => proven flaky.
    by_sha = defaultdict(set)
    sha_counts = Counter()
    for r in decisive:
        if r.sha:
            by_sha[r.sha].add(_outcome(r.conclusion))
            sha_counts[r.sha] += 1
    repeated = [s for s, c in sha_counts.items() if c > 1]
    stats.same_sha_total = len(repeated)
    stats.same_sha_flaky = sum(1 for s in repeated if by_sha[s] == {"pass", "fail"})

    # Flaky score: same-SHA proof dominates, then flip rate, then how
    # close the failure rate is to a coin toss (50% = maximum entropy).
    proof = (stats.same_sha_flaky / stats.same_sha_total) if stats.same_sha_total else 0.0
    entropy = 1.0 - abs(stats.failure_rate - 0.5) * 2 if decisive else 0.0
    sample_weight = min(1.0, len(decisive) / 10)
    raw = (0.55 * proof + 0.30 * stats.flip_rate + 0.15 * entropy * stats.flip_rate)
    if stats.same_sha_flaky:
        raw = max(raw, 0.65 + 0.35 * proof)
    stats.flaky_score = round(100 * raw * (0.35 + 0.65 * sample_weight), 1) \
        if stats.passed and stats.failed else 0.0

    if stats.same_sha_flaky and stats.flaky_score >= 60:
        stats.verdict = "proven flaky"
    elif stats.flaky_score >= 45:
        stats.verdict = "likely flaky"
    elif stats.failed and not stats.passed:
        stats.verdict = "always failing"
    elif stats.failure_rate >= 0.5 and stats.failed >= 3:
        stats.verdict = "mostly broken"
    elif stats.failed:
        stats.verdict = "occasional failures"
    else:
        stats.verdict = "stable"

    durations = [r.duration_s for r in records if r.duration_s is not None]
    if durations:
        stats.median_s = round(median(durations), 1)
        stats.p95_s = round(percentile(durations, 95), 1)
        window = max(3, len(durations) // 4)
        recent, baseline = durations[-window:], durations[:-window]
        if baseline:
            stats.recent_median_s = round(median(recent), 1)
            stats.baseline_median_s = round(median(baseline), 1)
            if stats.baseline_median_s > 0:
                stats.regression_s = round(stats.recent_median_s - stats.baseline_median_s, 1)
                stats.regression_pct = round(
                    stats.regression_s / stats.baseline_median_s * 100, 1)
        points = [({"run_id": r.run_id, "sha": r.sha,
                    "date": r.started_at.date().isoformat() if r.started_at else "",
                    "url": r.url}, r.duration_s)
                  for r in records if r.duration_s is not None]
        stats.changepoint = detect_changepoint(points)

    # Wasted minutes: failed attempts on commits that eventually passed,
    # plus explicit re-run attempts (run_attempt > 1) that failed.
    passing_shas = {r.sha for r in decisive if _outcome(r.conclusion) == "pass" and r.sha}
    wasted = 0.0
    for r in records:
        if _outcome(r.conclusion) == "fail" and r.duration_s and \
                (r.sha in passing_shas or r.attempt > 1):
            wasted += r.duration_s
    stats.wasted_minutes = round(wasted / 60, 1)

    symbols = {"pass": "✓", "fail": "✗", "neutral": "·"}
    stats.timeline = "".join(symbols[_outcome(r.conclusion)] for r in records[-40:])
    dated = [r.started_at for r in records if r.started_at]
    stats.last_seen = max(dated).date().isoformat() if dated else ""
    stats.failed_steps = Counter(
        r.failed_step for r in records if r.failed_step).most_common(3)
    return stats


def failure_clusters(records):
    """Group failures by workflow/job/step and spot infra-style bursts."""
    groups = Counter()
    examples = {}
    for r in records:
        if _outcome(r.conclusion) == "fail":
            key = (r.workflow, r.job, r.failed_step or "(no step info)")
            groups[key] += 1
            examples[key] = r
    clusters = [{
        "workflow": w, "job": j, "step": s, "failures": count,
        "example_url": examples[(w, j, s)].url,
        "last_sha": (examples[(w, j, s)].sha or "")[:7],
    } for (w, j, s), count in groups.most_common()]

    # Burst detection: >=3 distinct jobs failing inside one clock hour
    # usually means infrastructure (runner/network/registry), not code.
    by_hour = defaultdict(set)
    hour_failures = Counter()
    for r in records:
        if _outcome(r.conclusion) == "fail" and r.started_at:
            hour = r.started_at.strftime("%Y-%m-%d %H:00 UTC")
            by_hour[hour].add((r.workflow, r.job))
            hour_failures[hour] += 1
    bursts = [{"hour": h, "jobs_affected": len(jobs), "failures": hour_failures[h]}
              for h, jobs in sorted(by_hour.items()) if len(jobs) >= 3]
    return clusters, bursts


def health_score(series, run_summaries):
    if not run_summaries:
        return 100, "A"
    decisive = [r for r in run_summaries if _outcome(r["conclusion"]) != "neutral"]
    pass_rate = (sum(1 for r in decisive if _outcome(r["conclusion"]) == "pass")
                 / len(decisive)) if decisive else 1.0
    flaky_penalty = sum(s.flaky_score for s in series if s.flaky_score >= 45) / max(1, len(series))
    regression_penalty = sum(
        min(30.0, s.regression_pct) for s in series
        if s.regression_pct and s.regression_pct > 20) / max(1, len(series))
    score = round(max(0.0, min(100.0,
        pass_rate * 100 - flaky_penalty * 0.5 - regression_penalty * 0.4)))
    grade = ("A" if score >= 90 else "B" if score >= 75 else
             "C" if score >= 60 else "D" if score >= 40 else "F")
    return score, grade


def analyze(raw_runs, raw_jobs_by_run, repo=""):
    records, run_summaries = normalize_runs(raw_runs, raw_jobs_by_run)
    grouped = defaultdict(list)
    for r in records:
        grouped[(r.workflow, r.job)].append(r)
    series = [analyze_series(w, j, rs) for (w, j), rs in grouped.items()]
    series.sort(key=lambda s: (-s.flaky_score, -(s.regression_pct or 0), -s.failed))
    clusters, bursts = failure_clusters(records)
    score, grade = health_score(series, run_summaries)
    queues = [r["queue_s"] for r in run_summaries if r["queue_s"] is not None]
    report = {
        "repo": repo,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "runs_analyzed": len(run_summaries),
        "job_executions": len(records),
        "health_score": score,
        "health_grade": grade,
        "median_queue_s": round(median(queues), 1) if queues else None,
        "p95_queue_s": round(percentile(queues, 95), 1) if queues else None,
        "total_wasted_minutes": round(sum(s.wasted_minutes for s in series), 1),
        "proven_flaky": [f"{s.workflow} / {s.job}" for s in series
                         if s.verdict == "proven flaky"],
        "quarantine_candidates": [
            {"workflow": s.workflow, "job": s.job, "flaky_score": s.flaky_score,
             "same_sha_flaky": s.same_sha_flaky, "wasted_minutes": s.wasted_minutes}
            for s in series if s.flaky_score >= 60],
        "series": [series_to_dict(s) for s in series],
        "failure_clusters": clusters,
        "failure_bursts": bursts,
        "regressions": [
            {"workflow": s.workflow, "job": s.job,
             "regression_pct": s.regression_pct, "regression_s": s.regression_s,
             "baseline_median_s": s.baseline_median_s,
             "recent_median_s": s.recent_median_s, "changepoint": s.changepoint}
            for s in series if s.regression_pct is not None and s.regression_pct >= 20
            and (s.regression_s or 0) >= 10],
    }
    return report


def series_to_dict(s):
    return {
        "workflow": s.workflow, "job": s.job, "runs": s.runs,
        "passed": s.passed, "failed": s.failed, "neutral": s.neutral,
        "flips": s.flips, "flip_rate": s.flip_rate,
        "failure_rate": s.failure_rate,
        "same_sha_flaky": s.same_sha_flaky, "same_sha_total": s.same_sha_total,
        "flaky_score": s.flaky_score, "verdict": s.verdict,
        "median_s": s.median_s, "p95_s": s.p95_s,
        "recent_median_s": s.recent_median_s,
        "baseline_median_s": s.baseline_median_s,
        "regression_pct": s.regression_pct, "regression_s": s.regression_s,
        "changepoint": s.changepoint, "wasted_minutes": s.wasted_minutes,
        "timeline": s.timeline, "last_seen": s.last_seen,
        "failed_steps": [{"step": name, "count": count}
                         for name, count in s.failed_steps],
    }


_SECRET_RE = re.compile(r"(ghp|gho|github_pat)_[A-Za-z0-9_]{8,}")


def scrub(text, token=""):
    """Remove any token-shaped strings before printing errors/reports."""
    out = _SECRET_RE.sub("[redacted]", str(text))
    if token:
        out = out.replace(token, "[redacted]")
    return out
