import re
import tomllib
from pathlib import Path

import discord
import pytest
from fakes import GUILD_ID, inventory

from skyport_bot.plan import PlanError, compute_diff, load_plan, parse_plan

P = discord.Permissions
ROOT = Path(__file__).resolve().parent.parent


def plan(text: str):
    return parse_plan(tomllib.loads(text))


def ops(diff):
    return [(a.op, a.label) for a in diff.actions]


@pytest.mark.parametrize(
    "text, message",
    [
        ("[[roles]]\nname = 'A'\ncolour = '#ffffff'\n", "unknown keys"),
        ("[[roles]]\nname = 'A'\npermissions = ['fly']\n", "unknown permission 'fly'"),
        ("[[roles]]\nname = 'A'\ncolor = 'red'\n", "color must be"),
        ("[[channels]]\nname = 'Rules'\n", "lower case"),
        ("[[channels]]\nname = 'a b'\n", "lower case"),
        ("[[channels]]\nname = 'lobby'\ntype = 'voice'\ntopic = 'x'\n", "topic"),
        ("[[channels]]\nname = 'x'\ntype = 'thread'\n", "type must be"),
        ("[[channels]]\nname = 'x'\nslowmode = 99999\n", "slowmode"),
        ("[[channels]]\nname = 'x'\nsync_permissions = true\n[[channels.overwrites]]\ntarget = 'A'\n", "exclude"),
        ("[[channels]]\nname = 'x'\n[[channels.overwrites]]\ntarget = 'A'\nallow = ['view_channel']\n"
         "deny = ['view_channel']\n", "both allows and denies"),
        ("[[categories]]\nname = 'X'\n[[categories.overwrites]]\ntarget = 'A'\n[[categories.overwrites]]\n"
         "target = 'A'\n", "listed twice"),
        ("[server]\nname = 'x'\n", "top-level"),
    ],
)  # fmt: skip
def test_plan_rejects_mistakes(text, message):
    with pytest.raises(PlanError, match=message):
        plan(text)


def test_slowmode_accepts_six_hours_and_rejects_one_second_more():
    accepted = plan("[[channels]]\nname = 'x'\nslowmode = 21600\n")
    assert accepted.channels[0].fields["slowmode"] == 21600
    with pytest.raises(PlanError, match=re.escape("slowmode is seconds, 0 to 21600")):
        plan("[[channels]]\nname = 'x'\nslowmode = 21601\n")


def test_matching_plan_changes_nothing():
    p = plan(
        """
        [[roles]]
        name = "Member"
        color = "#2ecc71"
        permissions = ["view_channel"]
        [[categories]]
        name = "General"
        [[categories.overwrites]]
        target = "@everyone"
        deny = ["mention_everyone"]
        [[channels]]
        name = "general"
        category = "General"
        sync_permissions = true
        """
    )
    d = compute_diff(p, inventory())
    assert d.actions == [] and d.errors == [] and d.warnings == []


def test_roles_create_and_edit_only_listed_fields():
    p = plan(
        """
        [[roles]]
        name = "Staff"
        color = "#e67e22"
        hoist = true
        permissions = ["kick_members", "manage_messages"]
        [[roles]]
        name = "Players"
        rename_from = "Member"
        mentionable = true
        [[roles]]
        name = "@everyone"
        permissions = ["view_channel", "send_messages", "read_message_history"]
        """
    )
    d = compute_diff(p, inventory())
    assert d.errors == []
    assert ops(d) == [("create_role", "Staff"), ("edit_role", "Member"), ("edit_role", "@everyone")]
    create, rename, everyone = d.actions
    assert create.fields == {"name": "Staff", "color": 0xE67E22, "hoist": True,
                             "permissions": P(kick_members=True, manage_messages=True).value}  # fmt: skip
    assert rename.fields == {"mentionable": True, "name": "Players"}
    assert rename.before == {"mentionable": False, "name": "Member"}
    assert everyone.fields == {"permissions": P(view_channel=True, send_messages=True, read_message_history=True).value}
    assert everyone.describe() == "edit role @everyone: permissions +read_message_history"
    assert "create role Staff: name 'Staff'; color #e67e22; hoist yes; permissions [" in create.describe()


def test_managed_role_and_hierarchy_are_errors():
    d = compute_diff(plan("[[roles]]\nname = 'Skyport Bot'\nhoist = true\n"), inventory())
    assert any("integration" in e for e in d.errors)
    low_bot = inventory(bot_permissions=P(manage_roles=True).value, bot_top=1)
    d = compute_diff(plan("[[roles]]\nname = 'Member'\nhoist = true\n"), low_bot)
    assert any("not below the bot's highest role" in e for e in d.errors)


