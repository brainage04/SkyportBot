"""Stateful JSONL bridge driving SkyportBot's real plan/apply/inventory and feedback stores for tear."""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import discord

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from skyport_bot.apply import ApplyError, Executor
from skyport_bot.feedback import (
    BODY_LIMIT,
    DraftStore,
    FeedbackItem,
    FeedbackStore,
    Person,
    SourceMessage,
    issue_body,
    issue_labels,
    issue_title,
    write_jsonl,
)
from skyport_bot.inventory import build_inventory
from skyport_bot.plan import Action, Plan, compute_diff, parse_plan
from skyport_bot.public_text import PublicText

GUILD_ID = 1000
UNKNOWN_MESSAGE_ID = 999999
P = discord.Permissions


def _ow_pairs(overwrites: dict[Any, discord.PermissionOverwrite]) -> dict[tuple[str, int], tuple[int, int]]:
    out: dict[tuple[str, int], tuple[int, int]] = {}
    for target, ow in overwrites.items():
        if isinstance(target, discord.Object):
            kind = "role" if target.type is discord.Role else "member"
        else:
            kind = "role" if isinstance(target, (discord.Role, FakeRole)) else "member"
        allow, deny = ow.pair()
        out[(kind, target.id)] = (allow.value, deny.value)
    return out


def _everyone_last(actions: list[Action]) -> bool:
    indices = [i for i, a in enumerate(actions) if a.op == "edit_role" and a.ref.get("role_id") == GUILD_ID]
    return (not indices) or (indices == [len(actions) - 1])


