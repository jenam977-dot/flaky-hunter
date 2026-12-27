# 🕰️ Flaky Hunter — CI Time Machine

**Replay your GitHub Actions history and get proof, not opinions:**
which jobs are *proven* flaky, when CI got slower and **which commit it
started at**, which failures cluster together, and how many minutes
re-runs are burning.

```bash
pip install actions-flaky-hunter
flaky-hunter owner/repo --last 200
```

No token needed for public repos. For private repos or higher rate
limits, set `GITHUB_TOKEN` (fine-grained, `actions: read` is enough).
The token is only sent in the Authorization header and is scrubbed from
every error and report.

## What it finds

- **Proven flaky jobs** — the strongest possible evidence: the *same
  commit SHA* both passed and failed. No guessing from flip rates alone.
- **Flaky score 0–100** per job, combining same-SHA proof, outcome flip
  rate, and failure-rate entropy, weighted by sample size.
- **Duration regressions with a suspect commit** — recent vs baseline
  median, plus change-point detection over the whole timeline that
  names the run/commit where the slowdown began, with a confidence %.
- **Failure clusters** by workflow / job / failing step.
- **Failure bursts** — 3+ jobs failing in the same hour usually means
  infrastructure (runner, network, registry), not your code.
- **Wasted minutes** — time burned on failed attempts of commits that
  eventually passed, plus failed re-run attempts.
- **Queue wait** median/p95, a **health score + grade**, per-job
  pass/fail timelines, and a **quarantine candidate** list.

## Example

```text
$ flaky-hunter example/demo --from-json examples/sample-history.json
Flaky Hunter — CI Time Machine
example/demo: health 52/100 (D) · 33 runs · 99 job executions · 1 proven flaky · 64.0 min wasted on re-runs

score  verdict               pass/fail flips same-SHA  median    regr  job
  100  proven flaky         24/9          16 8/8         8.0m     +0%  CI / e2e
       ✗✓✓✓✗✓✓✓✗✓✓✓✗✓✓✓✗✓✓✓✗✓✓✓✗✓✓✓✗
    1  occasional failures  32/1           1 0/8         5.0m   +107%  CI / build
...
Duration regressions (recent vs baseline median):
  CI / build: 5.0m -> 10.3m (+107%) — shift began near 2026-12-17 (0000016, 99% confidence)
```

## Reports & CI gates

```bash
flaky-hunter owner/repo --format html --output report.html   # self-contained dashboard
flaky-hunter owner/repo --format markdown                    # paste into an issue/PR
flaky-hunter owner/repo --format json                        # feed your own tooling

# Gate a scheduled workflow: fail if flakiness or regressions creep in
flaky-hunter owner/repo --last 100 --fail-on-flaky --fail-on-regression-pct 30
```

Exit codes: `0` healthy · `1` gate breached (`--fail-on-flaky`,
`--max-flaky-score`, `--fail-on-regression-pct`, `--min-health`) ·
`2` usage/API error.

## Time-machine snapshots

Export history once, replay it forever — offline, in tests, or to
compare before/after a fix:

```bash
flaky-hunter owner/repo --last 300 --export-json history.json
flaky-hunter --from-json history.json --format html --output report.html
```

Try the bundled synthetic demo (a proven-flaky e2e job, a 2× build
slowdown with a clear suspect commit, and an infrastructure burst):

```bash
python examples/make_sample.py > examples/sample-history.json
flaky-hunter --from-json examples/sample-history.json
```

## Options

| Flag | Meaning |
|---|---|
| `--last N` | workflow runs to analyze (default 100) |
| `--branch NAME` | only runs on this branch |
| `--workflow ci.yml` | only this workflow |
| `--no-jobs` | run-level only: 1 API call per page, less detail |
| `--top N` | jobs shown in the report (default 20) |
| `--from-json FILE` | replay an exported snapshot, no API calls |
| `--export-json FILE` | save the raw snapshot while analyzing |
| `--format table\|json\|markdown\|html` | output format |
| `--output FILE` | write the report to a file |

Note: job-level analysis costs one API call per run. `--last 200`
without a token can hit the unauthenticated rate limit (60/hour);
set `GITHUB_TOKEN` (5,000/hour) or use `--no-jobs`.

## How the flaky score works

`score = 55% same-SHA proof + 30% flip rate + 15% entropy×flips`,
scaled by sample size. Any job with same-SHA proof starts at 65+.
Verdicts: **proven flaky** (same commit passed *and* failed),
**likely flaky**, **always failing** (broken, not flaky — score 0),
**mostly broken**, **occasional failures**, **stable**.

Zero dependencies, Python ≥ 3.10, MIT licensed.

## Development

```bash
python -m unittest discover -s tests -v
```

## Contributing

Issues and pull requests are welcome. Please include a minimal reproduction
(input file or scenario) for bugs, and a failing test for behaviour changes.

```bash
pip install -e . pytest
python -m pytest -q
```

Keep changes small and deterministic: no network calls in tests, no new
runtime dependencies without discussion, and never print secret values in
reports or test output.
