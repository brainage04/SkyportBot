"""Feedback items: the record kept in feedback.jsonl, its GitHub issue text, and the stores."""

from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator

if TYPE_CHECKING:
    from .public_text import Replacer

TITLE_LIMIT = 80
# GitHub refuses issue bodies over 65536 characters.
BODY_LIMIT = 60000


@dataclass
class Person:
    id: int
    name: str
    display_name: str
    bot: bool = False
    other_names: list[str] = field(default_factory=list)


@dataclass
class Attachment:
    filename: str
    url: str
    content_type: str | None
    size: int


@dataclass
class SourceMessage:
    """One Discord message, or the text of a /feedback add (message_id None)."""

    message_id: int | None
    channel_id: int
    channel_name: str | None
    guild_id: int | None
    author: Person
    created_at: str
    edited_at: str | None
    link: str
    content: str
    clean_content: str
    attachments: list[Attachment] = field(default_factory=list)
    embeds: int = 0
    reply_to: int | None = None
    mentions: list[Person] = field(default_factory=list)


@dataclass
class FeedbackItem:
    id: str
    source: str
    marked_by: Person | None
    marked_at: str
    title: str
    messages: list[SourceMessage]
    note: str = ""
    kind: str | None = None
    github: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FeedbackItem:
        d = dict(d)
        d["marked_by"] = Person(**d["marked_by"]) if d.get("marked_by") else None
        d["messages"] = [_message_from_dict(m) for m in d["messages"]]
        return cls(**d)

    @property
    def message_ids(self) -> list[int]:
        return [m.message_id for m in self.messages if m.message_id is not None]


def _message_from_dict(d: dict[str, Any]) -> SourceMessage:
    d = dict(d)
    d["author"] = Person(**d["author"])
    d["attachments"] = [Attachment(**a) for a in d.get("attachments", [])]
    d["mentions"] = [Person(**p) for p in d.get("mentions", [])]
    return SourceMessage(**d)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


def person_from_user(user: Any) -> Person:
    name = str(user.name)
    display_name = str(getattr(user, "display_name", None) or name)
    global_name = getattr(user, "global_name", None)
    return Person(
        id=int(user.id),
        name=name,
        display_name=display_name,
        bot=bool(getattr(user, "bot", False)),
        other_names=[global_name] if global_name and global_name not in (name, display_name) else [],
    )


def source_from_message(message: Any) -> SourceMessage:
    """Copies what an item keeps from a discord.Message (duck-typed, so tests can pass fakes)."""
    channel = message.channel
    guild = getattr(message, "guild", None)
    reference = getattr(message, "reference", None)
    edited_at = getattr(message, "edited_at", None)
    return SourceMessage(
        message_id=int(message.id),
        channel_id=int(channel.id),
        channel_name=getattr(channel, "name", None),
        guild_id=int(guild.id) if guild is not None else None,
        author=person_from_user(message.author),
        created_at=iso(message.created_at),
        edited_at=iso(edited_at) if edited_at is not None else None,
        link=message.jump_url,
        content=message.content or "",
        clean_content=getattr(message, "clean_content", None) or message.content or "",
        attachments=[
            Attachment(a.filename, a.url, getattr(a, "content_type", None), int(a.size)) for a in message.attachments
        ],
        embeds=len(getattr(message, "embeds", []) or []),
        reply_to=int(reference.message_id) if reference is not None and reference.message_id else None,
        mentions=[person_from_user(u) for u in getattr(message, "mentions", None) or []],
    )


def _title_from(texts: Iterable[str]) -> str | None:
    for raw in texts:
        text = " ".join(raw.split())
        if text:
            return text if len(text) <= TITLE_LIMIT else text[: TITLE_LIMIT - 1].rstrip() + "\N{HORIZONTAL ELLIPSIS}"
    return None


def default_title(messages: list[SourceMessage]) -> str:
    title = _title_from(m.clean_content for m in messages)
    if title is not None:
        return title
    if messages and messages[0].attachments:
        return f"Attachment from {messages[0].author.display_name}"
    return "Feedback"


# --- GitHub issue text -------------------------------------------------------

_MENTION = re.compile(r"@(?=[A-Za-z0-9])")
_ISSUE_REF = re.compile(r"#(?=\d)")


def neutralise(text: str) -> str:
    """Stops GitHub from turning Discord text into @user pings or #123 cross-references."""
    return _ISSUE_REF.sub("#\N{ZERO WIDTH SPACE}", _MENTION.sub("@\N{ZERO WIDTH SPACE}", text))


def _quote(text: str) -> str:
    return "\n".join("> " + line if line else ">" for line in neutralise(text).splitlines()) or "> *(no text)*"


def _when(stamp: str) -> str:
    return stamp.replace("T", " ").replace("Z", " UTC")


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{max(1, round(n / 1024))} KB"


def issue_title(item: FeedbackItem, public: Replacer) -> str:
    if item.title == default_title(item.messages):
        # Made from the text again: the stored title may be cut in the middle of a name.
        title = _title_from(public.message(m) for m in item.messages)
        if title is None:
            title = "Attachment" if item.messages and item.messages[0].attachments else "Feedback"
    else:
        title = public.text(item.title)
    return neutralise(title)


