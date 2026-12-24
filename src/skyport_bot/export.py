"""One-shot export of a channel's history into feedback items, for the first triage.

A text channel gives one item per message and one per thread; a forum gives one item per post (thread). discord.py
pages the history 100 messages per request and waits out 429 answers itself (discord/http.py, HTTPClient.request).
"""

from __future__ import annotations

from typing import Any, Iterable

from .feedback import FeedbackItem, SourceMessage, default_title, now_iso, source_from_message


def _keep(message: Any) -> bool:
    # System messages (joins, pins) carry no feedback, and a thread's starter placeholder repeats the parent
    # channel's message, which is an item of its own.
    return not message.is_system() and message.type.name != "thread_starter_message"


def items_from_history(
    channel_messages: Iterable[Any],
    threads: Iterable[tuple[Any, Iterable[Any]]],
    exported_at: str | None = None,
) -> list[FeedbackItem]:
    exported_at = exported_at or now_iso()
    items: list[FeedbackItem] = []
    for message in channel_messages:
        if not _keep(message):
            continue
        src = source_from_message(message)
        items.append(FeedbackItem(f"export-{message.id}", "export", None, exported_at, default_title([src]), [src]))
    for thread, messages in threads:
        srcs: list[SourceMessage] = [source_from_message(m) for m in messages if _keep(m)]
        if not srcs:
            continue
        items.append(FeedbackItem(f"export-thread-{thread.id}", "export", None, exported_at, thread.name, srcs))
    items.sort(key=lambda i: i.messages[0].created_at)
    return items


async def collect(channel: Any, log=print) -> list[FeedbackItem]:
    """Reads the whole channel: its own messages (unless it is a forum), active threads and archived public threads."""
    channel_messages = []
    if str(channel.type) not in ("forum", "media"):
        async for m in channel.history(limit=None, oldest_first=True):
            channel_messages.append(m)
        log(f"#{channel.name}: {len(channel_messages)} messages")

    threads = {t.id: t for t in channel.threads}
    async for t in channel.archived_threads(limit=None):
        threads[t.id] = t
    thread_messages = []
    for t in sorted(threads.values(), key=lambda t: t.id):
        msgs = [m async for m in t.history(limit=None, oldest_first=True)]
        thread_messages.append((t, msgs))
        log(f"  thread {t.name!r}: {len(msgs)} messages")

    items = items_from_history(channel_messages, thread_messages)
    texts = [m for i in items for m in i.messages]
    if texts and not any(m.content for m in texts):
        log("warning: every message came back without text; turn on the Message Content intent (SETUP.md)")
    return items
