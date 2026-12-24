# Setting up SkyportBot

These are the steps only the server's owner can do: the Discord application and its token, the invite, and a GitHub token. The bot is a normal bot account. It never logs in as a person. Each step says where its output goes. Do them in order.

## 1. Create the Discord application

In a browser, signed in to Discord as the owner:

1. Open <https://discord.com/developers/applications> and click **New Application**. Name it **Skyport Bot** (members see this name on its messages and in the Apps menu), tick the agreement and click **Create**.
2. **General Information**: copy the **Application ID**. It is not secret; step 3 needs it.
3. **Installation** (left menu):
   - Installation Contexts: untick **User Install**, keep **Guild Install**.
   - Install Link: choose **None**. Discord refuses to make an application private while it has an install link.
   - Click **Save Changes**.
4. **Bot** (left menu):
   - Optionally set the avatar.
   - **Public Bot**: off, so only you can add it to servers.
   - **Requires OAuth2 Code Grant**: off.
   - Privileged Gateway Intents: **Presence Intent** off, **Server Members Intent** on, **Message Content Intent** on. The bot reads the members' names so that it can leave them out of the issues, and the export of #feedback needs Message Content to read message text.
   - Click **Save Changes**.
   - Click **Reset Token**, confirm, and copy the token. Discord shows it once.

## 2. Save the token

In a terminal, paste the token at the prompt. It does not echo and does not go into the shell history:

```sh
(umask 077; mkdir -p ~/.config/skyport-bot; read -rsp 'Bot token: ' t; echo; printf '%s\n' "$t" > ~/.config/skyport-bot/token)
```

The file must stay mode 600. The bot refuses a token file that others can read. Never paste the token into chat, a repo or config.toml. If it leaks, click **Reset Token** again and repeat this step.

## 3. Invite the bot to your server

Open this URL with the Application ID from step 1.2 in place of `APPLICATION_ID`:

```text
https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&permissions=66624&integration_type=0&scope=bot+applications.commands
```

(`nix run . -- invite-url APPLICATION_ID` in this repo prints the same URL.) Choose your server, check that the three permissions below are listed, and click **Authorize**.

`66624` is the sum of the three permission bits the bot needs, from [Discord's permission table](https://discord.com/developers/docs/topics/permissions):

| Permission | Bit | Value | Why |
| --- | --- | --- | --- |
| Add Reactions | `1 << 6` | 64 | The 📝 reaction on a message marked as feedback |
| View Channels | `1 << 10` | 1024 | See the channels it reads and reacts in |
| Read Message History | `1 << 16` | 65536 | The #feedback export; Discord also requires it to react |

Scopes: `bot` adds the bot user, `applications.commands` lets it register the **Add to feedback** commands and `/feedback`. Replies to commands need no permission (they are interaction responses). The bot gets no Send Messages, Manage Messages or Administrator.

The layout `apply` (PROPOSAL.md) needs two more permissions, Manage Channels (`1 << 4`) and Manage Roles (`1 << 28`). Add them only when you approve a layout, by giving the bot's role those permissions in Server Settings, Roles. PROPOSAL.md, "Applying", has the details.

## 4. Check the login

```sh
nix run . -- check
```

It logs in, prints the servers it is in, the bot's role and permissions, and every channel with what the bot can do there (`V` view, `H` read history, `R` react), then logs out. No message is sent and nothing changes.

## 5. Write config.toml

```sh
cp config.example.toml ~/.config/skyport-bot/config.toml
```

Edit it:

- `guild_id`: the server id from the `check` output. It may stay unset while the bot is in only that server.
- `feedback_roles`: the role names (or ids) of the staff who may mark feedback, for example `["Staff"]`. Leave it empty to allow everyone with Manage Messages.
- `github_repo`: the repo that gets the issues, as `owner/name`.

## 6. Create the GitHub token for the issues

Each feedback item becomes an issue in the repo `github_repo` names. The issues quote members' messages without their Discord names (README.md, "Where items go"). The bot needs a token that can do only that:

1. Open <https://github.com/settings/personal-access-tokens/new> (a fine-grained token).
2. Token name `SkyportBot issues`. Resource owner: the owner of the repo. Pick an expiration.
3. `Repository access`: `Only select repositories`, then that repo.
4. Permissions, `Repository permissions`: **Issues: Read and write**. GitHub adds Metadata: Read-only by itself. Nothing else.
5. **Generate token** and save it like the bot token:

```sh
(umask 077; read -rsp 'GitHub token: ' t; echo; printf '%s\n' "$t" > ~/.config/skyport-bot/github-token)
```

Without this file the bot still works: items wait in `feedback.jsonl`, and the bot creates their issues every 15 minutes once the token exists. When the token expires, the log shows `GitHub answered 401`; make a new one the same way.

## 7. Run the one-off #feedback export

```sh
nix run . -- export feedback
```

It reads the whole channel, oldest first, and writes one item per message and one per thread to `~/.local/state/skyport-bot/exports/feedback-<time>.jsonl`. It only reads. Nothing is posted or changed. To file chosen items as issues, run `skyport-bot import FILE --id ITEM` on the computer that runs the bot, so that its `feedback.jsonl` stays the one record.

## 8. Start the bot

On the computer that will run the bot, put `token`, `github-token` and `config.toml` in `~/.config/skyport-bot/`. The two token files must stay mode 600. Then set up the service as README.md, "Deploying", describes and read its log:

```sh
systemctl --user enable --now skyport-bot
journalctl --user -u skyport-bot -n 20
```

The log ends with `ready as Skyport Bot#… in <your server>; 3 commands registered`.

## 9. Choose who sees the commands

The commands are registered with Manage Messages as their default permission, so at first only members with Manage Messages (and administrators) see them. To show them to a staff role without that permission: Server Settings, **Integrations**, **Skyport Bot**, then add the role under each command, or for all commands at once. The bot checks again when a command runs: it accepts the server owner, administrators and the `feedback_roles` from config.toml (Manage Messages when that list is empty).

## Using it

- Right-click a message (long-press on the phone), **Apps**, **Add to feedback**: one message becomes one item. The bot replies only to you, with the issue link, and reacts 📝 on the message.
- **Add to feedback group** on several messages, then `/feedback finish` (optional title, note and kind): they become one item. `/feedback draft` lists the draft; `/feedback cancel` drops it.
- `/feedback add text:…` (optional title, kind and an attachment): your own text becomes an item.
