"""GitHub issue tools (REST API).

Reads work anonymously on public repositories (60 requests/hour); set
``GITHUB_TOKEN`` for higher limits, private repositories, and the write tools.

For offline demos and tests, set ``OPSAGENT_GITHUB_FIXTURE`` to a JSON file of
issues; reads come from it and writes are applied to it instead of GitHub.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .base import Tool, ToolError

API = "https://api.github.com"


def _slim(issue: dict) -> dict:
    return {
        "number": issue["number"],
        "title": issue["title"],
        "state": issue.get("state"),
        "labels": [l["name"] if isinstance(l, dict) else l for l in issue.get("labels", [])],
        "author": (issue.get("user") or {}).get("login") if isinstance(issue.get("user"), dict) else issue.get("user"),
        "comments": issue.get("comments", 0) if isinstance(issue.get("comments"), int) else len(issue.get("comments", [])),
        "created_at": issue.get("created_at"),
        "body": (issue.get("body") or "")[:4000],
    }


class GitHubBackend:
    def __init__(self) -> None:
        self.token = os.environ.get("GITHUB_TOKEN")

    def _req(self, method: str, path: str, body: dict | None = None) -> Any:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "research-ops-agent"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as e:
            raise ToolError(f"GitHub {method} {path} -> {e.code}: {e.read()[:500].decode(errors='replace')}")

    def _need_token(self) -> None:
        if not self.token:
            raise ToolError("GITHUB_TOKEN is not set, so writes to GitHub are not possible.")

    async def list_issues(self, repo: str, state: str, labels: str, limit: int) -> list[dict]:
        q = f"/repos/{repo}/issues?state={state}&per_page={min(limit, 100)}"
        if labels:
            q += f"&labels={labels}"
        items = await asyncio.to_thread(self._req, "GET", q)
        return [_slim(i) for i in items if "pull_request" not in i][:limit]

    async def get_issue(self, repo: str, number: int) -> dict:
        issue = await asyncio.to_thread(self._req, "GET", f"/repos/{repo}/issues/{number}")
        out = _slim(issue)
        if issue.get("comments"):
            comments = await asyncio.to_thread(self._req, "GET", f"/repos/{repo}/issues/{number}/comments?per_page=20")
            out["comment_bodies"] = [{"author": c["user"]["login"], "body": c["body"][:1500]} for c in comments]
        return out

    async def add_labels(self, repo: str, number: int, labels: list[str]) -> Any:
        self._need_token()
        res = await asyncio.to_thread(self._req, "POST", f"/repos/{repo}/issues/{number}/labels", {"labels": labels})
        return {"labels": [l["name"] for l in res]}

    async def comment(self, repo: str, number: int, body: str) -> Any:
        self._need_token()
        res = await asyncio.to_thread(self._req, "POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
        return {"comment_url": res.get("html_url")}


class FixtureBackend:
    """Same surface as GitHubBackend, backed by a local JSON file: {"owner/repo": [issue, ...]}."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def _load(self) -> dict:
        return json.loads(self.path.read_text())

    def _issue(self, data: dict, repo: str, number: int) -> dict:
        for i in data.get(repo, []):
            if i["number"] == number:
                return i
        raise ToolError(f"{repo}#{number} not found")

    async def list_issues(self, repo, state, labels, limit):
        items = [i for i in self._load().get(repo, []) if state == "all" or i.get("state", "open") == state]
        if labels:
            want = set(labels.split(","))
            items = [i for i in items if want <= set(i.get("labels", []))]
        return [_slim(i) for i in items][:limit]

    async def get_issue(self, repo, number):
        i = self._issue(self._load(), repo, number)
        return {**_slim(i), "comment_bodies": i.get("comments", [])}

    async def add_labels(self, repo, number, labels):
        data = self._load()
        i = self._issue(data, repo, number)
        i["labels"] = sorted(set(i.get("labels", [])) | set(labels))
        self.path.write_text(json.dumps(data, indent=2))
        return {"labels": i["labels"], "note": "applied to fixture, not GitHub"}

    async def comment(self, repo, number, body):
        data = self._load()
        i = self._issue(data, repo, number)
        i.setdefault("comments", []).append({"author": "research-ops-agent", "body": body})
        self.path.write_text(json.dumps(data, indent=2))
        return {"comment_url": f"fixture://{repo}/issues/{number}#comment-{len(i['comments'])}"}


def github_tools() -> list[Tool]:
    fixture = os.environ.get("OPSAGENT_GITHUB_FIXTURE")
    gh = FixtureBackend(fixture) if fixture else GitHubBackend()
    repo_prop = {"type": "string", "description": "Repository as owner/name, e.g. octocat/hello-world"}

    async def list_issues(a):
        return json.dumps(await gh.list_issues(a["repo"], a.get("state", "open"), a.get("labels", ""), a.get("limit", 30)))

    async def get_issue(a):
        return json.dumps(await gh.get_issue(a["repo"], int(a["number"])))

    async def add_labels(a):
        return json.dumps(await gh.add_labels(a["repo"], int(a["number"]), list(a["labels"])))

    async def comment(a):
        return json.dumps(await gh.comment(a["repo"], int(a["number"]), a["body"]))

    return [
        Tool("github_list_issues",
             "List issues (not pull requests) in a GitHub repository, with title, labels, author and body.",
             {"type": "object", "additionalProperties": False, "required": ["repo"], "properties": {
                 "repo": repo_prop,
                 "state": {"type": "string", "enum": ["open", "closed", "all"]},
                 "labels": {"type": "string", "description": "Comma-separated labels that must all be present"},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 100}}},
             list_issues, writes=False),
        Tool("github_get_issue", "Get one issue with its full body and up to 20 comments.",
             {"type": "object", "additionalProperties": False, "required": ["repo", "number"],
              "properties": {"repo": repo_prop, "number": {"type": "integer"}}},
             get_issue, writes=False),
        Tool("github_add_labels", "Add labels to an issue. WRITE: needs human approval.",
             {"type": "object", "additionalProperties": False, "required": ["repo", "number", "labels"],
              "properties": {"repo": repo_prop, "number": {"type": "integer"},
                             "labels": {"type": "array", "items": {"type": "string"}, "minItems": 1}}},
             add_labels, writes=True),
        Tool("github_comment", "Post a comment on an issue. WRITE: needs human approval.",
             {"type": "object", "additionalProperties": False, "required": ["repo", "number", "body"],
              "properties": {"repo": repo_prop, "number": {"type": "integer"},
                             "body": {"type": "string", "description": "Markdown comment body"}}},
             comment, writes=True),
    ]
