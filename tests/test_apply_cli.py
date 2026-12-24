import asyncio
import json
import tomllib

import discord
import pytest
from fakes import GUILD_ID, inventory, message

from skyport_bot import cli
from skyport_bot.apply import ApplyError, Executor
from skyport_bot.export import items_from_history
from skyport_bot.feedback import FeedbackStore, write_jsonl
from skyport_bot.plan import compute_diff, parse_plan

P = discord.Permissions


class Recorder:
    def __init__(self):
        self.calls = []


class FakeChannel:
    def __init__(self, rec, cid, name):
        self.rec, self.id, self.name = rec, cid, name

    async def edit(self, **kw):
        self.rec.calls.append(("edit", self.name, kw))

    async def set_permissions(self, target, *, overwrite, reason):
        self.rec.calls.append(("set_permissions", self.name, target.id, overwrite.pair() if overwrite else None))


class FakeGuild:
    def __init__(self, fail_on=None):
        self.rec = Recorder()
        self.roles = {GUILD_ID: discord.Object(GUILD_ID, type=discord.Role), 3: discord.Object(3, type=discord.Role)}
        self.channels = {20: FakeChannel(self.rec, 20, "General"), 30: FakeChannel(self.rec, 30, "general"),
                         31: FakeChannel(self.rec, 31, "feedback")}  # fmt: skip
        self.fail_on = fail_on
        self.next_id = 500

    def _new(self, kind, name, kw):
        if self.fail_on == name:
            raise discord.DiscordException("boom")
        self.next_id += 1
        self.rec.calls.append((kind, name, kw))
        return self.next_id

    def get_role(self, rid):
        return self.roles.get(rid)

    def get_channel(self, cid):
        return self.channels.get(cid)

    def get_member(self, mid):
        return None

    async def fetch_member(self, mid):
        self.rec.calls.append(("fetch_member", mid))
        return discord.Object(mid, type=discord.Member)

    async def create_role(self, **kw):
        rid = self._new("create_role", kw["name"], kw)
        role = discord.Object(rid, type=discord.Role)
        self.roles[rid] = role
        return role

    async def create_category(self, name, **kw):
        cid = self._new("create_category", name, kw)
        self.channels[cid] = FakeChannel(self.rec, cid, name)
        return self.channels[cid]

    async def create_text_channel(self, name, **kw):
        return self._new("create_text_channel", name, kw)

    async def create_voice_channel(self, name, **kw):
        return self._new("create_voice_channel", name, kw)


PLAN = """
[[roles]]
name = "Staff"
color = "#e67e22"
permissions = ["kick_members"]
[[categories]]
name = "Staff Room"
[[categories.overwrites]]
target = "@everyone"
deny = ["view_channel"]
[[categories.overwrites]]
target = "Staff"
allow = ["view_channel"]
[[channels]]
name = "staff-chat"
category = "Staff Room"
[[channels]]
name = "lobby"
type = "voice"
[[channels.overwrites]]
target = "member:77"
allow = ["connect"]
[[channels]]
name = "general"
category = "Staff Room"
sync_permissions = true
"""


def diff_for(text):
    d = compute_diff(parse_plan(tomllib.loads(text)), inventory())
    assert d.errors == []
    return d


