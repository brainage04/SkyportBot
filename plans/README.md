# Plan files

A plan is a TOML file that lists roles, categories and channels the way they should be. `skyport-bot apply PLAN --dry-run` prints what it would change; `skyport-bot apply PLAN` changes it. Only what the plan lists changes, and only the fields it lists; roles, channels, fields and overwrites it does not mention stay as they are. Nothing is ever deleted.

## Roles

```toml
[[roles]]
name = "Staff"                 # matched by name; created when missing
rename_from = "Moderator"      # optional: match this existing role and rename it to name
id = "123456789012345678"      # optional: match by id when two roles share a name
color = "#e67e22"              # or "none"
hoist = true                   # shown separately in the member list
mentionable = false
permissions = ["kick_members", "manage_messages"]   # the role's complete permission set

[[roles]]
name = "@everyone"             # the base role; only permissions can change
permissions = ["view_channel", "send_messages"]
```

New roles are created just above @everyone, in plan order, so the first one listed ends up highest of them. Existing roles keep their position. Roles that belong to a bot or an integration cannot be edited.

## Categories

```toml
[[categories]]
name = "Staff"
[[categories.overwrites]]
target = "@everyone"
deny = ["view_channel"]
[[categories.overwrites]]
target = "Staff"
allow = ["view_channel"]
```

## Channels

```toml
[[channels]]
name = "feedback"              # text, announcement and forum names: lower case, no spaces
type = "text"                  # text (default), announcement, forum, voice, stage
category = "Feedback"          # a category in the server or the plan; "" for none
topic = "Ideas and bugs"       # text, announcement and forum only
slowmode = 30                  # seconds, text, announcement and forum only
nsfw = false
sync_permissions = true        # same overwrites as the category (excludes overwrites below)

[[channels]]
name = "staff-chat"
[[channels.overwrites]]
target = "Staff"
allow = ["view_channel"]
[[channels.overwrites]]
target = "member:234567890123456789"   # one member, by id
allow = ["manage_messages"]
[[channels.overwrites]]
target = "Helpers"             # allow and deny both empty: remove this overwrite
```

`rename_from` and `id` work as for roles. A channel is matched by name among channels of the same kind (text and announcement count as one kind); when several share the name, the one in the plan's category wins, otherwise the plan needs an `id`.

A new channel in a category gets the category's overwrites (as the category will be after the plan), so it shows as synced, unless the plan lists its own overwrites. Announcement and forum channels need Community turned on in the server.

## Overwrites

Each overwrite names a target (`@everyone`, a role name from the server or the plan, `role:<id>` or `member:<id>`) and the permissions it allows and denies; permissions it leaves out inherit. Listing a target replaces that target's overwrite; other targets stay. Changing a category's overwrites through the API does not carry over to its synced channels, so the dry run warns about each synced channel the plan does not list with `sync_permissions = true`.

## Permission names

Discord's names in lower case, as the inventory shows them: `view_channel`, `send_messages`, `manage_roles`, `use_external_emojis` and so on. discord.py's spellings (`read_messages`, `external_emojis`, `manage_permissions`) are accepted too. An unknown name is an error.

## What the bot needs for apply

Manage Roles for roles and overwrites, Manage Channels for categories and channels. Discord also lets a bot grant or deny only permissions it has itself and edit only roles below its own highest role. The dry run checks all three against the inventory and lists what is missing. It also refuses a new category or channel that denies View Channel to @everyone without allowing a role the bot holds, unless the bot has Administrator; add an overwrite for the bot's role to such a plan.
