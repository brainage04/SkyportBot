# SkyportBot

A Discord bot for the Skyport Minigames server. Staff mark chat messages, or write their own text, as feedback items. Each item becomes an issue in a GitHub repo you choose and a line in a JSONL file. The same program exports a channel's history once, dumps the server's roles and channels, and changes the layout to match a plan file.

It runs as a bot account (a Discord application with its own token). It never uses a person's account or client. First-time setup: [SETUP.md](SETUP.md). Proposed server layout: [PROPOSAL.md](PROPOSAL.md).

## Commands

```text
skyport-bot run                        the bot: message commands and /feedback (run this as a service)
skyport-bot check                      log in, list servers, channels and the bot's permissions, log out (also --check)
skyport-bot export CHANNEL [--out F]   read a channel's whole history into feedback items (JSONL)
skyport-bot inventory [--out F]        write roles, categories, channels and overwrites to JSON; read-only
skyport-bot apply PLAN --dry-run       list the changes a plan makes, make none
skyport-bot apply PLAN --dry-run --inventory F   the same against a saved inventory, without Discord
skyport-bot apply PLAN [--yes]         back up the inventory, then make the changes (asks first unless --yes)
skyport-bot sync                       create GitHub issues for items that have none yet (logs in to Discord to read the members)
skyport-bot import FILE --id ID|--all  add items from an export file to the store and GitHub
skyport-bot invite-url APPLICATION_ID [--with-apply]
```

`--config PATH` picks another config.toml. Without installing it, run the commands as `nix run . -- COMMAND` in this directory.

## Feedback in Discord

| Command | What it does |
| --- | --- |
| **Add to feedback** (message, Apps menu) | One message becomes one item |
| **Add to feedback group** (message) | Adds the message to your draft group |
| `/feedback finish [title] [note] [kind]` | Saves your draft group as one item |
| `/feedback draft`, `/feedback cancel` | Lists or drops your draft group |
| `/feedback add text [title] [kind] [attachment]` | Your own text becomes an item |

Replies are ephemeral (only the person who ran the command sees them) and carry the issue link. The bot reacts 📝 on every message it saved. A message that is already in an item or in someone's draft is refused with a pointer to it.

Access has two gates. Discord shows the commands to members with Manage Messages unless Server Settings, Integrations says otherwise. The bot then accepts the server owner, administrators and the roles in `feedback_roles` (or Manage Messages when that list is empty).

## Where items go

- **GitHub issue** in the repo `github_repo` names, labelled `needs-triage` plus `marked`, `submitted` or `exported`, `grouped` for several messages, and `bug`, `suggestion` or `question` when a kind was given. The body quotes each message with its author and time, gives the type and size of each attachment, and ends with who marked it. `@name` and `#123` in Discord text are broken with a zero-width space so that they do not ping GitHub users or link issues.
- **No Discord names in issues.** A person is shown under an invented name such as `Copper Axolotl`, the same one every time. Only `invented-names.json` in the data directory says whose it is. Names inside the text, the title and the note are replaced too: those of the people in the item by any word of their name, and the full names of everyone in the server. The bot reads the member list before each issue and keeps the names of people who leave (`members.json`). When it can't read the list, the item waits. Discord links, ids and e-mail addresses are taken out, and pictures and files stay on Discord. One gap is left: a nickname that people use in chat but that is in nobody's Discord name.
- **feedback.jsonl** in the data directory (`~/.local/state/skyport-bot/` by default), one item per line. It is the record the issues come from: an item whose issue failed stays there with `"github": null`, and the bot retries every 15 minutes. The file on the computer that runs the bot is the one record, so run `import` and `sync` there. Elsewhere they would start a second file. Every change re-reads and rewrites the file under `feedback.jsonl.lock`, so a command run beside the bot loses nothing.

One line, wrapped here:

