"""Minimal GitHub Actions REST client (stdlib only).

The token is read from the environment by the CLI and passed in; it is
only ever placed in the Authorization header and is scrubbed from every
error message.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .core import scrub

API = "https://api.github.com"


class GitHubError(Exception):
    pass


class GitHubClient:
    def __init__(self, token="", api_base=API, opener=None):
        self._token = token or ""
        self.api_base = api_base.rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self.rate_remaining = None

    def _get(self, path, params=None):
        url = self.api_base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "flaky-hunter",
            **({"Authorization": f"Bearer {self._token}"} if self._token else {}),
        })
        try:
            with self._opener(request, timeout=30) as response:
                remaining = response.headers.get("X-RateLimit-Remaining")
                self.rate_remaining = int(remaining) if remaining else None
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("message", "")
            except Exception:
                pass
            hint = ""
            if exc.code in (401, 403) and not self._token:
                hint = " (set GITHUB_TOKEN to raise limits / access private repos)"
            elif exc.code == 403:
                hint = " (rate limited or token lacks actions:read)"
            elif exc.code == 404:
                hint = " (repo not found or token cannot see it)"
            raise GitHubError(scrub(
                f"GitHub API {exc.code} on {path}: {detail}{hint}", self._token)) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError(scrub(
                f"network error calling GitHub API: {exc}", self._token)) from None

    def fetch_runs(self, owner, repo, limit=100, branch="", workflow=""):
        runs, page = [], 1
        while len(runs) < limit:
            params = {"per_page": min(100, limit - len(runs)), "page": page,
                      "status": "completed"}
            if branch:
                params["branch"] = branch
            if workflow:
                path = f"/repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
            else:
                path = f"/repos/{owner}/{repo}/actions/runs"
            payload = self._get(path, params)
            batch = payload.get("workflow_runs") or []
            if not batch:
                break
            runs.extend(batch)
            page += 1
        return runs[:limit]

    def fetch_jobs(self, owner, repo, run_id):
        payload = self._get(
            f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
            {"per_page": 100, "filter": "latest"})
        return payload.get("jobs") or []

    def fetch_history(self, owner, repo, limit=100, branch="", workflow="",
                      with_jobs=True, progress=None):
        runs = self.fetch_runs(owner, repo, limit, branch, workflow)
        jobs_by_run = {}
        if with_jobs:
            for index, run in enumerate(runs, 1):
                jobs_by_run[str(run["id"])] = self.fetch_jobs(owner, repo, run["id"])
                if progress:
                    progress(index, len(runs))
        return runs, jobs_by_run
