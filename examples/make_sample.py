"""Generate a synthetic history with a proven-flaky job, a duration
regression with a clear change-point, and an infrastructure burst.
Usage: python examples/make_sample.py > examples/sample-history.json
"""
import json
from datetime import datetime, timedelta, timezone

runs, jobs = [], {}
start = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
run_id = 1000

def add(day_offset, sha, outcomes, durations, attempt=1, hour=9):
    global run_id
    run_id += 1
    created = start + timedelta(days=day_offset, hours=hour - 9)
    started = created + timedelta(seconds=45)
    longest = max(durations.values())
    runs.append({
        "id": run_id, "name": "CI", "status": "completed",
        "conclusion": "failure" if "failure" in outcomes.values() else "success",
        "head_sha": sha, "head_branch": "main", "run_attempt": attempt,
        "event": "push", "created_at": created.isoformat().replace("+00:00", "Z"),
        "run_started_at": started.isoformat().replace("+00:00", "Z"),
        "updated_at": (started + timedelta(seconds=longest)).isoformat().replace("+00:00", "Z"),
        "html_url": f"https://github.com/example/demo/actions/runs/{run_id}",
    })
    jobs[str(run_id)] = [{
        "name": name, "status": "completed", "conclusion": outcomes[name],
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "completed_at": (started + timedelta(seconds=durations[name])).isoformat().replace("+00:00", "Z"),
        "html_url": f"https://github.com/example/demo/actions/runs/{run_id}",
        "steps": [{"name": "Run tests", "conclusion": outcomes[name]}],
    } for name in outcomes]

# 24 days: e2e flips on identical commits, build gets 2x slower on day 16.
for day in range(24):
    sha = f"{day:07d}aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"[:40]
    e2e = "failure" if day % 3 == 0 else "success"
    build_s = 300 if day < 16 else 620
    add(day, sha, {"build": "success", "e2e": e2e, "unit": "success"},
        {"build": build_s, "e2e": 480, "unit": 120})
    if e2e == "failure":  # re-run of the same commit passes: proof
        add(day, sha, {"build": "success", "e2e": "success", "unit": "success"},
            {"build": build_s, "e2e": 470, "unit": 118}, attempt=2, hour=10)

# Infrastructure burst: three jobs fail in the same hour.
add(24, "b" * 40, {"build": "failure", "e2e": "failure", "unit": "failure"},
    {"build": 60, "e2e": 60, "unit": 60}, hour=3)

print(json.dumps({"repo": "example/demo", "runs": runs, "jobs": jobs}, indent=1))