def _verify_plan_applied(plan: Plan, before_inv: dict[str, Any], after_inv: dict[str, Any]) -> tuple[bool, bool]:
    before_roles_by_name = {r["name"]: r for r in before_inv["roles"]}
    before_cats_by_name = {c["name"]: c for c in before_inv["categories"]}
    before_chans_by_name = {c["name"]: c for c in before_inv["channels"]}
    roles_by_name = {r["name"]: r for r in after_inv["roles"]}
    cats_by_name = {c["name"]: c for c in after_inv["categories"]}
    chans_by_name = {c["name"]: c for c in after_inv["channels"]}

    def resolve_target_key(target: str) -> tuple[str, int] | None:
        if target.startswith("member:"):
            return ("member", int(target.split(":", 1)[1]))
        role = roles_by_name.get(target)
        return ("role", role["id"]) if role is not None else None

    def inv_ow_map(overwrites: list[dict[str, Any]]) -> dict[tuple[str, int], tuple[int, int]]:
        return {(o["target_type"], o["target_id"]): (o["allow"], o["deny"]) for o in overwrites}

    plan_applied = True
    untouched_preserved = True

    for spec in plan.roles:
        role = roles_by_name.get(spec.name)
        if role is None:
            return (False, False)
        for key, wanted in spec.fields.items():
            if role.get(key) != wanted:
                plan_applied = False
        before_role = before_roles_by_name.get(spec.rename_from or spec.name) or before_roles_by_name.get(spec.name)
        if before_role is not None:
            for key in ("color", "hoist", "mentionable", "permissions"):
                if key not in spec.fields and role.get(key) != before_role.get(key):
                    untouched_preserved = False

    for spec in plan.categories:
        cat = cats_by_name.get(spec.name)
        if cat is None:
            return (False, False)
        actual_ow = inv_ow_map(cat["overwrites"])
        specified_targets: set[tuple[str, int]] = set()
        for ow in spec.overwrites or []:
            tkey = resolve_target_key(ow.target)
            if tkey is None:
                return (False, False)
            specified_targets.add(tkey)
            if ow.allow == 0 and ow.deny == 0:
                if tkey in actual_ow:
                    plan_applied = False
            elif actual_ow.get(tkey) != (ow.allow, ow.deny):
                plan_applied = False
        before_cat = before_cats_by_name.get(spec.rename_from or spec.name) or before_cats_by_name.get(spec.name)
        if before_cat is not None:
            before_ow = inv_ow_map(before_cat["overwrites"])
            if spec.overwrites is None:
                if actual_ow != before_ow:
                    untouched_preserved = False
            else:
                if {k: v for k, v in actual_ow.items() if k not in specified_targets} != {
                    k: v for k, v in before_ow.items() if k not in specified_targets
                }:
                    untouched_preserved = False

    for spec in plan.channels:
        ch = chans_by_name.get(spec.name)
        if ch is None:
            return (False, False)
        if ch["type"] != spec.fields["type"]:
            plan_applied = False
        if "category" in spec.fields:
            wanted_cat = spec.fields["category"]
            if wanted_cat is None:
                if ch["category_id"] is not None:
                    plan_applied = False
            else:
                cat = cats_by_name.get(wanted_cat)
                if cat is None or ch["category_id"] != cat["id"]:
                    plan_applied = False
        for key in ("topic", "nsfw", "slowmode"):
            if key in spec.fields and ch.get(key) != spec.fields[key]:
                plan_applied = False
        if spec.fields.get("sync_permissions"):
            cat = next((c for c in after_inv["categories"] if c["id"] == ch["category_id"]), None)
            if cat is None or inv_ow_map(ch["overwrites"]) != inv_ow_map(cat["overwrites"]):
                plan_applied = False
        specified_ch_targets: set[tuple[str, int]] = set()
        if spec.overwrites is not None:
            actual_ow = inv_ow_map(ch["overwrites"])
            for ow in spec.overwrites:
                tkey = resolve_target_key(ow.target)
                if tkey is None:
                    return (False, False)
                specified_ch_targets.add(tkey)
                if ow.allow == 0 and ow.deny == 0:
                    if tkey in actual_ow:
                        plan_applied = False
                elif actual_ow.get(tkey) != (ow.allow, ow.deny):
                    plan_applied = False
        before_ch = before_chans_by_name.get(spec.rename_from or spec.name) or before_chans_by_name.get(spec.name)
        if before_ch is not None:
            if "category" not in spec.fields and ch["category_id"] != before_ch["category_id"]:
                untouched_preserved = False
            for key in ("topic", "nsfw", "slowmode"):
                if key not in spec.fields and ch.get(key) != before_ch.get(key):
                    untouched_preserved = False
            before_ow = inv_ow_map(before_ch["overwrites"])
            actual_ow = inv_ow_map(ch["overwrites"])
            if spec.overwrites is None and not spec.fields.get("sync_permissions"):
                if actual_ow != before_ow:
                    untouched_preserved = False
            elif spec.overwrites is not None:
                if {k: v for k, v in actual_ow.items() if k not in specified_ch_targets} != {
                    k: v for k, v in before_ow.items() if k not in specified_ch_targets
                }:
                    untouched_preserved = False

    mentioned_roles = {s.name for s in plan.roles} | {s.rename_from for s in plan.roles if s.rename_from}
    mentioned_cats = {s.name for s in plan.categories} | {s.rename_from for s in plan.categories if s.rename_from}
    mentioned_chans = {s.name for s in plan.channels} | {s.rename_from for s in plan.channels if s.rename_from}

    after_roles_by_id = {r["id"]: r for r in after_inv["roles"]}
    after_cats_by_id = {c["id"]: c for c in after_inv["categories"]}
    after_chans_by_id = {c["id"]: c for c in after_inv["channels"]}

    for r in before_inv["roles"]:
        if r["name"] not in mentioned_roles:
            after_r = after_roles_by_id.get(r["id"])
            if after_r != r:
                untouched_preserved = False
    for c in before_inv["categories"]:
        if c["name"] not in mentioned_cats:
            after_c = after_cats_by_id.get(c["id"])
            if after_c is None or after_c["name"] != c["name"] or inv_ow_map(after_c["overwrites"]) != inv_ow_map(c["overwrites"]):
                untouched_preserved = False
    for ch in before_inv["channels"]:
        if ch["name"] not in mentioned_chans:
            after_ch = after_chans_by_id.get(ch["id"])
            if after_ch is None:
                untouched_preserved = False
            else:
                for key in ("name", "type", "category_id", "topic", "nsfw", "slowmode"):
                    if after_ch.get(key) != ch.get(key):
                        untouched_preserved = False
                if inv_ow_map(after_ch["overwrites"]) != inv_ow_map(ch["overwrites"]):
                    untouched_preserved = False

    return (plan_applied, untouched_preserved)