def test_bot_missing_permissions_are_errors():
    weak = inventory(bot_permissions=P(view_channel=True).value)
    d = compute_diff(plan("[[roles]]\nname = 'Staff'\npermissions = ['ban_members']\n"), weak)
    assert any("lacks manage_roles" in e for e in d.errors)
    assert any("grant or deny permissions it has itself" in e and "ban_members" in e for e in d.errors)
    d = compute_diff(plan("[[channels]]\nname = 'new-one'\n"), weak)
    assert any("lacks manage_channels" in e for e in d.errors)


def test_hidden_channels_need_an_overwrite_for_a_role_the_bot_holds():
    def hidden_inventory(permissions=None):
        perms = P(manage_roles=True, manage_channels=True, view_channel=True).value
        inv = inventory(bot_permissions=perms if permissions is None else permissions)
        inv["roles"].append(dict(inv["roles"][1], id=4, name="Staff"))
        return inv

    inv = hidden_inventory()
    inv["bot"]["role_ids"] = [3]
    hidden = """
        [[categories]]
        name = "Staff Room"
        [[categories.overwrites]]
        target = "@everyone"
        deny = ["view_channel"]
        [[categories.overwrites]]
        target = "Staff"
        allow = ["view_channel"]
        [[channels]]
        name = "staff-only"
        [[channels.overwrites]]
        target = "@everyone"
        deny = ["view_channel"]
        [[channels.overwrites]]
        target = "Staff"
        allow = ["view_channel"]
        """
    d = compute_diff(plan(hidden), inv)
    assert any("Staff Room" in e and "view_channel" in e for e in d.errors)
    assert any("#staff-only" in e and "view_channel" in e for e in d.errors)

    assert compute_diff(plan(hidden.replace('target = "Staff"', 'target = "Member"')), inv).errors == []
    assert compute_diff(plan(hidden.replace('target = "Staff"', 'target = "member:99"')), inv).errors == []

    admin = hidden_inventory(P.all().value)
    admin["bot"]["role_ids"] = [3]
    assert compute_diff(plan(hidden), admin).errors == []


def test_old_inventory_without_bot_roles_warns_about_hidden_channels():
    inv = inventory(bot_permissions=P(manage_roles=True, manage_channels=True, view_channel=True).value)
    hidden = """
        [[categories]]
        name = "Staff Room"
        [[categories.overwrites]]
        target = "@everyone"
        deny = ["view_channel"]
        [[categories.overwrites]]
        target = "Member"
        allow = ["view_channel"]
        """
    d = compute_diff(plan(hidden), inv)
    assert d.errors == []
    assert any("no bot roles" in w for w in d.warnings)


def test_announcement_and_forum_need_community():
    inv = inventory()
    inv["guild"]["features"] = []
    d = compute_diff(plan("[[channels]]\nname = 'news'\ntype = 'announcement'\n[[channels]]\nname = 'bugs'\ntype = 'forum'\n"), inv)
    assert [e.split(":")[0] for e in d.errors] == ["#news", "#bugs"]
    inv["guild"]["features"] = ["COMMUNITY"]
    assert compute_diff(plan("[[channels]]\nname = 'news'\ntype = 'announcement'\n"), inv).errors == []


def test_new_category_and_channels_get_overwrites_at_creation():
    p = plan(
        """
        [[roles]]
        name = "Staff"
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
        topic = "Staff only"
        [[channels]]
        name = "staff-voice"
        type = "voice"
        category = "Staff Room"
        [[channels.overwrites]]
        target = "Staff"
        allow = ["view_channel", "connect"]
        """
    )
    d = compute_diff(p, inventory())
    assert d.errors == []
    assert ops(d) == [
        ("create_role", "Staff"),
        ("create_category", "Staff Room"),
        ("create_channel", "#staff-chat"),
        ("create_channel", "staff-voice"),
    ]
    cat, chat, voice = d.actions[1:]
    everyone_deny = {"target": {"role_id": GUILD_ID, "name": "@everyone"}, "allow": 0, "deny": P(view_channel=True).value}
    staff_allow = {"target": {"new_role": "Staff", "name": "Staff"}, "allow": P(view_channel=True).value, "deny": 0}
    assert cat.fields["overwrites"] == [everyone_deny, staff_allow]
    assert chat.fields["category"] == {"new_category": "Staff Room", "name": "Staff Room"}
    assert chat.fields["overwrites"] == [everyone_deny, staff_allow]  # synced with the new category
    assert chat.fields["synced_with"] == "Staff Room" and chat.fields["topic"] == "Staff only"
    assert voice.fields["overwrites"] == [
        {"target": {"new_role": "Staff", "name": "Staff"}, "allow": P(view_channel=True, connect=True).value, "deny": 0}
    ]
    assert "synced_with" not in voice.fields


