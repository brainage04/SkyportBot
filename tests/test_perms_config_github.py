import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
from fakes import message
from test_feedback import item

from skyport_bot.config import ConfigError, load_config, read_secret
from skyport_bot.feedback import FeedbackStore, source_from_message
from skyport_bot.github import GitHubError, GitHubIssues, IssueSync
from skyport_bot.perms import (
    APPLY_PERMISSIONS,
    FEEDBACK_PERMISSIONS,
    can_mark,
    invite_url,
    parse_permissions,
    permission_names,
)
from skyport_bot.public_text import PublicText

# --- permissions ---------------------------------------------------------------------------------------------------


def test_invite_permissions_match_discords_documented_bits():
    # https://discord.com/developers/docs/topics/permissions: ADD_REACTIONS 1<<6, VIEW_CHANNEL 1<<10,
    # READ_MESSAGE_HISTORY 1<<16, MANAGE_CHANNELS 1<<4, MANAGE_ROLES 1<<28.
    assert FEEDBACK_PERMISSIONS.value == (1 << 6) | (1 << 10) | (1 << 16) == 66624
    assert APPLY_PERMISSIONS.value == (1 << 4) | (1 << 28)
    assert FEEDBACK_PERMISSIONS.value | APPLY_PERMISSIONS.value == 268502096


def test_invite_url():
    assert invite_url(123, 66624) == (
        "https://discord.com/oauth2/authorize?client_id=123&permissions=66624"
        "&integration_type=0&scope=bot+applications.commands"
    )


def test_permission_names_round_trip_and_reject_unknown():
    value = parse_permissions(["view_channel", "send_messages"])
    assert set(permission_names(value)) == {"send_messages", "view_channel"}
    assert parse_permissions(["read_messages"]) == parse_permissions(["view_channel"])  # discord.py alias
    with pytest.raises(ValueError):
        parse_permissions(["fly"])


def member(uid=5, roles=(), **perms):
    return SimpleNamespace(
        id=uid,
        roles=[SimpleNamespace(id=rid, name=name) for rid, name in roles],
        guild_permissions=discord.Permissions(**perms),
    )


def test_can_mark():
    assert can_mark(member(uid=1), owner_id=1, feedback_roles=["Staff"])
    assert can_mark(member(administrator=True), 1, ["Staff"])
    assert can_mark(member(roles=[(40, "Staff")]), 1, ["Staff"])
    assert can_mark(member(roles=[(40, "Helper")]), 1, ["40"])
    assert not can_mark(member(roles=[(41, "Member")], manage_messages=True), 1, ["Staff"])
    assert can_mark(member(manage_messages=True), 1, [])
    assert not can_mark(member(), 1, [])
    assert not can_mark(member(), None, [])


# --- config --------------------------------------------------------------------------------------------------------


def test_config_defaults_and_values(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.guild_id is None and cfg.github_repo is None
    with pytest.raises(ConfigError, match="set github_repo"):
        cfg.issue_repo
    path = tmp_path / "config.toml"
    path.write_text('guild_id = "123"\nfeedback_roles = ["Staff", 456]\ndata_dir = "~/x"\n')
    cfg = load_config(path)
    assert cfg.guild_id == 123
    assert cfg.feedback_roles == ("Staff", "456")
    assert cfg.data_dir == Path(os.path.expanduser("~/x"))
    assert cfg.token_file == tmp_path / "token"


def test_config_rejects_unknown_keys(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("guild = 1\n")
    with pytest.raises(ConfigError, match="unknown keys"):
        load_config(path)


def test_secret_must_be_private_single_line(tmp_path):
    path = tmp_path / "token"
    path.write_text("abc\n")
    path.chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        read_secret(path, "token")
    path.chmod(0o600)
    assert read_secret(path, "token") == "abc"
    with pytest.raises(ConfigError, match="missing"):
        read_secret(tmp_path / "nope", "token")


# --- GitHub --------------------------------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def json(self, content_type=None):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def no_members():
    return []


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json, headers):
        self.calls.append((url, json, headers))
        return self.responses.pop(0)


def test_issue_created_once_with_title_body_labels(tmp_path):
    store = FeedbackStore(tmp_path / "f.jsonl")
    it = item()
    store.add(it)
    session = FakeSession(FakeResponse(201, {"number": 4, "html_url": "https://github.com/x/y/issues/4"}))
    sync = IssueSync(store, GitHubIssues("example/feedback", "tok", session), PublicText(tmp_path), no_members)
    assert asyncio.run(sync.push(it))["number"] == 4
    assert asyncio.run(sync.push(it))["number"] == 4  # no second request
    url, payload, headers = session.calls[0]
    assert len(session.calls) == 1
    assert url == "https://api.github.com/repos/example/feedback/issues"
    assert payload["labels"] == ["needs-triage", "marked"]
    assert payload["title"] == "The bow does no damage in SkyWars"
    assert headers["Authorization"] == "Bearer tok"
    assert FeedbackStore(tmp_path / "f.jsonl").items[0].github["url"].endswith("/4")


def test_failed_issue_stays_pending_and_is_retried(tmp_path):
    store = FeedbackStore(tmp_path / "f.jsonl")
    store.add(item("1"))
    store.add(item("2", msgs=[source_from_message(message(11, "other"))]))
    session = FakeSession(
        FakeResponse(403, {"message": "Resource not accessible"}),
        FakeResponse(201, {"number": 5, "html_url": "u5"}),
        FakeResponse(201, {"number": 6, "html_url": "u6"}),
    )
    sync = IssueSync(store, GitHubIssues("a/b", "t", session), PublicText(tmp_path), no_members)
    created, errors = asyncio.run(sync.push_pending())
    assert created == 1 and errors == ["1: GitHub answered 403: Resource not accessible"]
    created, errors = asyncio.run(sync.push_pending())
    assert created == 1 and errors == [] and store.pending_github() == []


def test_without_token_items_wait(tmp_path):
    store = FeedbackStore(tmp_path / "f.jsonl")
    store.add(item())
    sync = IssueSync(store, None, PublicText(tmp_path), no_members)
    with pytest.raises(GitHubError, match="github-token"):
        asyncio.run(sync.push(store.items[0]))
    created, errors = asyncio.run(sync.push_pending())
    assert created == 0 and len(errors) == 1