class FakeRole(discord.Object):
    def __init__(
        self,
        guild: StatefulGuild,
        rid: int,
        name: str,
        *,
        position: int,
        permissions: discord.Permissions,
        colour: discord.Colour | None = None,
        hoist: bool = False,
        mentionable: bool = False,
        managed: bool = False,
        default: bool = False,
    ):
        super().__init__(id=rid, type=discord.Role)
        self._guild = guild
        self.name = name
        self.position = position
        self.permissions = permissions
        self.colour = colour or discord.Colour(0)
        self.hoist = hoist
        self.mentionable = mentionable
        self.managed = managed
        self._default = default

    def is_default(self) -> bool:
        return self._default

    async def edit(self, **kw: Any) -> None:
        self._guild.tick_fault()
        if "name" in kw:
            self.name = kw["name"]
        if "permissions" in kw:
            self.permissions = kw["permissions"]
        if "colour" in kw:
            self.colour = kw["colour"]
        if "hoist" in kw:
            self.hoist = kw["hoist"]
        if "mentionable" in kw:
            self.mentionable = kw["mentionable"]


class FakeChannel:
    def __init__(
        self,
        guild: StatefulGuild,
        cid: int,
        name: str,
        ctype: discord.ChannelType,
        *,
        position: int = 0,
        category: FakeChannel | None = None,
        topic: str | None = None,
        nsfw: bool = False,
        slowmode_delay: int = 0,
        overwrites: dict[Any, discord.PermissionOverwrite] | None = None,
    ):
        self._guild = guild
        self.id = cid
        self.name = name
        self.type = ctype
        self.position = position
        self.category = category
        self.topic = topic
        self.nsfw = nsfw
        self.slowmode_delay = slowmode_delay
        self.overwrites: dict[Any, discord.PermissionOverwrite] = dict(overwrites or {})

    @property
    def category_id(self) -> int | None:
        return self.category.id if self.category is not None else None

    @property
    def permissions_synced(self) -> bool:
        if self.category is None:
            return False
        return _ow_pairs(self.overwrites) == _ow_pairs(self.category.overwrites)

    async def edit(self, **kw: Any) -> None:
        self._guild.tick_fault()
        if "name" in kw:
            self.name = kw["name"]
        if "category" in kw:
            self.category = kw["category"]
        if "topic" in kw:
            self.topic = kw["topic"]
        if "nsfw" in kw:
            self.nsfw = kw["nsfw"]
        if "slowmode_delay" in kw:
            self.slowmode_delay = kw["slowmode_delay"]
        if "type" in kw:
            self.type = kw["type"]
        if "overwrites" in kw:
            self.overwrites = dict(kw["overwrites"])

    async def set_permissions(self, target: Any, *, overwrite: discord.PermissionOverwrite | None, reason: str = "") -> None:
        self._guild.tick_fault()
        for existing in list(self.overwrites):
            if existing.id == target.id:
                del self.overwrites[existing]
        if overwrite is not None:
            self.overwrites[target] = overwrite


class FakeBotMember:
    def __init__(self, top_role: FakeRole, guild_permissions: discord.Permissions):
        self.id = 99
        self.top_role = top_role
        self.guild_permissions = guild_permissions


