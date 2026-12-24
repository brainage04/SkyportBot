# Skyport Minigames Discord layout: proposal

This is a proposal for the server owner to approve, change or reject. Nothing has been applied. The bot has not seen the server yet, so the proposal is a target layout written without the current one. Once the bot is in the server, `skyport-bot inventory` dumps the current layout, and the plan file ([plans/proposal.toml](plans/proposal.toml)) gets `rename_from` entries so that existing channels and roles are reused instead of duplicated. `skyport-bot apply plans/proposal.toml --dry-run` then lists every change for review.

The plan only creates and edits; it deletes nothing. Channels, roles and overwrites it does not name stay as they are.

## Roles

Top to bottom:

| Role | Colour | Shown separately | Permissions | Reason |
| --- | --- | --- | --- | --- |
| Skyport Bot | | | (managed by Discord) | The bot's own role; it must stay above the roles it manages |
| Staff | orange `#e67e22` | yes | Kick, Ban, Timeout, Manage Messages, Manage Threads, Manage Nicknames, Mute, Deafen, Move Members, View Audit Log, Mention @everyone | Moderators. Manage Messages also shows them the feedback commands. |
| Playtester | blue `#3498db` | no | none | Opt-in ping for playtest sessions. Members take it themselves through Onboarding or Channels & Roles, which the owner sets up in Discord's settings. |
| Owner, Operator, Moderator | gold `#ffaa00`, orange `#e67e22`, orange | yes | none | The in-game staff ranks, given and taken by the rank sync in Skyport Minigames (`DiscordSync`). They carry no Discord permission: the manual Staff role still holds the moderation powers. |
| YouTube | red `#ff5555` | yes | none | The in-game YouTuber rank, given and taken by the same sync. |
| MVP++, MVP+, MVP, VIP+, VIP | gold `#ffaa00`, aqua `#55ffff`, aqua, green `#55ff55`, green | no | none | The in-game donator ranks, given and taken by the same sync. They carry no Discord permission: grant channels and perks to them in Discord once the sync runs. |
| @everyone | | | see below | Every member |

The owner needs no role. No Admin role is proposed: Administrator bypasses every channel overwrite, so it should go to nobody unless the owner names a co-owner.

@everyone gets what a member needs to chat, react, post media, start public threads, use commands, polls and voice, and change their nickname. It does not get **Mention @everyone, @here and All Roles**, so no member can ping the whole server, or **Create Private Threads**, which hide a conversation from everyone not invited. The plan sets @everyone's complete permission set, so if @everyone has more today, the dry run lists each removal.

The rank roles are in the plan so that the sync has something to point at: `discord.json` on the game server maps each rank to one of these role ids. Every rank has one, staff ranks included, and a member holds at most one of them: the rank on the game server is the source of truth, and the sync gives the role of the rank a player has and takes every other rank role away. The sync is off until an operator sets `discord_sync 1` and completes that file, so a member who has one of these roles before then keeps it until the sync runs. The manual Staff role is untouched by the sync and stays the moderation role: a Moderator, Operator or Owner gets their rank role beside it, not instead of it.

## Categories and channels

| Category | Channel | Type | Who can post | Reason |
| --- | --- | --- | --- | --- |
| Information | #welcome | text | Staff | Rules, server address, how to join: the first thing a new member reads |
| | #announcements | text | Staff | Server news and playtest calls (pings Playtester) |
| | #changelog | text | Staff | Update notes; the existing changelog webhook keeps posting here |
| Community | #general | text | everyone | Existing channel, moved here |
| | #looking-for-party | text, 10 s slowmode | everyone | Finding people to queue with, kept out of #general |
| | #media | text | everyone | Screenshots and clips |
| Feedback | #feedback | text, 30 s slowmode | everyone | Existing channel, moved here; staff mark messages with **Add to feedback** |
| | #help | text | everyone | Questions about playing, so they do not get lost in #feedback |
| Voice | Lobby, Party 1, Party 2 | voice | everyone | Parties talk while they play |
| Staff | #staff-chat | text | Staff only | Moderation talk; hidden from everyone else |
| | #mod-log | text | Staff only | Target for AutoMod alerts and moderation notes |
| | Staff Voice | voice | Staff only | |

Every channel takes its category's permissions (it shows as synced), so permissions are set in six places, not in each channel.

- **Information**: @everyone may read and react but not post or start threads; Staff may post.
- **Staff**: @everyone cannot see it; Staff can.
- **Community, Feedback, Voice**: no overwrites; the role permissions apply.

#announcements is a text channel. If the server has Community turned on, it can be an announcement channel instead (other servers can follow it); change `type` to `"announcement"` in the plan. A forum for bug reports also needs Community; #feedback stays a text channel so that the bot's export and marking work the same either way.

New categories appear below the existing ones and new channels at the bottom of their category; dragging them into order in Discord afterwards takes a minute and does not change permissions.

## Applying

Only after the owner approves this file, and after the dry run against the live server has been reviewed:

1. `nix run . -- inventory`, then adjust `plans/proposal.toml` with `rename_from` for existing channels and roles.
2. `nix run . -- apply plans/proposal.toml --dry-run` and read every line.
3. In Server Settings, Roles: give the bot's role **Administrator** and drag it to the top. Discord lets a bot grant only permissions it has itself, and the plan grants Ban, Kick and others to Staff; it also edits only roles below the bot's highest role.
4. `nix run . -- apply plans/proposal.toml`. It writes the current layout to `~/.local/state/skyport-bot/backups/` first, asks for confirmation, and stops at the first failure.
5. Take Administrator away from the bot's role again. It keeps the three permissions from the invite.

## Open questions for the owner

- Is Community turned on (needed for announcement and forum channels)?
- Which current channels and roles map to the ones above, and which should stay outside the plan?
- Should staff be called Staff, Moderator or Helper? The name is used in `feedback_roles` too.
- Is the Playtester ping role wanted?
