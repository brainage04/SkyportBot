import asyncio
import json

import pytest
from fakes import attachment, message, user
from test_feedback import item

from skyport_bot.feedback import FeedbackStore, issue_body, issue_title, person_from_user, source_from_message
from skyport_bot.github import GitHubError, GitHubIssues, IssueSync
from skyport_bot.public_text import _MOBS, PublicText, PublicTextError

ANN = 111111111111111111
BEN = 222222222222222222
STRANGER = 333333333333333333


def issue(public, it, everyone=()):
    replacer = public.replacer(it, everyone)
    return issue_title(it, replacer) + "\n" + issue_body(it, replacer)


def said(text, author=None, mentions=(), mid=10, **kw):
    m = message(mid, text, author=author or user(ANN, "ann.smith99", "Ann Smith"), **kw)
    m.mentions = list(mentions)
    return source_from_message(m)


def known(tmp_path, members=()):
    text = PublicText(tmp_path / "data")
    text.remember_members([person_from_user(m) for m in members])
    return text


@pytest.fixture
def public(tmp_path):
    return known(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "Ann Smith found it",
        "ask ANN about it",
        "ann.smith99 found it",
        "@Smith, look",
        "(ann)",
        "_Ann_ and __Smith__ and **ann**",
        "~~ann~~ ||smith|| `ann`",
        f"<@{ANN}> found it",
        f"<@!{ANN}> found it",
        f"id {ANN}",
        "mail ann.smith@example.com",
        "see https://discord.com/channels/1000/50/10 by ann",
        "https://cdn.discordapp.com/attachments/1/2/ann.png?ex=abc",
        "join discord.gg/annsmith",
        "x" * 74 + " Ann Smith",
    ],
)
def test_no_trace_of_the_author(public, text):
    out = issue(public, item(msgs=[said(text)]))
    for trace in ("ann", "smith", str(ANN), "discord.", "discordapp", "\0"):
        assert trace not in out.lower().replace("on discord only", "")


@pytest.mark.parametrize("name", ["X", "Li Chen", "7", "King of the Hill"])
def test_short_names_of_people_in_the_item(public, name):
    first = name.split()[0]
    it = item(msgs=[said(f"{first} fell, _{first}_ says", author=user(ANN, "q9", name))], note=f"from {first}")
    it.title = f"{first} fell"
    out, who = issue(public, it), public.invented_name(ANN)
    assert out.startswith(f"{who} fell\n")
    assert f"> {who} fell, _{who}_ says" in out and f"Note: from {who}" in out


@pytest.mark.parametrize(
    ("name", "typed"),
    [("X", "X"), ("Weiß", "Weiß"), ("Weiß", "WEISS"), ("İpek", "İpek"), ("Ömer", "ömer")],
)
def test_members_outside_the_item_by_any_spelling(tmp_path, name, typed):
    public = known(tmp_path, [user(BEN, "q8", name)])
    assert f"> ask {public.invented_name(BEN)} about it" in issue(public, item(msgs=[said(f"ask {typed} about it")]))


def test_members_who_never_wrote_feedback_are_replaced(tmp_path):
    charlie = user(BEN, "charlie_d", "CharlieDragon")
    public = known(tmp_path, [charlie])
    it = item(msgs=[said("ask CharlieDragon or charlie_d about this")], note="CharlieDragon again")
    it.title = "What CharlieDragon said"
    assert "charlie" not in issue(public, it).lower()
    # The old name still counts after a rename or a leave.
    public.remember_members([person_from_user(user(BEN, "dragon", "Dragon"))])
    assert "charlie" not in issue(public, it).lower()


def test_an_unknown_handle_that_starts_with_a_known_name(tmp_path):
    public = known(tmp_path, [user(BEN, "zoe", "Zoe Lee")])
    zoe = public.invented_name(BEN)
    out = issue(public, item(msgs=[said("@zoe.smith met @zoe. And @Zoe Lee, @zoe")]))
    mark = "@\N{ZERO WIDTH SPACE}"
    assert f"> @[name] met {mark}{zoe}. And {mark}{zoe}, {mark}{zoe}" in out


@pytest.mark.parametrize(
    ("name", "text", "left"),
    [
        ("Zoe @PAX", "ask Zoe @PAX now", "ask {} now"),
        ("@Zoe Lee", "ask @Zoe Lee now", "ask @{} now"),
        ("@Zoe", "ask @zoe, Zoe", "ask @{}, {}"),
        ("Zoe Lee", "_@Zoe Lee_ @Zoe Lee_x", "_@{}_ @{}_x"),
        ("Zoe Lee", "x@Zoe Lee", "x@{}"),
        ("zoe", "_@zoe_ and __Zoe__", "_@{}_ and __{}__"),
    ],
)
def test_the_whole_name_goes(tmp_path, name, text, left):
    public = known(tmp_path, [user(BEN, "z123", name)])
    body = issue(public, item(msgs=[said(text)]))
    left = left.replace("{}", public.invented_name(BEN)).replace("@", "@\N{ZERO WIDTH SPACE}")
    assert f"> {left}\n" in body


