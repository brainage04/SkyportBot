"""What a GitHub issue may show of a Discord message: no Discord names, ids, links or addresses.

A person is shown under an invented name such as "Copper Axolotl", always the same one. Two files in the data directory
make that work, and both are private: invented-names.json says whose name is whose, and members.json holds the Discord
names seen each time the bot read the member list.
"""

from __future__ import annotations

import fcntl
import itertools
import json
import os
import re
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from .feedback import FeedbackItem, Person, SourceMessage

_USER_MENTION = re.compile(r"<@!?(\d+)>")
_REPLACEMENTS = (
    (re.compile(r"<@&\d+>"), "@role"),
    (re.compile(r"<#\d+>"), "#channel"),
    (re.compile(r"<a?(:\w+:)\d+>"), r"\1"),
    (re.compile(r"<t:-?\d+(?::\w)?>"), "[time]"),
    (
        re.compile(
            r"(?:https?://)?(?:[\w-]+\.)*(?:discord(?:app)?\.(?:com|net)|discord\.gg)(?:/[^\s<>)\]]*)?", re.IGNORECASE
        ),
        "[Discord link]",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[address]"),
    # discord.py takes 15 to 20 digits for an id (Message.raw_mentions).
    (re.compile(r"(?<!\d)\d{15,20}(?!\d)"), "[id]"),
)
_HANDLE = r"@(?!(?:everyone|here|role)(?![\w.]*\w))[\w.]*\w"
_HANDLE_SHAPED = re.compile(r"[\w.]+")
_COMMON_WORDS = frozenset("a an and at by for in is it me my no of on or the to we you".split())
_COLOURS = (
    "Amber Amethyst Azure Black Blue Brown Copper Coral Crimson Cyan Diamond Emerald Golden Green Iron Lapis Lime "
    "Magenta Netherite Orange Pink Prismarine Purple Quartz Red Scarlet Silver Teal Violet Warped White Yellow"
).split()
_MOBS = (
    "Allay Armadillo Axolotl Bat Bee Blaze Breeze Camel Cat Chicken Cod Cow Creeper Dolphin Donkey Drowned Enderman "
    "Endermite Evoker Fox Frog Ghast Goat Guardian Hoglin Horse Husk Llama Mooshroom Mule Ocelot Panda Parrot Phantom "
    "Pig Piglin Pillager Pufferfish Rabbit Ravager Salmon Sheep Shulker Silverfish Skeleton Slime Sniffer Spider "
    "Squid Stray Strider Tadpole Turtle Vex Vindicator Warden Witch Wolf Zoglin Zombie"
).split()
_PRIVATE_FILE_MODE = 0o600
# Unicode's private-use area holds no letters.
_MARKER = 0xE000
_MARKERS = re.compile("[\uE000-\uF8FF]")


class PublicTextError(Exception):
    """The names could not be replaced, so nothing may be published."""


def _names(person: Person) -> Iterator[str]:
    for name in (person.name, person.display_name, *person.other_names):
        yield name
        # A linked member's nickname is "chosen name (MinecraftName)", and people are addressed by the first part.
        yield re.sub(r"\s*\([^()]*\)\s*$", "", name)


@contextmanager
def _locked_json(path: Path) -> Iterator[dict[str, Any]]:
    """The object in a JSON file, written back when it changed. `sync` can run beside the bot, hence the lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = path.read_text(encoding="utf-8") if path.exists() else "{}"
        data = json.loads(old)
        yield data
        new = json.dumps(data, ensure_ascii=False)
        if new != old or not path.exists():
            tmp = path.with_name(path.name + ".tmp")
            tmp.touch(mode=_PRIVATE_FILE_MODE)
            tmp.write_text(new, encoding="utf-8")
            os.replace(tmp, path)


class PublicText:
    """Turns text of feedback items into text for a public issue."""

    def __init__(self, data_dir: Path):
        self._invented_file = data_dir / "invented-names.json"
        self._members_file = data_dir / "members.json"

    def remember_members(self, members: Iterable[Person]) -> None:
        """Adds the names people have now to those they had before."""
        with _locked_json(self._members_file) as known:
            for person in members:
                names = known.setdefault(str(person.id), [])
                names += [n for n in dict.fromkeys(_names(person)) if n not in names]

    def _members(self) -> dict[int, list[str]]:
        return {int(uid): names for uid, names in json.loads(self._members_file.read_text(encoding="utf-8")).items()}

    def replacer(self, item: FeedbackItem, everyone: Iterable[FeedbackItem] = ()) -> Replacer:
        """`everyone` holds the other known items: a message can name a person who only wrote elsewhere."""
        members = self._members()
        here = list(_people(item))
        full_names = {uid: list(names) for uid, names in members.items()}
        for person in (*here, *(p for i in everyone for p in _people(i))):
            full_names.setdefault(person.id, []).extend(_names(person))
        texts = (item.title, item.note, *(m.content for m in item.messages))
        ids = dict.fromkeys([p.id for p in here])
        ids.update(dict.fromkeys(int(uid) for text in texts for uid in _USER_MENTION.findall(text)))
        ids.update(dict.fromkeys(full_names))
        return Replacer(self, list(ids), full_names, here)

    def invented_name(self, uid: int) -> str:
        """The person's invented name. A new person gets a random one that nobody has."""
        with _locked_json(self._invented_file) as invented:
            if str(uid) not in invented:
                taken = set(invented.values())
                pairs = [f"{colour} {mob}" for colour in _COLOURS for mob in _MOBS]
                for turn in itertools.count(1):
                    free = [name for pair in pairs if (name := pair if turn == 1 else f"{pair} {turn}") not in taken]
                    if free:
                        invented[str(uid)] = secrets.choice(free)
                        break
            return invented[str(uid)]


def _people(item: FeedbackItem) -> Iterator[Person]:
    for m in item.messages:
        yield m.author
        yield from m.mentions
    if item.marked_by is not None:
        yield item.marked_by


def _any_of(names: Iterable[str]) -> str:
    return "|".join(map(re.escape, names)) or "(?!)"


class Replacer:
    def __init__(
        self,
        public: PublicText,
        ids: list[int],
        full_names: dict[int, list[str]],
        here: list[Person],
    ):
        self._public = public
        self._id_of: dict[str, int] = {}
        spellings: set[str] = set()
        with_at: list[tuple[str, int]] = []

        def add(name: str, uid: int) -> None:
            if name.startswith("@"):
                with_at.append((name.lstrip("@"), uid))
            elif name:
                self._id_of.setdefault(name.casefold(), uid)
                # Both, because folding can change the length: "Weiß" becomes "weiss".
                spellings.update((name, name.casefold()))

        # People in the item go first, so a name that two people share means the one who took part.
        for person in here:
            for name in _names(person):
                add(name, person.id)
                for word in re.findall(r"[^\W_]{2,}", name):
                    if word.casefold() not in _COMMON_WORDS:
                        add(word, person.id)
        for uid in ids:
            for name in full_names.get(uid, ()):
                add(name, uid)
        # Last, so that "@Zoe" doesn't take the name of a member called "Zoe".
        for name, uid in with_at:
            add(name, uid)
        # One pass, longest first, so a name is never cut by a match inside it. A name that looks like a handle takes an
        # "@" only when it is the whole handle: with a known Zoe, "@zoe.smith" would else keep its second half.
        longest_first = sorted(spellings, key=len, reverse=True)
        handles = _any_of(name for name in longest_first if _HANDLE_SHAPED.fullmatch(name))
        others = _any_of(name for name in longest_first if not _HANDLE_SHAPED.fullmatch(name))
        # Letters and digits end a name, but not "_": Discord text has _italics_ and __underline__.
        start, end = r"(?<![^\W_])", r"(?![^\W_])"
        self._pattern = re.compile(
            rf"@(?P<addressed>{others}){end}|{start}(?P<other>{others}){end}"
            rf"|@(?P<handle>{handles})(?![\w.]*[^\W_])|{_HANDLE}|{start}(?P<named>{handles}){end}",
            re.IGNORECASE,
        )

    def _shown(self, uid: int) -> str:
        return self._public.invented_name(uid)

    def person(self, person: Person) -> str:
        return self._shown(person.id)

    def text(self, text: str) -> str:
        # What is put in for a person becomes one private-use character first, so that no later step changes it.
        found: list[str] = []

        def mark(shown: str) -> str:
            found.append(shown)
            return chr(_MARKER + len(found) - 1)

        def named(m: re.Match[str]) -> str:
            name = m[m.lastgroup] if m.lastgroup else ""
            uid = self._id_of.get(name.casefold())
            shown = "[name]" if uid is None else self._shown(uid)
            return mark(shown if m.lastgroup in ("other", "named") else "@" + shown)

        text = _USER_MENTION.sub(lambda m: mark("@" + self._shown(int(m[1]))), _MARKERS.sub("", text))
        for pattern, replacement in _REPLACEMENTS:
            text = pattern.sub(replacement, text)
        text = self._pattern.sub(named, text)
        return _MARKERS.sub(lambda m: found[ord(m[0]) - _MARKER], text)

    def message(self, message: SourceMessage) -> str:
        return self.text(message.content)
