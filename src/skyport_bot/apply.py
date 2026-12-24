"""Carries out a diff's actions on a live guild through discord.py, in order, stopping at the first failure."""

from __future__ import annotations

from typing import Any, Callable

import discord

from .plan import Action

REASON = "SkyportBot layout plan"


class ApplyError(Exception):
    def __init__(self, done: int, action: Action, cause: Exception):
        super().__init__(f"action {done + 1} failed ({action.describe()}): {cause}")
        self.done = done
        self.action = action


class Executor:
    def __init__(self, guild: Any, log: Callable[[str], None] = print, reason: str = REASON):
        self.guild = guild
        self.log = log
        self.reason = reason
        self.new_roles: dict[str, Any] = {}
        self.new_categories: dict[str, Any] = {}

    def _role(self, ref: dict[str, Any]) -> Any:
        role = self.guild.get_role(ref["role_id"]) if "role_id" in ref else self.new_roles.get(ref["new_role"])
        if role is None:
            raise LookupError(f"role {ref['name']!r} not found")
        return role

    async def _target(self, ref: dict[str, Any]) -> Any:
        if "member_id" in ref:
            return self.guild.get_member(ref["member_id"]) or await self.guild.fetch_member(ref["member_id"])
        return self._role(ref)

    def _category(self, ref: dict[str, Any] | None) -> Any:
        if ref is None:
            return None
        cat = self.guild.get_channel(ref["category_id"]) if "category_id" in ref else self.new_categories.get(
            ref["new_category"]
        )
        if cat is None:
            raise LookupError(f"category {ref['name']!r} not found")
        return cat

    def _container(self, ref: dict[str, Any]) -> Any:
        cid = ref.get("channel_id", ref.get("category_id"))
        channel = self.guild.get_channel(cid)
        if channel is None:
            raise LookupError(f"channel {ref['name']!r} ({cid}) not found")
        return channel

    async def _overwrites(self, entries: list[dict[str, Any]]) -> dict[Any, discord.PermissionOverwrite]:
        return {
            await self._target(e["target"]): discord.PermissionOverwrite.from_pair(
                discord.Permissions(e["allow"]), discord.Permissions(e["deny"])
            )
            for e in entries
        }

    @staticmethod
    def _role_kwargs(fields: dict[str, Any]) -> dict[str, Any]:
        kw: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "permissions":
                kw["permissions"] = discord.Permissions(value)
            elif key == "color":
                kw["colour"] = discord.Colour(value)
            else:
                kw[key] = value
        return kw

    async def run(self, actions: list[Action]) -> int:
        for n, action in enumerate(actions):
            self.log(f"[{n + 1}/{len(actions)}] {action.describe()}")
            try:
                await self._one(action)
            except Exception as e:  # noqa: BLE001 - every failure stops the run with its position
                raise ApplyError(n, action, e) from e
        return len(actions)

    async def _one(self, a: Action) -> None:
        f = a.fields
        r = self.reason
        if a.op == "create_role":
            self.new_roles[a.ref["new_role"]] = await self.guild.create_role(**self._role_kwargs(f), reason=r)
        elif a.op == "edit_role":
            await self._role(a.ref).edit(**self._role_kwargs(f), reason=r)
        elif a.op == "create_category":
            overwrites = await self._overwrites(f.get("overwrites", []))
            self.new_categories[a.ref["new_category"]] = await self.guild.create_category(
                f["name"], overwrites=overwrites, reason=r
            )
        elif a.op == "edit_category":
            await self._container(a.ref).edit(name=f["name"], reason=r)
        elif a.op == "create_channel":
            await self._create_channel(f)
        elif a.op == "edit_channel":
            kw: dict[str, Any] = {}
            for key, value in f.items():
                if key == "category":
                    kw["category"] = self._category(value)
                elif key == "slowmode":
                    kw["slowmode_delay"] = value
                elif key == "type":
                    kw["type"] = discord.ChannelType[value]
                elif key == "overwrites":
                    kw["overwrites"] = await self._overwrites(value)
                elif key != "synced_with":
                    kw[key] = value
            await self._container(a.ref).edit(**kw, reason=r)
        elif a.op == "set_overwrite":
            overwrite = discord.PermissionOverwrite.from_pair(discord.Permissions(f["allow"]), discord.Permissions(f["deny"]))
            await self._container(a.ref).set_permissions(await self._target(a.ref["target"]), overwrite=overwrite, reason=r)
        elif a.op == "delete_overwrite":
            await self._container(a.ref).set_permissions(await self._target(a.ref["target"]), overwrite=None, reason=r)
        else:
            raise ValueError(f"unknown action {a.op}")

    async def _create_channel(self, f: dict[str, Any]) -> None:
        kw: dict[str, Any] = {"category": self._category(f.get("category")), "reason": self.reason}
        if "overwrites" in f:
            kw["overwrites"] = await self._overwrites(f["overwrites"])
        if "nsfw" in f:
            kw["nsfw"] = f["nsfw"]
        if f["type"] in ("text", "news", "forum"):
            if "topic" in f:
                kw["topic"] = f["topic"]
            if "slowmode" in f:
                kw["slowmode_delay"] = f["slowmode"]
        if f["type"] == "text":
            await self.guild.create_text_channel(f["name"], **kw)
        elif f["type"] == "news":
            await self.guild.create_text_channel(f["name"], news=True, **kw)
        elif f["type"] == "forum":
            await self.guild.create_forum(f["name"], **kw)
        elif f["type"] == "voice":
            await self.guild.create_voice_channel(f["name"], **kw)
        elif f["type"] == "stage_voice":
            await self.guild.create_stage_channel(f["name"], **kw)
        else:
            raise ValueError(f"cannot create a {f['type']} channel")