def issue_labels(item: FeedbackItem) -> list[str]:
    labels = ["needs-triage", {"marked": "marked", "submitted": "submitted", "export": "exported"}[item.source]]
    if len(item.messages) > 1:
        labels.append("grouped")
    if item.kind:
        labels.append(item.kind)
    return labels


def issue_body(item: FeedbackItem, public: Replacer) -> str:
    parts: list[str] = []
    total = len(item.messages)
    for n, m in enumerate(item.messages, 1):
        head = f"**{public.person(m.author)}**"
        if m.author.bot:
            head += " [bot]"
        if total > 1:
            head = f"{n}/{total} " + head
        edited = f", edited {_when(m.edited_at)}" if m.edited_at else ""
        block = [f"{head}, {_when(m.created_at)}{edited}", "", _quote(public.message(m))]
        if m.attachments:
            block += ["", "Attachments, on Discord only:"]
            block += [f"- {a.content_type or 'unknown type'}, {_size(a.size)}" for a in m.attachments]
        if m.embeds:
            block += ["", f"{m.embeds} embed(s), not copied."]
        parts.append("\n".join(block))

    footer = []
    if item.note:
        footer.append(f"Note: {neutralise(public.text(item.note))}")
    if item.marked_by is not None:
        how = {"marked": "marked", "submitted": "submitted"}.get(item.source, item.source)
        footer.append(f"{how.capitalize()} by **{public.person(item.marked_by)}**, {_when(item.marked_at)}.")
    else:
        footer.append(f"Exported from Discord, {_when(item.marked_at)}.")
    body = "\n\n---\n\n".join(parts) + "\n\n---\n\n" + "\n\n".join(footer)
    if len(body) > BODY_LIMIT:
        cut = "\n\n*(cut: the full text is in the bot's feedback.jsonl)*"
        body = body[: BODY_LIMIT - len(cut)] + cut
    return body


# --- storage -----------------------------------------------------------------


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_jsonl(path: Path, items: Iterable[FeedbackItem]) -> None:
    _atomic_write(path, "".join(json.dumps(i.to_dict(), ensure_ascii=False) + "\n" for i in items))


def read_jsonl(path: Path) -> list[FeedbackItem]:
    if not path.exists():
        return []
    items = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                items.append(FeedbackItem.from_dict(json.loads(line)))
            except (ValueError, TypeError, KeyError) as e:
                raise ValueError(f"{path}:{n}: {e}") from e
    return items


class FeedbackStore:
    """feedback.jsonl: one item per line, re-read and rewritten atomically under a lock on every change.

    The bot and a command run beside it (`import`, `sync`) may change the file at the same time, so no change is
    written from a copy held in memory.
    """

    def __init__(self, path: Path):
        self.path = path
        self._lock_path = path.with_name(path.name + ".lock")

    @contextmanager
    def _locked(self) -> Iterator[list[FeedbackItem]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            items = read_jsonl(self.path)
            yield items
            write_jsonl(self.path, items)

    @property
    def items(self) -> list[FeedbackItem]:
        return read_jsonl(self.path)

    def get(self, item_id: str) -> FeedbackItem | None:
        return next((i for i in self.items if i.id == item_id), None)

    def add(self, item: FeedbackItem) -> None:
        with self._locked() as items:
            if any(i.id == item.id for i in items):
                raise ValueError(f"item {item.id} already exists")
            items.append(item)

    def set_github(self, item_id: str, github: dict[str, Any]) -> None:
        with self._locked() as items:
            for i in items:
                if i.id == item_id:
                    i.github = github

    def find_message(self, message_id: int) -> FeedbackItem | None:
        for item in self.items:
            if message_id in item.message_ids:
                return item
        return None

    def pending_github(self) -> list[FeedbackItem]:
        return [i for i in self.items if i.github is None]


class DraftStore:
    """drafts.json: the messages each marker has collected for one grouped item, kept across restarts."""

    def __init__(self, path: Path):
        self.path = path
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.drafts: dict[str, list[SourceMessage]] = {
            k: [_message_from_dict(m) for m in v] for k, v in raw.items()
        }

    def save(self) -> None:
        _atomic_write(
            self.path,
            json.dumps({k: [asdict(m) for m in v] for k, v in self.drafts.items()}, ensure_ascii=False, indent=1),
        )

    @staticmethod
    def key(guild_id: int, user_id: int) -> str:
        return f"{guild_id}:{user_id}"

    def get(self, key: str) -> list[SourceMessage]:
        return list(self.drafts.get(key, []))

    def contains(self, message_id: int) -> str | None:
        """The draft key holding this message, if any."""
        for k, msgs in self.drafts.items():
            if any(m.message_id == message_id for m in msgs):
                return k
        return None

    def add(self, key: str, message: SourceMessage) -> int:
        msgs = self.drafts.setdefault(key, [])
        msgs.append(message)
        msgs.sort(key=lambda m: (m.created_at, m.message_id or 0))
        self.save()
        return len(msgs)

    def pop(self, key: str) -> list[SourceMessage]:
        msgs = self.drafts.pop(key, [])
        self.save()
        return msgs
