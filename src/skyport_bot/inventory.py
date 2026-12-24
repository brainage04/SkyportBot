"""A read-only JSON picture of a server's roles, categories, channels and permission overwrites."""

from __future__ import annotations

from typing import Any

import discord

from .feedback import now_iso
from .perms import permission_names

FORMAT = 1


def _target_type(target: Any) -> str:
    if isinstance(target, discord.Object):
        return "role" if target.type is discord.Role else "member"
    return "role" if isinstance(target, discord.Role) else "member"


def overwrites_list(channel: Any, role_names: dict[int, str]) -> list[dict[str, Any]]:
    out = []
    for target, overwrite in channel.overwrites.items():
        allow, deny = overwrite.pair()
        kind = _target_type(target)
        out.append(
            {
                "target_type": kind,
                "target_id": target.id,
                "target_name": role_names.get(target.id) if kind == "role" else getattr(target, "name", None),
                "allow": allow.value,
                "deny": deny.value,
                "allow_names": permission_names(allow.value),
                "deny_names": permission_names(deny.value),
            }
        )
    out.sort(key=lambda o: (o["target_type"] != "role", o["target_id"]))
    return out


def build_inventory(guild: Any) -> dict[str, Any]:
    me = guild.me
    roles = sorted(guild.roles, key=lambda r: r.position, reverse=True)
    role_names = {r.id: r.name for r in roles}
    categories = sorted(guild.categories, key=lambda c: c.position)
    cat_pos = {c.id: c.position for c in categories}
    channels = [c for c in guild.channels if str(c.type) != "category"]
    channels.sort(key=lambda c: (cat_pos.get(c.category_id, -1), c.position))
    return {
        "format": FORMAT,
        "captured_at": now_iso(),
        "guild": {"id": guild.id, "name": guild.name, "owner_id": guild.owner_id, "features": sorted(guild.features)},
        "bot": None
        if me is None
        else {
            "id": me.id,
            "top_role_position": me.top_role.position,
            "permissions": me.guild_permissions.value,
            "permission_names": permission_names(me.guild_permissions.value),
            "role_ids": [r.id for r in me.roles],
        },
        "roles": [
            {
                "id": r.id,
                "name": r.name,
                "position": r.position,
                "permissions": r.permissions.value,
                "permission_names": permission_names(r.permissions.value),
                "color": r.colour.value,
                "hoist": r.hoist,
                "mentionable": r.mentionable,
                "managed": r.managed,
                "default": r.is_default(),
            }
            for r in roles
        ],
        "categories": [
            {"id": c.id, "name": c.name, "position": c.position, "overwrites": overwrites_list(c, role_names)}
            for c in categories
        ],
        "channels": [
            {
                "id": c.id,
                "name": c.name,
                "type": str(c.type),
                "position": c.position,
                "category_id": c.category_id,
                "category": c.category.name if c.category else None,
                "topic": getattr(c, "topic", None),
                "nsfw": getattr(c, "nsfw", None),
                "slowmode": getattr(c, "slowmode_delay", None),
                "permissions_synced": c.permissions_synced,
                "overwrites": overwrites_list(c, role_names),
            }
            for c in channels
        ],
    }