class StatefulGuild:
    def __init__(self, *, plant_bug: bool = False):
        self.id = GUILD_ID
        self.name = "Skyport Tear Guild"
        self.owner_id = 1
        self.features = ["COMMUNITY"]
        self.plant_bug = plant_bug
        self._next_id = 500
        self._fail_remaining: int | None = None
        self.mutation_count = 0

        everyone = FakeRole(
            self,
            GUILD_ID,
            "@everyone",
            position=0,
            permissions=P(view_channel=True, send_messages=True),
            default=True,
        )
        member_role = FakeRole(
            self,
            3,
            "Member",
            position=2,
            permissions=P(view_channel=True),
            colour=discord.Colour(0x2ECC71),
        )
        bot_role = FakeRole(
            self,
            5,
            "Skyport Bot",
            position=10,
            permissions=P.all(),
            managed=True,
        )
        self._roles: dict[int, FakeRole] = {r.id: r for r in (everyone, member_role, bot_role)}
        self.me = FakeBotMember(bot_role, P.all())

        general_cat = FakeChannel(
            self,
            20,
            "General",
            discord.ChannelType.category,
            position=0,
            overwrites={everyone: discord.PermissionOverwrite(mention_everyone=False)},
        )
        general_ch = FakeChannel(
            self,
            30,
            "general",
            discord.ChannelType.text,
            position=0,
            category=general_cat,
            topic=None,
            nsfw=False,
            slowmode_delay=0,
            overwrites={everyone: discord.PermissionOverwrite(mention_everyone=False)},
        )
        feedback_ch = FakeChannel(
            self,
            31,
            "feedback",
            discord.ChannelType.text,
            position=1,
            category=None,
            topic="Ideas",
            nsfw=False,
            slowmode_delay=0,
            overwrites={},
        )
        self._channels: dict[int, FakeChannel] = {c.id: c for c in (general_cat, general_ch, feedback_ch)}
        self._members: dict[int, discord.Object] = {77: discord.Object(77, type=discord.Member)}

    def arm_fault(self, action_index: int | None) -> None:
        self._fail_remaining = action_index

    def tick_fault(self) -> None:
        if self._fail_remaining is not None:
            if self._fail_remaining == 0:
                self._fail_remaining = None
                raise discord.DiscordException("injected transient Discord 500")
            self._fail_remaining -= 1
        self.mutation_count += 1

    @property
    def roles(self) -> list[FakeRole]:
        return list(self._roles.values())

    @property
    def categories(self) -> list[FakeChannel]:
        return [c for c in self._channels.values() if c.type is discord.ChannelType.category]

    @property
    def channels(self) -> list[FakeChannel]:
        return list(self._channels.values())

    def get_role(self, rid: int) -> FakeRole | None:
        return self._roles.get(rid)

    def get_channel(self, cid: int) -> FakeChannel | None:
        return self._channels.get(cid)

    def get_member(self, mid: int) -> discord.Object | None:
        return self._members.get(mid)

    async def fetch_member(self, mid: int) -> discord.Object:
        self._members.setdefault(mid, discord.Object(mid, type=discord.Member))
        return self._members[mid]

    def _alloc(self) -> int:
        self._next_id += 1
        return self._next_id

    async def create_role(self, **kw: Any) -> FakeRole:
        self.tick_fault()
        rid = self._alloc()
        role = FakeRole(
            self,
            rid,
            kw["name"],
            position=1,
            permissions=kw.get("permissions", P(0)),
            colour=kw.get("colour", discord.Colour(0)),
            hoist=kw.get("hoist", False),
            mentionable=kw.get("mentionable", False),
        )
        self._roles[rid] = role
        return role

    async def create_category(self, name: str, *, overwrites: dict[Any, discord.PermissionOverwrite] | None = None, reason: str = "") -> FakeChannel:
        self.tick_fault()
        cid = self._alloc()
        cat = FakeChannel(self, cid, name, discord.ChannelType.category, position=len(self.categories), overwrites=overwrites)
        self._channels[cid] = cat
        return cat

    async def _create_chan(self, name: str, ctype: discord.ChannelType, kw: dict[str, Any]) -> FakeChannel:
        self.tick_fault()
        cid = self._alloc()
        ch = FakeChannel(
            self,
            cid,
            name,
            ctype,
            position=len(self._channels),
            category=kw.get("category"),
            topic=kw.get("topic"),
            nsfw=kw.get("nsfw", False),
            slowmode_delay=kw.get("slowmode_delay", 0),
            overwrites=kw.get("overwrites", {}),
        )
        self._channels[cid] = ch
        return ch

    async def create_text_channel(self, name: str, *, news: bool = False, **kw: Any) -> FakeChannel:
        return await self._create_chan(name, discord.ChannelType.news if news else discord.ChannelType.text, kw)

    async def create_forum(self, name: str, **kw: Any) -> FakeChannel:
        return await self._create_chan(name, discord.ChannelType.forum, kw)

    async def create_voice_channel(self, name: str, **kw: Any) -> FakeChannel:
        return await self._create_chan(name, discord.ChannelType.voice, kw)

    async def create_stage_channel(self, name: str, **kw: Any) -> FakeChannel:
        return await self._create_chan(name, discord.ChannelType.stage_voice, kw)


