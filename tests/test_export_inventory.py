import asyncio
from types import SimpleNamespace

import discord
from fakes import GUILD_ID, message, user

from skyport_bot.export import collect, items_from_history
from skyport_bot.inventory import build_inventory


def test_export_one_item_per_message_and_per_thread():
    channel = [
        message(1, "first idea", minute=1),
        message(2, "", mtype="recipient_add", minute=2),  # system message
        message(3, "second idea", minute=3, reply_to=1),
    ]
    thread = SimpleNamespace(id=60, name="Bed Wars bugs")
    tchan = SimpleNamespace(id=60, name="Bed Wars bugs")
    thread_msgs = [
        message(60, "", channel=tchan, mtype="thread_starter_message", minute=4),
        message(61, "beds float", channel=tchan, minute=5, author=user(8, "alex")),
        message(62, "same here", channel=tchan, minute=6),
    ]
    items = items_from_history(channel, [(thread, thread_msgs)], exported_at="2026-11-14T00:00:00Z")
    assert [i.id for i in items] == ["export-1", "export-3", "export-thread-60"]
    assert all(i.source == "export" and i.marked_by is None for i in items)
    assert items[1].messages[0].reply_to == 1
    grouped = items[2]
    assert grouped.title == "Bed Wars bugs"
    assert [m.message_id for m in grouped.messages] == [61, 62]
    assert grouped.messages[0].channel_name == "Bed Wars bugs"


class AsyncList:
    def __init__(self, items):
        self.items = items

    def __aiter__(self):
        async def gen():
            for i in self.items:
                yield i

        return gen()


def test_collect_reads_history_active_and_archived_threads():
    msgs = [message(1, "hello", minute=1)]
    active = SimpleNamespace(id=70, name="active", history=lambda **kw: AsyncList([message(71, "a", minute=7)]))
    archived = SimpleNamespace(id=80, name="old", history=lambda **kw: AsyncList([message(81, "b", minute=8)]))
    calls = []

    def history(**kw):
        calls.append(kw)
        return AsyncList(msgs)

    channel = SimpleNamespace(
        name="feedback",
        type="text",
        history=history,
        threads=[active],
        archived_threads=lambda **kw: AsyncList([archived]),
    )
    logs = []
    items = asyncio.run(collect(channel, log=logs.append))
    assert calls == [{"limit": None, "oldest_first": True}]
    assert [i.id for i in items] == ["export-1", "export-thread-70", "export-thread-80"]
    assert not any("Message Content" in line for line in logs)


def test_collect_warns_when_message_content_is_missing():
    channel = SimpleNamespace(
        name="feedback", type="forum", threads=[], archived_threads=lambda **kw: AsyncList([
            SimpleNamespace(id=90, name="post", history=lambda **kw: AsyncList([message(91, "", minute=1)]))
        ]),
    )  # fmt: skip
    logs = []
    items = asyncio.run(collect(channel, log=logs.append))
    assert [i.id for i in items] == ["export-thread-90"]
    assert any("Message Content" in line for line in logs)


class FakeRole(SimpleNamespace):
    def is_default(self):
        return self.id == GUILD_ID


def test_inventory_lists_roles_channels_and_overwrites():
    everyone = FakeRole(id=GUILD_ID, name="@everyone", position=0, permissions=discord.Permissions(view_channel=True),
                        colour=discord.Colour(0), hoist=False, mentionable=False, managed=False)  # fmt: skip
    staff = FakeRole(id=3, name="Staff", position=2, permissions=discord.Permissions(kick_members=True),
                     colour=discord.Colour(0xE67E22), hoist=True, mentionable=True, managed=False)  # fmt: skip
    deny_view = discord.PermissionOverwrite(view_channel=False)
    category = SimpleNamespace(id=20, name="Staff", position=1, type="category",
                               overwrites={discord.Object(GUILD_ID, type=discord.Role): deny_view,
                                           discord.Object(3, type=discord.Role): discord.PermissionOverwrite(view_channel=True),
                                           discord.Object(77, type=discord.Member): discord.PermissionOverwrite(send_messages=True)})  # fmt: skip
    chan = SimpleNamespace(id=30, name="staff-chat", type="text", position=0, category_id=20, category=category,
                           topic="t", nsfw=False, slowmode_delay=5, permissions_synced=True, overwrites=category.overwrites)  # fmt: skip
    voice = SimpleNamespace(id=31, name="Lobby", type="voice", position=0, category_id=None, category=None,
                            nsfw=False, slowmode_delay=0, permissions_synced=False, overwrites={})  # fmt: skip
    me = SimpleNamespace(id=99, top_role=staff, roles=[staff], guild_permissions=discord.Permissions(manage_roles=True))
    guild = SimpleNamespace(id=GUILD_ID, name="Skyport", owner_id=1, me=me, roles=[everyone, staff], features=["COMMUNITY"],
                            categories=[category], channels=[category, chan, voice])  # fmt: skip

    inv = build_inventory(guild)
    assert [r["name"] for r in inv["roles"]] == ["Staff", "@everyone"]
    assert inv["roles"][0]["color"] == 0xE67E22 and inv["roles"][0]["permission_names"] == ["kick_members"]
    assert inv["roles"][1]["default"] is True
    assert inv["bot"] == {"id": 99, "top_role_position": 2, "permissions": 1 << 28, "permission_names": ["manage_roles"],
                          "role_ids": [3]}
    ows = inv["categories"][0]["overwrites"]
    assert [(o["target_type"], o["target_id"], o["target_name"]) for o in ows] == [
        ("role", 3, "Staff"),
        ("role", GUILD_ID, "@everyone"),
        ("member", 77, None),
    ]
    assert ows[1]["deny_names"] == ["view_channel"]
    assert [c["name"] for c in inv["channels"]] == ["Lobby", "staff-chat"]
    staff_chat = inv["channels"][1]
    assert staff_chat["category"] == "Staff" and staff_chat["slowmode"] == 5 and staff_chat["permissions_synced"]
    assert inv["channels"][0]["topic"] is None
