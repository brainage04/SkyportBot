"""Creates one GitHub issue per feedback item (REST, through the aiohttp that discord.py already needs)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

import aiohttp

from .feedback import FeedbackItem, FeedbackStore, Person, issue_body, issue_labels, issue_title
from .public_text import PublicText, PublicTextError

API = "https://api.github.com"


class GitHubError(Exception):
    pass


class GitHubIssues:
    def __init__(self, repo: str, token: str, session: Any):
        self.repo = repo
        self._token = token
        self._session = session

    async def create(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "SkyportBot",
        }
        payload = {"title": title, "body": body, "labels": labels}
        try:
            async with self._session.post(f"{API}/repos/{self.repo}/issues", json=payload, headers=headers) as r:
                data = await r.json(content_type=None)
                status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            raise GitHubError(f"GitHub request failed: {type(e).__name__}") from e
        if status != HTTPStatus.CREATED:
            message = data.get("message") if isinstance(data, dict) else None
            raise GitHubError(f"GitHub answered {status}: {message or 'no message'}")
        return {"repo": self.repo, "number": data["number"], "url": data["html_url"]}


class IssueSync:
    """Pushes items without an issue to GitHub; one push at a time, so no item gets two issues."""

    def __init__(
        self,
        store: FeedbackStore,
        issues: GitHubIssues | None,
        public: PublicText,
        members: Callable[[], Awaitable[list[Person]]],
    ):
        """`members` reads everyone in the Discord server. It runs before each issue, so that no new name is missed."""
        self.store = store
        self.issues = issues
        self.public = public
        self.members = members
        self._lock = asyncio.Lock()

    async def push(self, item: FeedbackItem) -> dict[str, Any]:
        """The item's issue, created now unless the store already records one."""
        if self.issues is None:
            raise GitHubError("no GitHub token (~/.config/skyport-bot/github-token); the item waits in feedback.jsonl")
        async with self._lock:
            stored = self.store.get(item.id)
            if stored is not None and stored.github is not None:
                item.github = stored.github
            if item.github is None:
                try:
                    self.public.remember_members(await self.members())
                    public = self.public.replacer(item, self.store.items)
                except PublicTextError as e:
                    raise GitHubError(str(e)) from e
                github = await self.issues.create(
                    issue_title(item, public), issue_body(item, public), issue_labels(item)
                )
                self.store.set_github(item.id, github)
                item.github = github
            return item.github

    async def push_pending(self) -> tuple[int, list[str]]:
        """Returns how many issues it created and one error line per item it could not push."""
        created, errors = 0, []
        for item in self.store.pending_github():
            try:
                await self.push(item)
                created += 1
            except GitHubError as e:
                errors.append(f"{item.id}: {e}")
                if self.issues is None:
                    break
        return created, errors