def _plan_for_variant(variant: str) -> dict[str, Any]:
    if variant == "staff-setup":
        return {
            "roles": [
                {"name": "Staff", "color": "#e67e22", "hoist": True, "permissions": ["kick_members", "view_channel"]},
                {"name": "@everyone", "permissions": ["view_channel", "send_messages"]},
            ],
            "categories": [
                {
                    "name": "Staff Room",
                    "overwrites": [
                        {"target": "@everyone", "deny": ["view_channel"]},
                        {"target": "Staff", "allow": ["view_channel", "send_messages"]},
                    ],
                }
            ],
            "channels": [
                {"name": "staff-chat", "category": "Staff Room", "topic": "Ops", "slowmode": 5},
                {"name": "staff-voice", "type": "voice", "category": "Staff Room"},
            ],
        }
    if variant == "sync-general":
        return {
            "roles": [{"name": "Member", "color": "#3498db", "mentionable": True}],
            "categories": [
                {
                    "name": "General",
                    "overwrites": [
                        {"target": "@everyone", "deny": ["mention_everyone"]},
                        {"target": "Member", "allow": ["send_messages"]},
                    ],
                }
            ],
            "channels": [
                {"name": "general", "category": "General", "topic": "Main chat", "slowmode": 10, "sync_permissions": True},
                {"name": "announcements", "type": "announcement", "category": "General", "sync_permissions": True},
            ],
        }
    if variant == "move-and-forum":
        return {
            "categories": [{"name": "Community"}],
            "channels": [
                {"name": "feedback", "category": "Community", "topic": "Feature requests", "nsfw": False, "slowmode": 30},
                {"name": "bugs", "type": "forum", "category": "Community", "topic": "Bug reports"},
                {
                    "name": "lounge",
                    "type": "voice",
                    "category": "",
                    "overwrites": [{"target": "member:77", "allow": ["connect"]}],
                },
            ],
        }
    if variant == "clear-overwrite":
        return {
            "categories": [
                {
                    "name": "General",
                    "overwrites": [{"target": "@everyone", "allow": [], "deny": []}],
                }
            ],
            "channels": [
                {"name": "general", "category": "General", "sync_permissions": True},
                {"name": "feedback", "category": "", "slowmode": 0},
            ],
        }
    if variant == "helper-and-restrict":
        return {
            "roles": [
                {"name": "Helper", "color": "#1abc9c", "permissions": ["manage_messages"]},
                {"name": "@everyone", "permissions": ["view_channel"]},
            ],
            "categories": [
                {
                    "name": "Help Desk",
                    "overwrites": [
                        {"target": "@everyone", "deny": ["create_private_threads"]},
                        {"target": "Helper", "allow": ["view_channel", "manage_messages"]},
                    ],
                }
            ],
            "channels": [
                {"name": "help-chat", "category": "Help Desk", "topic": "Ask here", "slowmode": 0, "sync_permissions": True}
            ],
        }
    raise ValueError(f"unknown variant: {variant}")


