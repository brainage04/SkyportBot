import json

import pytest
from fakes import attachment, message, user

from skyport_bot.feedback import (
    BODY_LIMIT,
    DraftStore,
    FeedbackItem,
    FeedbackStore,
    Person,
    default_title,
    issue_body,
    issue_labels,
    issue_title,
    neutralise,
    read_jsonl,
    source_from_message,
)
from skyport_bot.public_text import PublicText

MARKER = Person(1, "robin", "Robin")


@pytest.fixture
def public(tmp_path):
    text = PublicText(tmp_path / "data")
    text.remember_members([])
    return text


def item(iid="900", source="marked", msgs=None, **kw):
    msgs = msgs or [source_from_message(message(10, "The bow does no damage in SkyWars"))]
    return FeedbackItem(iid, source, MARKER, "2026-11-02T03:04:05Z", default_title(msgs), msgs, **kw)


def test_source_keeps_author_channel_link_text_attachments():
    src = source_from_message(
        message(10, "lag in bedwars", author=user(7, "steve", "Steve"), attachments=[attachment()], reply_to=9)
    )
    assert src.author == Person(7, "steve", "Steve", False)
    assert (src.channel_id, src.channel_name, src.guild_id) == (50, "feedback", 1000)
    assert src.link == "https://discord.com/channels/1000/50/10"
    assert src.content == "lag in bedwars"
    assert src.created_at == "2026-11-01T12:00:00Z"
    assert src.attachments[0].url.startswith("https://cdn.discordapp.com/")
    assert src.reply_to == 9


def test_default_title_cuts_long_text_and_falls_back_to_attachment():
    long = source_from_message(message(1, "word " * 40))
    assert len(default_title([long])) == 80
    assert default_title([long]).endswith("\N{HORIZONTAL ELLIPSIS}")
    pic = source_from_message(message(2, "", attachments=[attachment()]))
    assert default_title([pic]) == "Attachment from Player"


def test_jsonl_round_trip(tmp_path):
    store = FeedbackStore(tmp_path / "feedback.jsonl")
    original = item(kind="bug", note="seen twice")
    store.add(original)
    again = read_jsonl(tmp_path / "feedback.jsonl")
    assert again == [original]
    line = (tmp_path / "feedback.jsonl").read_text().splitlines()[0]
    assert json.loads(line)["messages"][0]["author"]["name"] == "player"


def test_store_rejects_duplicate_id_and_finds_messages(tmp_path):
    store = FeedbackStore(tmp_path / "f.jsonl")
    store.add(item())
    with pytest.raises(ValueError):
        store.add(item())
    assert store.find_message(10).id == "900"
    assert store.find_message(11) is None
    assert [i.id for i in store.pending_github()] == ["900"]
    store.set_github("900", {"repo": "a/b", "number": 1, "url": "u"})
    assert FeedbackStore(tmp_path / "f.jsonl").pending_github() == []


def test_two_processes_writing_keep_both_items(tmp_path):
    bot, cli = FeedbackStore(tmp_path / "f.jsonl"), FeedbackStore(tmp_path / "f.jsonl")
    bot.add(item("1"))
    cli.add(item("2", msgs=[source_from_message(message(11, "other"))]))
    bot.set_github("1", {"repo": "a/b", "number": 1, "url": "u"})
    assert [(i.id, i.github is not None) for i in cli.items] == [("1", True), ("2", False)]


def test_drafts_survive_restart_and_sort_by_time(tmp_path):
    drafts = DraftStore(tmp_path / "drafts.json")
    key = DraftStore.key(1000, 1)
    assert drafts.add(key, source_from_message(message(12, "second", minute=5))) == 1
    assert drafts.add(key, source_from_message(message(11, "first", minute=1))) == 2
    reopened = DraftStore(tmp_path / "drafts.json")
    assert [m.message_id for m in reopened.get(key)] == [11, 12]
    assert reopened.contains(12) == key
    assert [m.content for m in reopened.pop(key)] == ["first", "second"]
    assert DraftStore(tmp_path / "drafts.json").get(key) == []


def test_neutralise_stops_github_pings_and_issue_links():
    out = neutralise("@robin see #12, mail a@b.c, C# rocks")
    assert "@robin" not in out and "#12" not in out
    assert "C# rocks" in out


def test_issue_body_lists_everything_an_agent_needs(public):
    msgs = [
        source_from_message(message(10, "first line\nsecond line", attachments=[attachment(size=3 * 1024 * 1024)])),
        source_from_message(message(11, "@someone agrees", author=user(8, "alex"), minute=2)),
    ]
    msgs[1].edited_at = "2026-11-01T13:00:00Z"
    it = item(msgs=msgs, note="group of two", kind="bug")
    body = issue_body(it, public.replacer(it))
    assert f"1/2 **{public.invented_name(7)}**, 2026-11-01 12:00:00 UTC" in body
    assert f"2/2 **{public.invented_name(8)}**, 2026-11-01 12:02:00 UTC, edited 2026-11-01 13:00:00 UTC" in body
    assert "> first line\n> second line" in body
    assert "- image/png, 3.0 MB" in body
    assert "> @[name] agrees" in body
    assert "Note: group of two" in body
    assert f"Marked by **{public.invented_name(1)}**, 2026-11-02 03:04:05 UTC." in body
    assert issue_labels(it) == ["needs-triage", "marked", "grouped", "bug"]
    assert issue_title(it, public.replacer(it)) == "first line second line"


def test_submitted_and_exported_items_render(public):
    sub = item(source="submitted")
    sub.messages[0].message_id = None
    sub.messages[0].link = "https://discord.com/channels/1000/50"
    assert f"Submitted by **{public.invented_name(1)}**" in issue_body(sub, public.replacer(sub))
    assert issue_labels(sub) == ["needs-triage", "submitted"]

    exp = FeedbackItem("export-10", "export", None, "2026-11-02T00:00:00Z", "t", item().messages)
    assert "Exported from Discord, 2026-11-02 00:00:00 UTC." in issue_body(exp, public.replacer(exp))
    assert issue_labels(exp) == ["needs-triage", "exported"]


def test_body_is_cut_below_github_limit(public):
    huge = [source_from_message(message(i, "x" * 4000, minute=i % 60)) for i in range(20)]
    it = item(msgs=huge)
    body = issue_body(it, public.replacer(it))
    assert len(body) <= BODY_LIMIT
    assert body.endswith("the full text is in the bot's feedback.jsonl)*")