def test_existing_channel_move_rename_and_overwrites():
    p = plan(
        """
        [[channels]]
        name = "suggestions"
        rename_from = "feedback"
        category = "General"
        topic = "Ideas and bugs"
        slowmode = 30
        [[channels.overwrites]]
        target = "Member"
        allow = ["send_messages"]
        [[channels.overwrites]]
        target = "@everyone"
        """
    )
    d = compute_diff(p, inventory())
    assert d.errors == []
    assert ops(d) == [("edit_channel", "#feedback"), ("set_overwrite", "#suggestions for Member")]
    edit, ow = d.actions
    assert edit.fields == {"topic": "Ideas and bugs", "slowmode": 30, "name": "suggestions",
                           "category": {"category_id": 20, "name": "General"}}  # fmt: skip
    assert edit.before["category"] is None
    assert ow.fields == {"allow": P(send_messages=True).value, "deny": 0}
    assert ow.describe() == "set overwrite on #suggestions for Member: allow +send_messages; deny "


def test_overwrite_removed_when_listed_empty():
    p = plan("[[channels]]\nname = 'general'\n[[channels.overwrites]]\ntarget = '@everyone'\n")
    d = compute_diff(p, inventory())
    assert ops(d) == [("delete_overwrite", "#general for @everyone")]


def test_category_overwrite_change_resyncs_listed_channels_and_warns_for_others():
    base = """
        [[categories]]
        name = "General"
        [[categories.overwrites]]
        target = "Member"
        allow = ["attach_files"]
        """
    d = compute_diff(plan(base), inventory())
    assert ops(d) == [("set_overwrite", "category General for Member")]
    assert any("#general is synced" in w for w in d.warnings)

    d = compute_diff(plan(base + "[[channels]]\nname = 'general'\nsync_permissions = true\n"), inventory())
    assert d.warnings == []
    assert ops(d) == [("set_overwrite", "category General for Member"), ("edit_channel", "#general")]
    sync = d.actions[1]
    assert sync.fields["synced_with"] == "General"
    assert {e["target"]["name"] for e in sync.fields["overwrites"]} == {"@everyone", "Member"}


def test_unknown_targets_categories_and_ambiguous_names_are_errors():
    inv = inventory()
    inv["channels"].append(dict(inv["channels"][1], id=32, category_id=20, category="General"))
    inv["channels"].append(dict(inv["channels"][1], id=33, category_id=21, category="Other"))
    d = compute_diff(plan("[[channels]]\nname = 'feedback'\ntopic = 'x'\n"), inv)
    assert any("3 channels have this name" in e for e in d.errors)
    d = compute_diff(plan("[[channels]]\nname = 'feedback'\ncategory = 'General'\ntopic = 'x'\n"), inv)
    assert d.errors == [] and d.actions[0].ref["channel_id"] == 32  # the one in the named category
    d = compute_diff(plan("[[channels]]\nname = 'x'\ncategory = 'Nope'\n"), inv)
    assert any("category 'Nope'" in e for e in d.errors)
    d = compute_diff(plan("[[channels]]\nname = 'x'\n[[channels.overwrites]]\ntarget = 'Ghost'\nallow = ['view_channel']\n"), inv)
    assert any("'Ghost' is not a role" in e for e in d.errors)


def test_proposal_plan_applies_cleanly_to_an_empty_server():
    """plans/proposal.toml parses and has no errors against a fresh server (only @everyone, #general)."""
    inv = inventory()
    inv["roles"] = [r for r in inv["roles"] if r["default"] or r["managed"]]
    d = compute_diff(load_plan(ROOT / "plans" / "proposal.toml"), inv)
    assert d.errors == []
    edits = [a.label for a in d.actions if not a.op.startswith("create")]
    assert edits == ["#general", "#feedback", "@everyone"], ops(d)
    assert d.actions[-1].label == "@everyone"
    feedback = next(a for a in d.actions if a.label == "#feedback")
    assert feedback.fields["category"] == {"new_category": "Feedback", "name": "Feedback"}
    assert feedback.fields["slowmode"] == 30