class LayoutBridge:
    def __init__(self, plant_bug: bool):
        self.plant_bug = plant_bug
        self.guild = StatefulGuild(plant_bug=plant_bug)
        self.seen_role_ids: set[int] = {r.id for r in self.guild.roles}
        self.seen_cat_ids: set[int] = {c.id for c in self.guild.categories}
        self.seen_chan_ids: set[int] = {c.id for c in self.guild.channels if c.type is not discord.ChannelType.category}

    def _snapshot(self, extra: dict[str, Any]) -> dict[str, Any]:
        inv = build_inventory(self.guild)
        role_ids = {r["id"] for r in inv["roles"]}
        cat_ids = {c["id"] for c in inv["categories"]}
        chan_ids = {c["id"] for c in inv["channels"]}
        no_deletions = (
            self.seen_role_ids.issubset(role_ids)
            and self.seen_cat_ids.issubset(cat_ids)
            and self.seen_chan_ids.issubset(chan_ids)
        )
        self.seen_role_ids |= role_ids
        self.seen_cat_ids |= cat_ids
        self.seen_chan_ids |= chan_ids
        return {
            "noDeletions": no_deletions,
            "roleCount": len(role_ids),
            "categoryCount": len(cat_ids),
            "channelCount": len(chan_ids),
            **extra,
        }

    async def handle(self, action: dict[str, Any]) -> dict[str, Any]:
        op = action["op"]
        if op == "status":
            return self._snapshot(
                {
                    "errors": [],
                    "remainingActions": 0,
                    "everyoneLast": True,
                    "recovered": True,
                    "planApplied": True,
                    "untouchedPreserved": True,
                }
            )

        if op == "drift":
            kind = action["kind"]
            general = self.guild.get_channel(30)
            cat = self.guild.get_channel(20)
            member = self.guild.get_role(3)
            if kind == "topic" and general:
                general.topic = "Manual edit"
            elif kind == "slowmode" and general:
                general.slowmode_delay = 15
            elif kind == "overwrite" and cat and member:
                cat.overwrites[member] = discord.PermissionOverwrite(add_reactions=False)
            elif kind == "roleColor" and member:
                member.colour = discord.Colour(0xABCDEF)
            return self._snapshot(
                {
                    "errors": [],
                    "remainingActions": 0,
                    "everyoneLast": True,
                    "recovered": True,
                    "planApplied": True,
                    "untouchedPreserved": True,
                }
            )

        if op == "applyPlan":
            raw = _plan_for_variant(action["variant"])
            plan = parse_plan(raw)
            before_inv = build_inventory(self.guild)
            diff = compute_diff(plan, before_inv)
            everyone_last = _everyone_last(diff.actions)
            recovered = True
            if not diff.errors:
                try:
                    await Executor(self.guild, log=lambda _s: None).run(diff.actions)
                except ApplyError:
                    recovered = False
                if self.plant_bug and self.guild.get_channel(30):
                    self.guild.get_channel(30).slowmode_delay = 99
            after_inv = build_inventory(self.guild)
            after = compute_diff(plan, after_inv)
            plan_applied, untouched_preserved = _verify_plan_applied(plan, before_inv, after_inv)
            return self._snapshot(
                {
                    "errors": diff.errors + after.errors,
                    "remainingActions": len(after.actions),
                    "remainingDescriptions": [a.describe() for a in after.actions],
                    "everyoneLast": everyone_last,
                    "recovered": recovered,
                    "planApplied": plan_applied,
                    "untouchedPreserved": untouched_preserved,
                }
            )

        if op == "partialApply":
            raw = _plan_for_variant(action["variant"])
            plan = parse_plan(raw)
            before_inv = build_inventory(self.guild)
            diff = compute_diff(plan, before_inv)
            everyone_last = _everyone_last(diff.actions)
            if diff.errors:
                return self._snapshot(
                    {
                        "errors": diff.errors,
                        "remainingActions": 0,
                        "everyoneLast": everyone_last,
                        "recovered": False,
                        "planApplied": False,
                        "untouchedPreserved": True,
                    }
                )
            recovered = True
            if diff.actions:
                fail_at = action["failIndex"] % len(diff.actions)
                mutations_before = self.guild.mutation_count
                self.guild.arm_fault(fail_at)
                try:
                    await Executor(self.guild, log=lambda _s: None).run(diff.actions)
                except ApplyError as err:
                    if err.done != fail_at or (self.guild.mutation_count - mutations_before) != fail_at:
                        recovered = False
                else:
                    recovered = False
                finally:
                    self.guild.arm_fault(None)
                retry_diff = compute_diff(plan, build_inventory(self.guild))
                everyone_last = everyone_last and _everyone_last(retry_diff.actions)
                if retry_diff.errors:
                    return self._snapshot(
                        {
                            "errors": retry_diff.errors,
                            "remainingActions": len(retry_diff.actions),
                            "everyoneLast": everyone_last,
                            "recovered": False,
                            "planApplied": False,
                            "untouchedPreserved": True,
                        }
                    )
                try:
                    await Executor(self.guild, log=lambda _s: None).run(retry_diff.actions)
                except ApplyError:
                    recovered = False
            if self.plant_bug and self.guild.get_channel(30):
                self.guild.get_channel(30).slowmode_delay = 99
            after_inv = build_inventory(self.guild)
            after = compute_diff(plan, after_inv)
            plan_applied, untouched_preserved = _verify_plan_applied(plan, before_inv, after_inv)
            return self._snapshot(
                {
                    "errors": after.errors,
                    "remainingActions": len(after.actions),
                    "remainingDescriptions": [a.describe() for a in after.actions],
                    "everyoneLast": everyone_last,
                    "recovered": recovered,
                    "planApplied": plan_applied,
                    "untouchedPreserved": untouched_preserved,
                }
            )

        raise ValueError(f"unknown op: {op}")