def test_a_name_with_an_at_sign_leaves_the_plain_name_to_its_member(tmp_path):
    public = known(tmp_path, [user(BEN, "z123", "@Zoe"), user(STRANGER, "y456", "Zoe")])
    assert f"> {public.invented_name(STRANGER)} fell" in issue(public, item(msgs=[said("Zoe fell")]))


@pytest.mark.parametrize("handle", ["@.zoe.smith", "@here.smith", "@zoe.smith", "@zoe_smith", "@everyone1"])
def test_every_part_of_an_unknown_handle_goes(tmp_path, handle):
    public = known(tmp_path, [user(BEN, "zoe", "Zoe")])
    assert "> @[name] fell, @\N{ZERO WIDTH SPACE}here" in issue(public, item(msgs=[said(f"{handle} fell, @here")]))


def test_an_unknown_at_name_is_taken_out(public):
    assert "@[name] saw it, @\N{ZERO WIDTH SPACE}everyone" in issue(
        public, item(msgs=[said("@zoe.q saw it, @everyone")])
    )


@pytest.mark.parametrize("digits", [15, 16, 17, 20])
def test_ids_of_every_length(public, digits):
    assert "1" * digits not in issue(public, item(msgs=[said("id " + "1" * digits)]))


def test_a_message_without_text_or_files_keeps_its_title(public):
    assert issue(public, item(msgs=[said("")])).startswith("Feedback\n")


def test_the_rest_of_the_text_stays(public):
    text = "The planning channel says Anna wins <:bow:444444444444444444> 1234567 times"
    out = issue(public, item(msgs=[said(text)]))
    assert "The planning channel says Anna wins :bow: 1234567 times" in out


def test_mentioned_people_and_strangers_get_numbers(public):
    ben = user(BEN, "ben", "Benny (BenMC)")
    out = issue(public, item(msgs=[said(f"<@{BEN}> and <@{STRANGER}> saw it, benny said so", mentions=[ben])]))
    b, stranger = public.invented_name(BEN), public.invented_name(STRANGER)
    assert f"@\N{ZERO WIDTH SPACE}{b} and @\N{ZERO WIDTH SPACE}{stranger} saw it, {b} said so" in out
    assert "BenMC" not in out


def test_people_from_earlier_items_are_replaced_by_full_name(public):
    earlier = item("1", msgs=[said("hi", author=user(BEN, "fire dragon", "Fire Dragon"))])
    out = issue(public, item("2", msgs=[said("Fire Dragon says fire hurts")]), [earlier])
    assert "Fire Dragon" not in out and "says fire hurts" in out


def test_a_nickname_that_only_looks_linked_is_not_trusted(public):
    out = issue(public, item(msgs=[said("hi", author=user(ANN, "a1", "Sunny (Daniel)"))]))
    assert "Daniel" not in out and "Sunny" not in out


def test_invented_names_are_kept_and_never_shared(tmp_path):
    first = issue(known(tmp_path), item(msgs=[said("a")]))
    issue(known(tmp_path), item(msgs=[said("b", author=user(BEN, "ben"))]))
    assert issue(known(tmp_path), item(msgs=[said("a")])) == first
    table = tmp_path / "data" / "invented-names.json"
    assert set(json.loads(table.read_text())) == {str(ANN), str(BEN), "1"}
    assert table.stat().st_mode & 0o077 == 0
    public = known(tmp_path)
    names = [public.invented_name(uid) for uid in range(1000, 1000 + 3 * len(_MOBS))]
    assert len(set(names)) == len(names)


def test_there_are_names_left_when_every_pair_is_taken(tmp_path, monkeypatch):
    monkeypatch.setattr("skyport_bot.public_text._COLOURS", ["Copper"])
    monkeypatch.setattr("skyport_bot.public_text._MOBS", ["Axolotl"])
    public = known(tmp_path)
    assert [public.invented_name(uid) for uid in (1, 2, 1, 3)] == [
        "Copper Axolotl", "Copper Axolotl 2", "Copper Axolotl", "Copper Axolotl 3"
    ]  # fmt: skip


def test_files_stay_on_discord(public):
    out = issue(public, item(msgs=[said("", attachments=[attachment("ann-smith.png")])]))
    assert out.startswith("Attachment\n") and "- image/png, 2 KB" in out and "ann" not in out


def test_when_the_members_cannot_be_read_nothing_is_published(tmp_path):
    async def members():
        raise PublicTextError("cannot read the server's members")

    store = FeedbackStore(tmp_path / "f.jsonl")
    store.add(item())
    sync = IssueSync(store, GitHubIssues("a/b", "t", None), PublicText(tmp_path), members)
    with pytest.raises(GitHubError, match="cannot read"):
        asyncio.run(sync.push(store.items[0]))
    assert len(store.pending_github()) == 1
