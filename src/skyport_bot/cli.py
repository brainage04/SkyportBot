"""skyport-bot: run the bot, or one job against Discord (check, export, inventory, apply) or GitHub (sync, import)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp
import discord

from . import export as export_mod
from .apply import ApplyError, Executor
from .bot import FeedbackBot, fetch_members, resolve_guild
from .config import Config, ConfigError, load_config, read_secret
from .feedback import FeedbackStore, read_jsonl, write_jsonl
from .github import GitHubIssues, IssueSync
from .inventory import build_inventory
from .perms import APPLY_PERMISSIONS, FEEDBACK_PERMISSIONS, invite_url, permission_names
from .plan import PlanError, compute_diff, load_plan
from .public_text import PublicText


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def github_token(cfg: Config) -> str | None:
    """GITHUB_TOKEN wins (e.g. `GITHUB_TOKEN=$(gh auth token)` on the PC), then ~/.config/skyport-bot/github-token."""
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    if cfg.github_token_file.exists():
        return read_secret(cfg.github_token_file, "GitHub token")
    return None


async def one_shot(cfg: Config, intents: discord.Intents, job: Callable[[discord.Client], Awaitable[int]]) -> int:
    """Logs in, runs job once the guild cache is ready, logs out."""
    client = discord.Client(intents=intents, chunk_guilds_at_startup=False)
    result = {"code": 1}

    @client.event
    async def on_ready() -> None:
        try:
            result["code"] = await job(client)
        except (RuntimeError, PlanError, ApplyError) as e:
            print(f"error: {e}", file=sys.stderr)
            result["code"] = 2
        finally:
            await client.close()

    token = read_secret(cfg.token_file, "Discord bot token")
    async with client:
        await client.start(token)
    return result["code"]


def guild_intents(message_content: bool = False, members: bool = False) -> discord.Intents:
    intents = discord.Intents.none()
    intents.guilds = True
    intents.message_content = message_content
    intents.members = members
    return intents


# --- jobs ----------------------------------------------------------------------------------------------------------


def check_job(cfg: Config) -> Callable[[discord.Client], Awaitable[int]]:
    async def job(client: discord.Client) -> int:
        print(f"Logged in as {client.user} (id {client.user.id if client.user else '?'})")
        print(f"In {len(client.guilds)} server(s):")
        for g in client.guilds:
            print(f"  {g.name} (id {g.id}, owner id {g.owner_id})")
        guild = resolve_guild(client, cfg.guild_id)
        me = guild.me
        print(f"\nServer {guild.name}: bot's highest role {me.top_role.name!r} (position {me.top_role.position})")
        print(f"Bot permissions: {', '.join(permission_names(me.guild_permissions.value)) or 'none'}")
        print("\nChannels (V view, H read history, R add reactions; - missing):")
        for category, channels in guild.by_category():
            print(f"  [{category.name if category else 'no category'}]")
            for ch in channels:
                p = ch.permissions_for(me)
                flags = "".join(
                    c if ok else "-"
                    for c, ok in (("V", p.view_channel), ("H", p.read_message_history), ("R", p.add_reactions))
                )
                print(f"    {flags} #{ch.name} ({ch.type}, id {ch.id})")
        return 0

    return job


def find_channel(guild: discord.Guild, wanted: str) -> Any:
    name = wanted.lstrip("#")
    if name.isdigit():
        channel = guild.get_channel_or_thread(int(name))
        if channel is None:
            raise RuntimeError(f"no channel with id {name} in {guild.name}")
        return channel
    hits = [c for c in guild.channels if c.name == name and str(c.type) != "category"]
    if len(hits) != 1:
        raise RuntimeError(f"{len(hits)} channels named {name!r}; pass the channel id instead")
    return hits[0]


def export_job(cfg: Config, channel_arg: str, out: Path | None) -> Callable[[discord.Client], Awaitable[int]]:
    async def job(client: discord.Client) -> int:
        guild = resolve_guild(client, cfg.guild_id)
        channel = find_channel(guild, channel_arg)
        items = await export_mod.collect(channel)
        path = out or cfg.export_dir / f"{channel.name}-{_stamp()}.jsonl"
        write_jsonl(path, items)
        print(f"{len(items)} items, {sum(len(i.messages) for i in items)} messages -> {path}")
        return 0

    return job


def inventory_job(cfg: Config, out: Path | None) -> Callable[[discord.Client], Awaitable[int]]:
    async def job(client: discord.Client) -> int:
        inv = build_inventory(resolve_guild(client, cfg.guild_id))
        path = out or cfg.data_dir / "inventory" / f"inventory-{_stamp()}.json"
        _write_json(path, inv)
        print(f"{len(inv['roles'])} roles, {len(inv['categories'])} categories, {len(inv['channels'])} channels -> {path}")
        return 0

    return job


def print_diff(diff) -> None:
    for n, a in enumerate(diff.actions, 1):
        print(f"{n:3}. {a.describe()}")
    if not diff.actions:
        print("No changes: the server already matches the plan.")
    for w in diff.warnings:
        print(f"warning: {w}")
    for e in diff.errors:
        print(f"error: {e}")


async def _confirm(count: int) -> bool:
    if not sys.stdin.isatty():
        print("error: apply needs --yes when not run in a terminal", file=sys.stderr)
        return False
    answer = await asyncio.to_thread(input, f"Type 'apply' to make these {count} changes: ")
    return answer.strip() == "apply"


def apply_job(cfg: Config, plan_path: Path, dry_run: bool, yes: bool) -> Callable[[discord.Client], Awaitable[int]]:
    plan = load_plan(plan_path)

    async def job(client: discord.Client) -> int:
        guild = resolve_guild(client, cfg.guild_id)
        inv = build_inventory(guild)
        diff = compute_diff(plan, inv)
        print_diff(diff)
        if diff.errors:
            return 2
        if dry_run or not diff.actions:
            return 0
        backup = cfg.backup_dir / f"inventory-{_stamp()}-before-apply.json"
        _write_json(backup, inv)
        print(f"Backed up the current layout to {backup}")
        if not yes and not await _confirm(len(diff.actions)):
            print("Nothing changed.")
            return 1
        try:
            done = await Executor(guild).run(diff.actions)
        except ApplyError as e:
            print(f"error: {e}\n{e.done} of {len(diff.actions)} changes were made; the layout before is in {backup}")
            return 3
        print(f"Done: {done} changes. Run `skyport-bot inventory` to record the new layout.")
        return 0

    return job


def sync_job(cfg: Config, token: str) -> Callable[[discord.Client], Awaitable[int]]:
    async def job(client: discord.Client) -> int:
        guild = resolve_guild(client, cfg.guild_id)
        store = FeedbackStore(cfg.feedback_file)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            issues = GitHubIssues(cfg.issue_repo, token, session)
            sync = IssueSync(store, issues, PublicText(cfg.data_dir), lambda: fetch_members(guild))
            created, errors = await sync.push_pending()
        print(f"{created} issues created, {len(errors)} failed, {len(store.pending_github())} still pending")
        for e in errors:
            print(f"error: {e}", file=sys.stderr)
        return 1 if errors else 0

    return job


async def sync_cmd(cfg: Config) -> int:
    token = github_token(cfg)
    if token is None:
        print(f"error: no GitHub token ({cfg.github_token_file} or GITHUB_TOKEN)", file=sys.stderr)
        return 2
    # Logs in to Discord for the members' names, which the issues must not show.
    return await one_shot(cfg, guild_intents(members=True), sync_job(cfg, token))


async def import_cmd(cfg: Config, path: Path, ids: list[str], take_all: bool) -> int:
    exported = {i.id: i for i in read_jsonl(path)}
    chosen = list(exported) if take_all else ids
    missing = [i for i in chosen if i not in exported]
    if missing:
        print(f"error: not in {path}: {', '.join(missing)}", file=sys.stderr)
        return 2
    store = FeedbackStore(cfg.feedback_file)
    added = 0
    for item_id in chosen:
        item = exported[item_id]
        if any(i.id == item.id for i in store.items) or any(store.find_message(m) for m in item.message_ids):
            print(f"skip {item_id}: already in {cfg.feedback_file}")
            continue
        store.add(item)
        added += 1
    print(f"{added} items added to {cfg.feedback_file}")
    return await sync_cmd(cfg) if github_token(cfg) else 0


def offline_dry_run(plan_path: Path, inventory_path: Path) -> int:
    diff = compute_diff(load_plan(plan_path), json.loads(inventory_path.read_text(encoding="utf-8")))
    print_diff(diff)
    return 2 if diff.errors else 0


# --- argument parsing ----------------------------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="skyport-bot", description=__doc__)
    p.add_argument("--config", type=Path, help="config.toml (default ~/.config/skyport-bot/config.toml)")
    p.add_argument("--check", action="store_true", help="same as the check command")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("run", help="run the feedback bot")
    sub.add_parser("check", help="log in, list the servers and channels and what the bot can do there, exit")
    e = sub.add_parser("export", help="read a channel's whole history into feedback items (JSONL)")
    e.add_argument("channel", help="channel name (feedback or #feedback) or id")
    e.add_argument("--out", type=Path)
    i = sub.add_parser("inventory", help="write the server's roles, channels and overwrites to JSON (read-only)")
    i.add_argument("--out", type=Path)
    a = sub.add_parser("apply", help="change the server to match a plan file")
    a.add_argument("plan", type=Path)
    a.add_argument("--dry-run", action="store_true", help="list the changes, make none")
    a.add_argument("--inventory", type=Path, help="with --dry-run: diff against this inventory file, offline")
    a.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    sub.add_parser("sync", help="create GitHub issues for items that have none yet")
    m = sub.add_parser("import", help="add items from an export file to the feedback store and GitHub")
    m.add_argument("file", type=Path)
    m.add_argument("--id", action="append", default=[], dest="ids", help="item id from the export (repeatable)")
    m.add_argument("--all", action="store_true", dest="take_all")
    u = sub.add_parser("invite-url", help="print the invite URL for the application id")
    u.add_argument("client_id", type=int)
    u.add_argument("--with-apply", action="store_true", help="include Manage Roles and Manage Channels for apply")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    command = "check" if args.check else args.command
    if command is None:
        parser().print_help()
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)
    try:
        cfg = load_config(args.config)
        if command == "invite-url":
            perms = FEEDBACK_PERMISSIONS.value | (APPLY_PERMISSIONS.value if args.with_apply else 0)
            print(invite_url(args.client_id, perms))
            return 0
        if command == "sync":
            return asyncio.run(sync_cmd(cfg))
        if command == "import":
            if not args.ids and not args.take_all:
                print("error: pass --id ITEM (repeatable) or --all", file=sys.stderr)
                return 2
            return asyncio.run(import_cmd(cfg, args.file, args.ids, args.take_all))
        if command == "apply" and args.inventory is not None:
            if not args.dry_run:
                print("error: --inventory works only with --dry-run", file=sys.stderr)
                return 2
            return offline_dry_run(args.plan, args.inventory)
        if command == "run":
            bot = FeedbackBot(cfg, github_token(cfg))
            bot.run(read_secret(cfg.token_file, "Discord bot token"), log_handler=None)
            return 0
        jobs = {
            "check": lambda: (guild_intents(), check_job(cfg)),
            "export": lambda: (guild_intents(message_content=True), export_job(cfg, args.channel, args.out)),
            "inventory": lambda: (guild_intents(), inventory_job(cfg, args.out)),
            "apply": lambda: (guild_intents(), apply_job(cfg, args.plan, args.dry_run, args.yes)),
        }
        intents, job = jobs[command]()
        return asyncio.run(one_shot(cfg, intents, job))
    except (ConfigError, PlanError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except discord.LoginFailure:
        print("error: Discord refused the token; reset it in the developer portal (SETUP.md)", file=sys.stderr)
        return 2
    except discord.PrivilegedIntentsRequired:
        print("error: turn on the Server Members and Message Content intents in the developer portal, Bot tab (SETUP.md)", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