class FeedbackBridge:
    def __init__(self, plant_bug: bool, data_dir: str | None):
        self.plant_bug = plant_bug
        if data_dir:
            Path(data_dir).mkdir(parents=True, exist_ok=True)
            self.tmpdir = tempfile.TemporaryDirectory(dir=data_dir, prefix="skyport-tear-fb-")
        else:
            self.tmpdir = tempfile.TemporaryDirectory(prefix="skyport-tear-fb-")
        base = Path(self.tmpdir.name)
        self.fb_path = base / "feedback.jsonl"
        self.draft_path = base / "drafts.json"
        self.store_a = FeedbackStore(self.fb_path)
        self.store_b = FeedbackStore(self.fb_path)
        self.drafts = DraftStore(self.draft_path)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.model_items: dict[str, dict[str, Any]] = {}
        self.model_drafts: dict[str, list[int]] = {}

    def close(self) -> None:
        self.pool.shutdown(wait=True)
        if self.tmpdir is not None:
            self.tmpdir.cleanup()

    def _msg(self, mid: int, minute: int, content: str) -> SourceMessage:
        return SourceMessage(
            message_id=mid,
            channel_id=50,
            channel_name="feedback",
            guild_id=GUILD_ID,
            author=Person(id=7, name="player", display_name="Player"),
            created_at=f"2026-11-01T12:{minute % 60:02d}:00Z",
            edited_at=None,
            link=f"https://discord.com/channels/{GUILD_ID}/50/{mid}",
            content=content,
            clean_content=content,
        )

    def _snapshot(self) -> dict[str, Any]:
        reloaded_fb = FeedbackStore(self.fb_path)
        reloaded_drafts = DraftStore(self.draft_path)
        items = reloaded_fb.items
        disk_ids = {i.id for i in items}
        model_ids = set(self.model_items)
        github_match = all(
            (i.github["number"] if i.github else None) == self.model_items[i.id]["github"]
            for i in items
            if i.id in self.model_items
        )
        pending_ids = {i.id for i in reloaded_fb.pending_github()}
        expected_pending = {k for k, v in self.model_items.items() if v["github"] is None}
        find_match = all(
            (found := reloaded_fb.find_message(v["message_id"])) is not None and found.id == item_id
            for item_id, v in self.model_items.items()
        ) and (reloaded_fb.find_message(UNKNOWN_MESSAGE_ID) is None)

        body_ok = True
        names = PublicText(reloaded_fb.path.parent)
        names.remember_members([])
        for item in items:
            public = names.replacer(item, items)
            body = issue_body(item, public)
            title = issue_title(item, public)
            labels = issue_labels(item)
            if len(body) > BODY_LIMIT or "@everyone" in body or "@everyone" in title or "#123" in body or "#123" in title:
                body_ok = False
            if "needs-triage" not in labels:
                body_ok = False

        all_draft_keys = set(self.model_drafts) | set(reloaded_drafts.drafts)
        draft_sorted = True
        draft_match = set(reloaded_drafts.drafts) == set(self.model_drafts)
        for k in all_draft_keys:
            actual = reloaded_drafts.get(k)
            keys = [(m.created_at, m.message_id or 0) for m in actual]
            if keys != sorted(keys):
                draft_sorted = False
            expected_mids = self.model_drafts.get(k, [])
            if sorted(m.message_id or 0 for m in actual) != sorted(expected_mids):
                draft_match = False

        return {
            "idsMatch": disk_ids == model_ids,
            "githubMatch": github_match,
            "pendingMatch": pending_ids == expected_pending,
            "findMatch": find_match,
            "bodySafe": body_ok,
            "draftSorted": draft_sorted,
            "draftMatch": draft_match,
            "itemCount": len(items),
        }

    def _run_feedback_op(self, action: dict[str, Any]) -> dict[str, Any]:
        op = action["op"]
        store = self.store_a if action.get("writer") == "a" else self.store_b
        if op == "addItem":
            item_id = action["itemId"]
            mid = action["messageId"]
            content = (
                ("Ping @everyone and #123 " + ("x" * (BODY_LIMIT + 200)))
                if action.get("oversized")
                else f"Ping @everyone and #123 msg {mid}"
            )
            item = FeedbackItem(
                id=item_id,
                source="marked",
                marked_by=Person(id=2, name="mod", display_name="Mod"),
                marked_at="2026-11-01T12:00:00Z",
                title=f"Check @everyone issue #123 ({mid})",
                messages=[self._msg(mid, action["minute"], content)],
                note=action.get("note", ""),
                kind=action.get("kind"),
            )
            try:
                store.add(item)
                return {"kind": "addItem", "itemId": item_id, "messageId": mid, "ok": True, "duplicateRejected": False}
            except ValueError:
                return {"kind": "addItem", "itemId": item_id, "messageId": mid, "ok": False, "duplicateRejected": True}

        if op == "setGithub":
            item_id = action["itemId"]
            issue_num = action["issue"]
            store.set_github(item_id, {"number": issue_num, "url": f"https://github.com/x/y/issues/{issue_num}"})
            return {"kind": "setGithub", "itemId": item_id, "issue": issue_num, "ok": True}

        raise ValueError(f"unsupported concurrent feedback op: {op}")

    def _run_draft_op(self, action: dict[str, Any]) -> dict[str, Any]:
        op = action["op"]
        if op == "status":
            return {"kind": "status", "ok": True}
        if op == "addDraft":
            key = DraftStore.key(GUILD_ID, action["userId"])
            mid = action["messageId"]
            self.drafts.add(key, self._msg(mid, action["minute"], f"draft {mid}"))
            self.model_drafts.setdefault(key, []).append(mid)
            return {"kind": "addDraft", "ok": True}
        if op == "popDraft":
            key = DraftStore.key(GUILD_ID, action["userId"])
            popped = self.drafts.pop(key)
            expected = self.model_drafts.pop(key, [])
            return {"kind": "popDraft", "ok": True, "popCount": len(popped), "expectedPopCount": len(expected)}
        if op == "reload":
            self.drafts = DraftStore(self.draft_path)
            return {"kind": "reload", "ok": True}
        raise ValueError(f"unknown draft op: {op}")

    def handle_batch(self, actions: list[dict[str, Any]]) -> dict[str, Any]:
        pre_items = {k: dict(v) for k, v in self.model_items.items()}
        concurrent_indices = [i for i, a in enumerate(actions) if a["op"] in ("addItem", "setGithub")]
        replies: list[dict[str, Any] | None] = [None] * len(actions)

        if len(concurrent_indices) >= 2:
            futures = [(idx, self.pool.submit(self._run_feedback_op, actions[idx])) for idx in concurrent_indices]
            for idx, fut in futures:
                replies[idx] = fut.result()
        elif len(concurrent_indices) == 1:
            idx = concurrent_indices[0]
            replies[idx] = self._run_feedback_op(actions[idx])

        for idx, action in enumerate(actions):
            if replies[idx] is None:
                replies[idx] = self._run_draft_op(action)

        # Reconcile reference model with concurrent FeedbackStore outcomes.
        add_by_id: dict[str, list[dict[str, Any]]] = {}
        for idx in concurrent_indices:
            rep = replies[idx]
            assert rep is not None
            if rep["kind"] == "addItem":
                add_by_id.setdefault(rep["itemId"], []).append(rep)

        for item_id, group in add_by_id.items():
            existed_before = item_id in pre_items
            if existed_before:
                for rep in group:
                    rep["existed"] = True
            elif len(group) == 1:
                group[0]["existed"] = False
                if group[0]["ok"]:
                    self.model_items[item_id] = {"message_id": group[0]["messageId"], "github": None}
            else:
                winners = [r for r in group if r["ok"]]
                if len(winners) == 1:
                    self.model_items[item_id] = {"message_id": winners[0]["messageId"], "github": None}
                    for rep in group:
                        rep["existed"] = not rep["ok"]
                else:
                    for rep in group:
                        rep["existed"] = False

        # For setGithub on items present before or added in the same concurrent batch, sync with disk-valid ordering.
        disk_by_id = {i.id: i for i in FeedbackStore(self.fb_path).items}
        for idx in concurrent_indices:
            rep = replies[idx]
            assert rep is not None
            if rep["kind"] == "setGithub":
                item_id = rep["itemId"]
                if item_id in self.model_items:
                    # If addItem + setGithub ran concurrently on a new item, setGithub may have run before or after addItem.
                    if item_id in pre_items:
                        self.model_items[item_id]["github"] = rep["issue"]
                    else:
                        disk_item = disk_by_id.get(item_id)
                        disk_gh = disk_item.github["number"] if (disk_item and disk_item.github) else None
                        if disk_gh in (None, rep["issue"]):
                            self.model_items[item_id]["github"] = disk_gh
                        else:
                            self.model_items[item_id]["github"] = rep["issue"]

        if self.plant_bug and len(self.model_items) >= 2:
            added = [
                rep["itemId"]
                for idx in concurrent_indices
                if (rep := replies[idx]) is not None and rep["kind"] == "addItem" and rep["ok"]
            ]
            if added:
                victim = added[-1]
                write_jsonl(self.fb_path, [i for i in FeedbackStore(self.fb_path).items if i.id != victim])

        return {"replies": replies, "snapshot": self._snapshot()}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=["layout", "feedback"], required=True)
    parser.add_argument("--plant", action="store_true")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args()

    if args.suite == "layout":
        bridge = LayoutBridge(plant_bug=args.plant)
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            actions = json.loads(line)
            snap = None
            for act in actions:
                snap = await bridge.handle(act)
            sys.stdout.write(json.dumps({"snapshot": snap}) + "\n")
            sys.stdout.flush()
    else:
        bridge = FeedbackBridge(plant_bug=args.plant, data_dir=args.data_dir)
        try:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                actions = json.loads(line)
                out = bridge.handle_batch(actions)
                sys.stdout.write(json.dumps(out) + "\n")
                sys.stdout.flush()
        finally:
            bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
