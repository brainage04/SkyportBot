"""The always-on bot: the "Add to feedback" message commands and /feedback."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal, Optional

import aiohttp
import discord
from discord import app_commands

from .config import Config
from .feedback import (
    Attachment,
    DraftStore,
    FeedbackItem,
    FeedbackStore,
    Person,
    SourceMessage,
    default_title,
    now_iso,
    person_from_user,
    source_from_message,
)
from .github import GitHubError, GitHubIssues, IssueSync
from .perms import can_mark
from .public_text import PublicText, PublicTextError

log = logging.getLogger("skyport_bot")
RETRY_SECONDS = 15 * 60
# Default for who sees the commands; the owner changes it per command in Server Settings > Integrations.
DEFAULT_PERMISSIONS = discord.Permissions(manage_messages=True)
Kind = Literal["bug", "suggestion", "question"]


def resolve_guild(client: discord.Client, guild_id: int | None) -> discord.Guild:
    if guild_id is not None:
        guild = client.get_guild(guild_id)
        if guild is None:
            raise RuntimeError(f"the bot is not in guild {guild_id}; invite it first (SETUP.md)")
        return guild
    if len(client.guilds) == 1:
        return client.guilds[0]
    names = ", ".join(f"{g.name} ({g.id})" for g in client.guilds) or "none"
    raise RuntimeError(f"set guild_id in config.toml; the bot is in: {names}")


async def fetch_members(guild: discord.Guild) -> list[Person]:
    try:
        return [person_from_user(m) async for m in guild.fetch_members(limit=None)]
    except (discord.DiscordException, aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
        raise PublicTextError(f"cannot read the server's members: {type(e).__name__}") from e


class FeedbackBot(discord.Client):
    def __init__(self, cfg: Config, github_token: str | None):
        # Interactions carry the target message's text and the member's roles without the privileged intents, and
        # reactions go over REST. Members is needed to read the names that issues must not show.
        intents = discord.Intents.none()
        intents.guilds = True
        intents.members = True
        super().__init__(intents=intents, chunk_guilds_at_startup=False)
        self.cfg = cfg
        self.store = FeedbackStore(cfg.feedback_file)
        self.drafts = DraftStore(cfg.drafts_file)
        self.github_token = github_token
        self.sync: IssueSync | None = None
        self.session: aiohttp.ClientSession | None = None
        self.tree = app_commands.CommandTree(self)
        self._registered = False

    async def setup_hook(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        issues = GitHubIssues(self.cfg.issue_repo, self.github_token, self.session) if self.github_token else None
        self.sync = IssueSync(self.store, issues, PublicText(self.cfg.data_dir), self.members)
        if issues is None:
            log.warning("no GitHub token: items are kept in %s only until one is added", self.cfg.feedback_file)

    async def members(self) -> list[Person]:
        try:
            guild = resolve_guild(self, self.cfg.guild_id)
        except RuntimeError as e:
            raise PublicTextError(str(e)) from e
        return await fetch_members(guild)

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
        await super().close()

    async def on_ready(self) -> None:
        await self._register()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self._register()

    async def _register(self) -> None:
        # Exiting here would make a service manager restart the bot again and again, and every start is a gateway
        # IDENTIFY, which Discord limits per day; so a bot without its server waits connected until it is invited.
        if self._registered:
            return
        try:
            guild = resolve_guild(self, self.cfg.guild_id)
        except RuntimeError as e:
            log.error("%s; waiting until the bot is added to the server", e)
            return
        self._registered = True
        target = discord.Object(id=guild.id)
        for command in build_commands(self):
            self.tree.add_command(command, guild=target)
        synced = await self.tree.sync(guild=target)
        log.info("ready as %s in %s; %d commands registered", self.user, guild.name, len(synced))
        self._retry_task = asyncio.create_task(self._retry_loop())

    async def _retry_loop(self) -> None:
        if self.sync is None:
            raise RuntimeError("FeedbackBot._retry_loop started before setup_hook created the issue sync")
        while not self.is_closed():
            if self.sync.issues is not None and self.store.pending_github():
                created, errors = await self.sync.push_pending()
                if created:
                    log.info("created %d pending GitHub issues", created)
                for e in errors:
                    log.warning("GitHub issue still pending: %s", e)
            await asyncio.sleep(RETRY_SECONDS)

    # --- helpers -----------------------------------------------------------------------------------------------

    def allowed(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        return isinstance(interaction.user, discord.Member) and can_mark(
            interaction.user, guild.owner_id if guild else None, self.cfg.feedback_roles
        )

    async def deny(self, interaction: discord.Interaction) -> None:
        roles = ", ".join(self.cfg.feedback_roles) or "Manage Messages"
        await interaction.response.send_message(f"Only staff can do this ({roles}).", ephemeral=True)

    def already(self, message_id: int) -> str | None:
        item = self.store.find_message(message_id)
        if item is not None:
            where = f" ({item.github['url']})" if item.github else ""
            return f"That message is already in feedback item `{item.id}`{where}."
        key = self.drafts.contains(message_id)
        if key is not None:
            return f"That message is already in a draft group (<@{key.split(':')[1]}>)."
        return None

    async def react(self, src: SourceMessage) -> str:
        if src.message_id is None:
            return ""
        partial = self.get_partial_messageable(src.channel_id, guild_id=src.guild_id).get_partial_message(src.message_id)
        try:
            await partial.add_reaction(self.cfg.reaction)
        except discord.Forbidden:
            return f"\nCould not react in <#{src.channel_id}>: the bot needs Add Reactions and Read Message History there."
        except discord.HTTPException as e:
            return f"\nCould not react to {src.link}: {e.text or e.status}."
        return ""

    async def push(self, item: FeedbackItem) -> str:
        if self.sync is None:
            raise RuntimeError("FeedbackBot.push called before setup_hook created the issue sync")
        try:
            github = await self.sync.push(item)
        except GitHubError as e:
            log.warning("item %s: %s", item.id, e)
            return "GitHub issue pending (kept in feedback.jsonl, retried every 15 minutes)."
        return f"GitHub issue: {github['url']}"

    async def save(self, interaction: discord.Interaction, item: FeedbackItem) -> None:
        self.store.add(item)
        log.info("item %s by %s: %d message(s)", item.id, interaction.user, len(item.messages))
        notes = [await self.react(m) for m in item.messages]
        issue = await self.push(item)
        await interaction.followup.send(f"Saved as feedback item `{item.id}`. {issue}{''.join(notes)}", ephemeral=True)

    def new_item(self, interaction: discord.Interaction, source: str, messages: list[SourceMessage], **extra) -> FeedbackItem:
        title = extra.pop("title", None) or default_title(messages)
        return FeedbackItem(
            id=str(interaction.id),
            source=source,
            marked_by=person_from_user(interaction.user),
            marked_at=now_iso(),
            title=title,
            messages=messages,
            **extra,
        )

    def source_of(self, interaction: discord.Interaction, message: discord.Message) -> SourceMessage:
        src = source_from_message(message)
        if src.channel_name is None:
            src.channel_name = getattr(interaction.channel, "name", None)
        if src.guild_id is None and interaction.guild_id is not None:
            src.guild_id = interaction.guild_id
            src.link = f"https://discord.com/channels/{interaction.guild_id}/{src.channel_id}/{src.message_id}"
        return src


def build_commands(bot: FeedbackBot) -> list[app_commands.Command | app_commands.ContextMenu | app_commands.Group]:
    @app_commands.context_menu(name="Add to feedback")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def add_to_feedback(interaction: discord.Interaction, message: discord.Message) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        if (dup := bot.already(message.id)) is not None:
            return await interaction.response.send_message(dup, ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await bot.save(interaction, bot.new_item(interaction, "marked", [bot.source_of(interaction, message)]))

    @app_commands.context_menu(name="Add to feedback group")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def add_to_group(interaction: discord.Interaction, message: discord.Message) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        if (dup := bot.already(message.id)) is not None:
            return await interaction.response.send_message(dup, ephemeral=True)
        key = DraftStore.key(interaction.guild_id or 0, interaction.user.id)
        count = bot.drafts.add(key, bot.source_of(interaction, message))
        await interaction.response.send_message(
            f"Added to your draft group ({count} message{'s' if count != 1 else ''}). "
            "`/feedback finish` saves them as one item, `/feedback cancel` drops the draft.",
            ephemeral=True,
        )

    group = app_commands.Group(
        name="feedback",
        description="Feedback items for the Skyport Minigames team",
        guild_only=True,
        default_permissions=DEFAULT_PERMISSIONS,
    )

    @group.command(name="add", description="Save your own text as a feedback item")
    @app_commands.describe(
        text="The feedback", title="Short title (default: the start of the text)", kind="What it is",
        attachment="A screenshot or file",
    )  # fmt: skip
    async def add(
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, 4000],
        title: Optional[app_commands.Range[str, 1, 200]] = None,
        kind: Optional[Kind] = None,
        attachment: Optional[discord.Attachment] = None,
    ) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = interaction.guild_id
        src = SourceMessage(
            message_id=None,
            channel_id=interaction.channel_id or 0,
            channel_name=getattr(interaction.channel, "name", None),
            guild_id=guild_id,
            author=person_from_user(interaction.user),
            created_at=now_iso(),
            edited_at=None,
            link=f"https://discord.com/channels/{guild_id}/{interaction.channel_id}",
            content=text,
            clean_content=text,
            attachments=[Attachment(attachment.filename, attachment.url, attachment.content_type, attachment.size)]
            if attachment
            else [],
        )
        await bot.save(interaction, bot.new_item(interaction, "submitted", [src], title=title, kind=kind))

    @group.command(name="finish", description="Save your draft group as one feedback item")
    @app_commands.describe(title="Short title (default: the start of the first message)", note="Your summary",
                           kind="What it is")  # fmt: skip
    async def finish(
        interaction: discord.Interaction,
        title: Optional[app_commands.Range[str, 1, 200]] = None,
        note: Optional[app_commands.Range[str, 1, 2000]] = None,
        kind: Optional[Kind] = None,
    ) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        key = DraftStore.key(interaction.guild_id or 0, interaction.user.id)
        if not bot.drafts.get(key):
            return await interaction.response.send_message(
                "Your draft is empty. Right-click messages, Apps, **Add to feedback group** first.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        messages = bot.drafts.pop(key)
        await bot.save(interaction, bot.new_item(interaction, "marked", messages, title=title, note=note or "", kind=kind))

    @group.command(name="cancel", description="Drop your draft group")
    async def cancel(interaction: discord.Interaction) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        dropped = bot.drafts.pop(DraftStore.key(interaction.guild_id or 0, interaction.user.id))
        await interaction.response.send_message(f"Dropped your draft ({len(dropped)} messages).", ephemeral=True)

    @group.command(name="draft", description="Show the messages in your draft group")
    async def draft(interaction: discord.Interaction) -> None:
        if not bot.allowed(interaction):
            return await bot.deny(interaction)
        msgs = bot.drafts.get(DraftStore.key(interaction.guild_id or 0, interaction.user.id))
        if not msgs:
            return await interaction.response.send_message("Your draft is empty.", ephemeral=True)
        lines = [f"- {m.link} {m.author.display_name}: {default_title([m])}" for m in msgs]
        await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)

    return [add_to_feedback, add_to_group, group]
