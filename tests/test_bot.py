import asyncio

import discord
import pytest
from fakes import message, user
from test_feedback import item

from skyport_bot.bot import FeedbackBot, build_commands
from skyport_bot.config import Config
from skyport_bot.feedback import DraftStore, source_from_message


def bot(tmp_path):
    return FeedbackBot(Config(config_dir=tmp_path, data_dir=tmp_path / "data"), github_token=None)


def test_commands_are_guild_only_and_default_to_manage_messages(tmp_path):
    b = bot(tmp_path)
    payloads = [c.to_dict(b.tree) for c in build_commands(b)]
    assert [(p["name"], p["type"]) for p in payloads] == [
        ("Add to feedback", 3),
        ("Add to feedback group", 3),
        ("feedback", 1),
    ]
    assert all(p["default_member_permissions"] == 1 << 13 for p in payloads)  # MANAGE_MESSAGES
    assert payloads[0]["contexts"] == [0] and payloads[2]["dm_permission"] is False
    subcommands = {o["name"]: [a["name"] for a in o.get("options", [])] for o in payloads[2]["options"]}
    assert subcommands == {
        "add": ["text", "title", "kind", "attachment"],
        "finish": ["title", "note", "kind"],
        "cancel": [],
        "draft": [],
    }


def test_already_marked_or_drafted_messages_are_refused(tmp_path):
    b = bot(tmp_path)
    it = item()
    it.github = {"repo": "a/b", "number": 3, "url": "https://github.com/a/b/issues/3"}
    b.store.add(it)
    b.drafts.add(DraftStore.key(1000, 42), source_from_message(message(20, "drafted")))
    assert b.already(10) == "That message is already in feedback item `900` (https://github.com/a/b/issues/3)."
    assert b.already(20) == "That message is already in a draft group (<@42>)."
    assert b.already(30) is None


def test_the_link_command_belongs_to_the_mod_not_the_bot(tmp_path):
    # The game server's mod answers /link, because only it can make a link code and only one
    # process may answer an interaction (a second acknowledgement is 40060). Registering a command named
    # link here would overwrite the mod's and take the interaction; this test keeps the sets disjoint.
    b = bot(tmp_path)
    names = [c.name for c in build_commands(b)]
    assert "link" not in names
    assert not any(n.lower().startswith("link") for n in names)


def test_push_before_setup_hook_raises(tmp_path):
    b = bot(tmp_path)
    assert b.sync is None
    with pytest.raises(RuntimeError, match=r"FeedbackBot\.push called before setup_hook"):
        asyncio.run(b.push(item()))


def test_retry_loop_before_setup_hook_raises(tmp_path):
    b = bot(tmp_path)
    assert b.sync is None
    with pytest.raises(RuntimeError, match=r"FeedbackBot\._retry_loop started before setup_hook"):
        asyncio.run(b._retry_loop())


@pytest.mark.parametrize("failure", [OSError("no route"), discord.ClientException("no intent")])
def test_the_bot_reads_the_members_before_each_issue(tmp_path, failure):
    class Guild:
        failure = None

        def fetch_members(self, limit):
            async def members():
                if self.failure is not None:
                    raise self.failure
                yield user(8, "zoe_k", "Zoe")

            return members()

    class Issues:
        def __init__(self):
            self.sent = []

        async def create(self, title, body, labels):
            self.sent.append(title + body)
            return {"repo": "a/b", "number": 1, "url": "u"}

    async def run():
        b = FeedbackBot(Config(config_dir=tmp_path, data_dir=tmp_path / "data", guild_id=1000, github_repo="a/b"), "tok")
        guild = Guild()
        b.get_guild = lambda guild_id: guild
        await b.setup_hook()
        b.sync.issues = issues
        first = item("1", msgs=[source_from_message(message(10, "zoe fell"))])
        b.store.add(first)
        guild.failure = failure
        assert "pending" in await b.push(first)
        assert issues.sent == [] and len(b.store.pending_github()) == 1
        guild.failure = None
        await b.push(first)
        await b.close()

    issues = Issues()
    asyncio.run(run())
    assert len(issues.sent) == 1 and "zoe" not in issues.sent[0].lower()
