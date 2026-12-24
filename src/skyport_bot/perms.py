"""Permission bits by name (from discord.py's flag table), the invite URL, and who may mark feedback."""

from __future__ import annotations

from typing import Any, Iterable

import discord

# What the bot needs in a channel for the feedback commands and the export: see the channel, read its history
# (also required to react to a message), and add the confirming reaction. Interaction replies need no permission.
FEEDBACK_PERMISSIONS = discord.Permissions(view_channel=True, read_message_history=True, add_reactions=True)
# What `apply` additionally needs: create and edit roles and permission overwrites, create and edit channels.
APPLY_PERMISSIONS = discord.Permissions(manage_roles=True, manage_channels=True)

# discord.py names these bits differently from Discord's documentation (VIEW_CHANNEL, USE_EXTERNAL_EMOJIS,
# USE_EXTERNAL_STICKERS); discord.py accepts both spellings, and the inventory shows Discord's.
_DISCORD_NAMES = {
    "read_messages": "view_channel",
    "external_emojis": "use_external_emojis",
    "external_stickers": "use_external_stickers",
}


def permission_names(value: int) -> list[str]:
    """Names of the bits set in value, one per bit, as Discord's documentation spells them where discord.py can."""
    return [_DISCORD_NAMES.get(name, name) for name, on in discord.Permissions(value) if on]


def parse_permissions(names: Iterable[str]) -> int:
    value = 0
    for name in names:
        bit = discord.Permissions.VALID_FLAGS.get(name)
        if bit is None:
            raise ValueError(f"unknown permission {name!r}")
        value |= bit
    return value


def invite_url(client_id: int, permissions: int) -> str:
    return (
        f"https://discord.com/oauth2/authorize?client_id={client_id}"
        f"&permissions={permissions}&integration_type=0&scope=bot+applications.commands"
    )


def can_mark(member: Any, owner_id: int | None, feedback_roles: Iterable[str]) -> bool:
    """Owner and administrators always; then the configured roles (by name or id), or Manage Messages if none."""
    perms = member.guild_permissions
    if owner_id is not None and member.id == owner_id or perms.administrator:
        return True
    wanted = set(feedback_roles)
    if not wanted:
        return bool(perms.manage_messages)
    return any(r.name in wanted or str(r.id) in wanted for r in member.roles)