def test_executor_creates_in_order_and_resolves_new_roles_and_categories():
    d = diff_for(PLAN)
    guild = FakeGuild()
    lines = []
    assert asyncio.run(Executor(guild, log=lines.append).run(d.actions)) == len(d.actions)
    calls = guild.rec.calls
    kinds = [c[0] for c in calls]
    assert kinds == ["create_role", "create_category", "create_text_channel", "fetch_member", "create_voice_channel",
                     "edit"]  # fmt: skip

    create_role = next(c for c in calls if c[0] == "create_role")
    assert create_role[2]["colour"] == discord.Colour(0xE67E22)
    assert create_role[2]["permissions"] == P(kick_members=True)
    assert create_role[2]["reason"] == "SkyportBot layout plan"

    cat = next(c for c in calls if c[0] == "create_category")
    staff_id = 501
    assert {t.id: o.pair() for t, o in cat[2]["overwrites"].items()} == {
        GUILD_ID: (P.none(), P(view_channel=True)),
        staff_id: (P(view_channel=True), P.none()),
    }
    chat = next(c for c in calls if c[0] == "create_text_channel")
    assert chat[2]["category"].name == "Staff Room"
    assert {t.id for t in chat[2]["overwrites"]} == {GUILD_ID, staff_id}

    voice = next(c for c in calls if c[0] == "create_voice_channel")
    assert voice[2]["category"] is None
    assert ("fetch_member", 77) in calls
    assert [(t.id, o.pair()) for t, o in voice[2]["overwrites"].items()] == [(77, (P(connect=True), P.none()))]

    move = next(c for c in calls if c[0] == "edit" and c[1] == "general")
    assert move[2]["category"].name == "Staff Room"
    assert {t.id for t in move[2]["overwrites"]} == {GUILD_ID, staff_id}
    assert "synced_with" not in move[2]
    assert lines[0].startswith(f"[1/{len(d.actions)}] create role Staff")


def test_executor_overwrite_edits_and_stops_at_first_failure():
    d = diff_for(
        "[[channels]]\nname = 'feedback'\n[[channels.overwrites]]\ntarget = 'Member'\ndeny = ['send_messages']\n"
        "[[channels]]\nname = 'general'\n[[channels.overwrites]]\ntarget = '@everyone'\n"
        "[[channels]]\nname = 'boom'\n[[channels]]\nname = 'never'\n"
    )
    guild = FakeGuild(fail_on="boom")
    with pytest.raises(ApplyError) as e:
        asyncio.run(Executor(guild, log=lambda _: None).run(d.actions))
    assert e.value.done == 2
    assert guild.rec.calls == [
        ("set_permissions", "feedback", 3, (P.none(), P(send_messages=True))),
        ("set_permissions", "general", GUILD_ID, None),
    ]


# --- CLI without Discord ------------------------------------------------------------------------------------------


def test_invite_url_command(capsys):
    assert cli.main(["invite-url", "123"]) == 0
    assert "permissions=66624&" in capsys.readouterr().out
    assert cli.main(["invite-url", "123", "--with-apply"]) == 0
    assert "permissions=268502096&" in capsys.readouterr().out


def test_offline_dry_run(tmp_path, capsys):
    inv = tmp_path / "inventory.json"
    inv.write_text(json.dumps(inventory()))
    plan = tmp_path / "plan.toml"
    plan.write_text("[[roles]]\nname = 'Staff'\n")
    assert cli.main(["apply", str(plan), "--dry-run", "--inventory", str(inv)]) == 0
    assert "1. create role Staff: name 'Staff'" in capsys.readouterr().out
    plan.write_text("[[roles]]\nname = 'Skyport Bot'\nhoist = true\n")
    assert cli.main(["apply", str(plan), "--dry-run", "--inventory", str(inv)]) == 2
    assert cli.main(["apply", str(plan), "--inventory", str(inv)]) == 2  # --inventory only with --dry-run


def test_import_selected_export_items(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    config = tmp_path / "config.toml"
    config.write_text(f'data_dir = "{tmp_path / "data"}"\n')
    export = tmp_path / "export.jsonl"
    write_jsonl(export, items_from_history([message(1, "a"), message(2, "b", minute=1)], []))
    assert cli.main(["--config", str(config), "import", str(export), "--id", "export-2"]) == 0
    store = FeedbackStore(tmp_path / "data" / "feedback.jsonl")
    assert [i.id for i in store.items] == ["export-2"]
    assert cli.main(["--config", str(config), "import", str(export), "--all"]) == 0
    assert "skip export-2" in capsys.readouterr().out
    assert len(FeedbackStore(tmp_path / "data" / "feedback.jsonl").items) == 2
    assert cli.main(["--config", str(config), "import", str(export), "--id", "nope"]) == 2
    assert cli.main(["--config", str(config), "sync"]) == 2  # no GitHub token