```json
{"id": "1300000000001", "source": "marked", "marked_at": "2026-01-01T12:05:00Z",
 "marked_by": {"id": 600000000000, "name": "alex", "display_name": "Alex", "bot": false},
 "title": "The bow does no damage in SkyWars", "note": "", "kind": null,
 "messages": [{"message_id": 1300000000000, "channel_id": 1290000000000, "channel_name": "feedback",
   "guild_id": 1280000000000, "author": {"id": 700000000000, "name": "steve", "display_name": "Steve", "bot": false},
   "created_at": "2026-01-01T12:00:00Z", "edited_at": null,
   "link": "https://discord.com/channels/1280000000000/1290000000000/1300000000000",
   "content": "The bow does no damage in SkyWars", "clean_content": "The bow does no damage in SkyWars",
   "attachments": [{"filename": "shot.png", "url": "https://cdn.discordapp.com/...", "content_type": "image/png", "size": 48211}],
   "embeds": 0, "reply_to": null, "mentions": []}],
 "github": {"repo": "example/feedback", "number": 12, "url": "https://github.com/example/feedback/issues/12"}}
```

`source` is `marked` (message commands), `submitted` (`/feedback add`; `message_id` is null and `link` points at the channel) or `export`. Discord signs attachment URLs and they expire; the message link opens the message, which shows fresh ones.

Other files in the data directory: `invented-names.json` and `members.json` (whose invented name is whose, and everyone's Discord names: keep both private), `drafts.json` (open draft groups, kept across restarts), `exports/` (export files), `inventory/` (inventory dumps) and `backups/` (the inventory written before each `apply`).

## Export

`export feedback` (a name, `#name` or an id) reads the channel oldest first. A text channel gives one item per message and one per thread (active and archived public threads); a forum gives one item per post. System messages are skipped. discord.py fetches 100 messages per request and waits out Discord's 429 answers itself (`HTTPClient.request` in `discord/http.py`). The export only reads. If every message comes back without text, the Message Content intent is off and the command says so.

## Layout plans

`inventory` writes the server as JSON; `apply` compares a plan with a fresh inventory and makes only the listed changes. The plan format is in [plans/README.md](plans/README.md), and [plans/proposal.toml](plans/proposal.toml) is the layout from PROPOSAL.md. Nothing is ever deleted. `apply` refuses to start when the dry run has errors (a missing bot permission, a role above the bot's, an unknown role or category, an ambiguous name, announcement or forum channels without Community, a new category or channel hidden from @everyone without an allow for a role the bot holds), writes the inventory to `backups/` before the first change, and stops at the first failed change with how many were made.

## Configuration

`~/.config/skyport-bot/` (or the directory of `--config` / `SKYPORT_BOT_CONFIG`):

| File | Mode | Content |
| --- | --- | --- |
| `token` | 600 | The Discord bot token |
| `github-token` | 600 | Fine-grained GitHub token, Issues read/write on that repo. `GITHUB_TOKEN` overrides it |
| `config.toml` | any | `guild_id`, `feedback_roles`, `github_repo` (needed with a GitHub token), optional `data_dir`, `reaction`. See [config.example.toml](config.example.toml) |

## Deploying

Run `skyport-bot run` as a service on a computer that is always on, under an account that can read the configuration directory and write the data directory. A systemd user service, in `~/.config/systemd/user/skyport-bot.service`:

```ini
[Unit]
Description=Skyport Bot

[Service]
ExecStart=%h/.nix-profile/bin/skyport-bot run
Restart=always
RestartSec=60

[Install]
WantedBy=default.target
```

`nix profile install .` in this directory installs `skyport-bot` to that path. Then run `systemctl --user enable --now skyport-bot`, and `loginctl enable-linger` once so that it runs without a login. Every start is a gateway login, which Discord limits per day, so keep `RestartSec` high.

For a NixOS configuration that builds the bot from its own copy, `scripts/vendor-to-nixos DIRECTORY` copies the committed package there and records the commit in `VERSION`.

## Development

```sh
nix develop -c python -m pytest      # unit tests, no Discord or GitHub needed
nix build                            # the package; its build runs the same tests
```

Dependencies: discord.py 2.6.4 from nixpkgs at the revision in `flake.lock`. Aiohttp comes with it. The tests cover the item format and its JSONL and issue text, drafts, GitHub calls against a fake session, access checks, the invite permissions, the export's grouping, the inventory, plan parsing, the diff, the executor against a fake guild, and the CLI commands that need no Discord.
