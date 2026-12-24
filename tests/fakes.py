"""Stand-ins for discord.py objects: only the attributes the code under test reads."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import discord

GUILD_ID = 1000


def user(uid: int, name: str, display: str | None = None, bot: bool = False):
    return SimpleNamespace(id=uid, name=name, display_name=display or name, bot=bot)


def attachment(name: str = "shot.png", size: int = 2048):
    return SimpleNamespace(
        filename=name, url=f"https://cdn.discordapp.com/attachments/1/2/{name}?ex=abc", content_type="image/png", size=size
    )


class Message(SimpleNamespace):
    def is_system(self) -> bool:
        return self.type.name not in ("default", "reply", "thread_starter_message")


def message(
    mid: int,
    content: str,
    author=None,
    channel=None,
    minute: int = 0,
    attachments=(),
    mtype: str = "default",
    reply_to: int | None = None,
):
    channel = channel or SimpleNamespace(id=50, name="feedback")
    return Message(
        id=mid,
        channel=channel,
        guild=SimpleNamespace(id=GUILD_ID),
        author=author or user(7, "player", "Player"),
        created_at=datetime(2026, 11, 1, 12, minute, tzinfo=timezone.utc),
        edited_at=None,
        jump_url=f"https://discord.com/channels/{GUILD_ID}/{channel.id}/{mid}",
        content=content,
        clean_content=content,
        attachments=list(attachments),
        embeds=[],
        reference=SimpleNamespace(message_id=reply_to) if reply_to else None,
        type=SimpleNamespace(name=mtype),
    )


def inventory(bot_permissions: int | None = None, bot_top: int = 10) -> dict:
    """A small server: @everyone, Member, a managed bot role, one category with a synced channel."""
    perms = discord.Permissions
    return {
        "format": 1,
        "guild": {"id": GUILD_ID, "name": "Skyport Minigames", "owner_id": 1},
        "bot": {
            "id": 99,
            "top_role_position": bot_top,
            "permissions": perms.all().value if bot_permissions is None else bot_permissions,
        },
        "roles": [
            {"id": 5, "name": "Skyport Bot", "position": 10, "permissions": 0, "color": 0, "hoist": False,
             "mentionable": False, "managed": True, "default": False},
            {"id": 3, "name": "Member", "position": 2, "permissions": perms(view_channel=True).value,
             "color": 0x2ECC71, "hoist": False, "mentionable": False, "managed": False, "default": False},
            {"id": GUILD_ID, "name": "@everyone", "position": 0,
             "permissions": perms(view_channel=True, send_messages=True).value, "color": 0, "hoist": False,
             "mentionable": False, "managed": False, "default": True},
        ],  # fmt: skip
        "categories": [
            {
                "id": 20,
                "name": "General",
                "position": 0,
                "overwrites": [
                    {"target_type": "role", "target_id": GUILD_ID, "target_name": "@everyone", "allow": 0,
                     "deny": perms(mention_everyone=True).value},
                ],  # fmt: skip
            }
        ],
        "channels": [
            {
                "id": 30, "name": "general", "type": "text", "position": 0, "category_id": 20, "category": "General",
                "topic": None, "nsfw": False, "slowmode": 0, "permissions_synced": True,
                "overwrites": [
                    {"target_type": "role", "target_id": GUILD_ID, "target_name": "@everyone", "allow": 0,
                     "deny": perms(mention_everyone=True).value},
                ],
            },
            {
                "id": 31, "name": "feedback", "type": "text", "position": 1, "category_id": None, "category": None,
                "topic": "Ideas", "nsfw": False, "slowmode": 0, "permissions_synced": False, "overwrites": [],
            },
        ],  # fmt: skip
    }
