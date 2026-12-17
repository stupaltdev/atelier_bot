# Nib (formerly Atelier Bot)

Nib is a bring-your-own-key chatbot for the Atelier friend group, added to the existing py-cord bot.
The Discord side is Python; each channel gets a private `pi --mode rpc` child process from
[punch-bot/core](https://github.com/punch-bot/core) (`@punch-bot/cli` 1.5.3, `--thinking low`). The model only has
`web_search`, `web_fetch`, `load_skill`, `react`, server memory (`remember`, `forget`, `recall_memory`, `search_messages`), `send_file`, `render_screenshot`, `run_shell`, `codemode` (sandboxed QuickJS tool batching), `start_coding_task` and `start_website_task` (background jobs, below), and the website tools below.
No general filesystem or code execution access. It can read images, sees reactions and the message being replied to, and can react to messages.

## Setup

1. Node >= 22.13, Python >= 3.11.
2. Python deps: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. Pi runtime: `cd atelier_agent/pi && npm install --ignore-scripts`.
4. In the Discord developer portal, enable the **Message Content** and **Server Members** privileged
   intents for the bot.
5. Copy `.env.example` to `.env` and fill it in:
   - `DISCORD_TOKEN`, `ATELIER_GUILD_ID` (required), `ATELIER_OWNER_ID` (optional), `ATELIER_ADMIN_IDS` (optional comma-separated user IDs)
   - `ATELIER_DATA_DIR` (optional, default `./data`)
   - `ATELIER_PROVIDER` / `ATELIER_MODEL` / `ATELIER_API_KEY` / `EXA_API_KEY` (optional fallbacks)
6. Run: `set -a && . ./.env && set +a && .venv/bin/python bot.py` (nothing loads `.env` automatically).

## Using it

- `/ask prompt:... [image:...]`, or mention the bot (including replies with reply-ping enabled), or use one of your personal summon words. Silent replies to the bot (reply-ping off) do not trigger it unless a summon word is present. Messages that ping @everyone, @here or a role are ignored (summon words too) unless they also mention the bot directly or reply-ping it. Pinging the bot's own role (the one Discord creates for it, often with the same name) counts as mentioning the bot.
- Images: attach up to 4 (png/jpeg/gif/webp, 10 MB each) to the message, or mention the bot in a reply to a message
  with images. The model needs image input (e.g. DeepSeek V4.1 Flash); core resizes large images.
- Replies: when you reply to a message and mention the bot (or use a summon word), it sees that message too. Messages from people who
  haven't opted in stay hidden (same for their images).
- `/agent optin`, `/agent optout`, `/agent status`, `/agent timezone`, `/agent summon add|remove|list|clear`, `/agent jobs`, `/agent canceljob`.
- First use opts a member in automatically. Opted-out members are not stored and cannot use the bot.

## Admin dashboard

`/agentadmin` (ephemeral, owner + delegated Nib admins):

- `provider name:...` / `model name:...` / `apikey` / `exakey` (optional: search works keyless via Exa's MCP endpoint, a key only raises rate limits)
- `status` (provider, model, key tail, exa key, jev status & 24h stats, admin count, stats including dreams & reactions)
- `jev` (configure TypeSafe's Jev System One reaction spotter: API key, model, mode `on`/`shadow`/`off`, daily call limit, base URL)
- `skills` (installed skills)
- `dream [channel:...] [compact:...]` (run a silent memory-consolidation dream pass now, optionally compacting afterward)
- `reset channel:...` (fresh session for a channel)
- `export` (download every stored message as `atelier-messages.jsonl`)
- `admins add|remove|clear` (owner only: delegate or revoke `/agentadmin` access for contributors) and `admins list` (owner + admins)

Changing provider, model or keys stops every child process (including one mid-turn) so the next turn uses the new config.
Keys are stored in plain text in `data/atelier.sqlite` and the private `data/pi/agent/auth.json` (mode 0600).


## Downloadable files

Ask Nib for a download (for example, a code file, text file, SVG, or a file from a saved website).
Nib uses `send_file` to attach it to its reply in the current channel, with or without reply text.
It can attach up to 10 files per turn, with an 8 MiB limit per file and 8 MiB total.

## Restricted shell

`run_shell(command, timeout_ms?)` runs allowlisted system utilities in a workspace shared by turns in
the same Discord channel (`<data_dir>/shell/<channel_id>`), separate from bot data, sites, and jobs.
For example, use `echo hello | tr a-z A-Z` or `seq 1 5 | wc -l`. Commands accept quoted arguments
and up to six pipe stages, but run without a shell, inherited credentials, or networking. They do not
support interpreters, redirection, variables, command substitution, absolute paths, parent traversal,
or filesystem links. Only one file-modifying command is allowed per pipeline.

The workspace is capped at 100 entries and 10 MiB. Calls time out after 5 seconds by default
(100–10,000 ms configurable), and combined output is capped at 16 KiB. Background workers don't get this tool.
Execution requires 64-bit x86 or ARM Linux with Landlock ABI 3 or later and `libseccomp.so.2`
available; if the sandbox cannot be applied the command does not run. Individual utilities must
be installed in `/usr/bin`. The Docker image includes the supporting packages.

## Background jobs

When someone asks for code bigger than a quick snippet, Nib calls `start_coding_task` and replies that it's on it.
After that turn, the bot starts a separate `pi` worker process for the job, outside the channel's lock. Nib keeps
chatting in every channel while the job runs. When the worker finishes, the bot replies to the message that asked for
the job, with the worker's summary and the files attached. A flat set of up to 10 files goes as individual attachments.
Anything nested or bigger goes as one zip, within 8 MiB. Nib hears about the finished job on that channel's next turn,
so a follow-up ("add X to that") can pass `continue_job` and start from the earlier job's files.

- Workers write files only: `list_files`, `read_file`, `write_file`, `edit_file`, `delete_file`, plus `web_search`,
  `web_fetch`, `load_skill`, `render_screenshot` (browserless static HTML/CSS/SVG screenshots + layout measurements via `blitz-py`),
  and `codemode` (sandboxed QuickJS tool batching).
  They cannot run, install, or execute project code, and every path stays inside the job's workspace,
  `<data_dir>/jobs/<id>/work` (max 200 files, 1 MiB each, 20 MiB total).
- At most 5 jobs run at once, one per turn, each up to 30 minutes.
- `/agent jobs` lists running jobs. `/agent canceljob id:...` cancels one (the requester or a Nib admin).
- A bot restart can't resume a running job, so the bot replies to the requester that it was cut off.

Website builds work the same way. For a new site or a full rework, Nib calls `start_website_task` with the site name
and a brief. The worker starts from a copy of the saved site, if one exists. When the job succeeds, its workspace
replaces `<data_dir>/websites/<name>`, so a failed or cancelled job leaves the saved site unchanged, and if Cloudflare
Pages is configured the bot publishes it automatically right away and includes the live link in the reply (no
confirmation needed). The reply has no attachments. While a website job runs, `create_website` and
`update_website_file` refuse to touch that site. Small edits still use `update_website_file` directly (which also
publishes automatically by default).

## Website publishing

Nib can build static websites in channel with `create_website`, edit them with `update_website_file`, or build/rework them in the background with `start_website_task`. All three automatically publish to Cloudflare Pages right away when configured (no confirmation prompt); `publish_website` stays available to republish an existing saved site on demand. Workspaces live in `<data_dir>/websites/<site-name>`; every publish bundles all saved sites into one Cloudflare Pages project so existing sites stay live at `/<site-name>/`.

Configure publishing with `/agentadmin pages` (or the `.env` fallback keys in `.env.example`):

- `CLOUDFLARE_ACCOUNT_ID` and a `CLOUDFLARE_API_TOKEN` with **Pages Write**
- `ATELIER_PAGES_PROJECT` (default `atelier-nib-sites`), created automatically if missing
- optional `ATELIER_PAGES_DOMAIN`, one custom subdomain such as `sites.example.com`

The token stays server-side in the bot settings/environment and is redacted from child-process stderr. To use a domain whose DNS lives in another Cloudflare account, create a `CNAME` for the subdomain there pointing at `<project>.pages.dev`; the Pages account validates and serves it once `/agentadmin pages` saves the same hostname. A URL looks like `https://sites.example.com/my-site/`.

Run the publisher tests with `cd atelier_agent/pi && npm test`.

## Skills

Skills are folders with a `SKILL.md` (frontmatter `name:` matching the folder, and a one-line `description:`),
plus optional `.md`/`.txt` reference files. Their names and descriptions go into the system prompt; the model
loads one with the `load_skill` tool when a message matches. `load_skill` can only read `.md`/`.txt` files
inside skill folders, nothing else on disk.

- Bundled: `atelier_agent/skills/` (ships `atelier`: Atelier server lore, members, projects, culture, design references, and house slang; and `astral-design`: frontend design, implementation, and visual review workflow using `render_screenshot`).
- Your own: `data/skills/<name>/SKILL.md` (or under `ATELIER_DATA_DIR`). Same name overrides a bundled skill.
- `/agentadmin skills` lists what's installed. New skills apply on the next turn, no restart needed.

## Logs

- pi session transcripts are JSONL files: `<data_dir>/pi/sessions/<channel_id>/*.jsonl` for channel sessions and
  `<data_dir>/jobs/<job_id>/session/*.jsonl` for background jobs. `/agentadmin reset channel:...` deletes a channel's
  session directory. Render one with `atelier_agent/pi/node_modules/.bin/pi --export <file>`.
- pi stderr diagnostics are kept in memory (last 40 lines, shown on process exit errors). Set `ATELIER_PI_LOG` to a
  file path to also append them there, tagged `[channel:<id>]` or `[job:<id>]`, scrubbed of secrets and rotated once
  at 5 MiB to `<path>.1`.
- Chat turns abort with "the model got stuck in a repetition loop" on repeated output, and "the model hit its reasoning
  budget" when thinking exceeds its cap. A coding worker that hits the reasoning budget is retried once with a note to
  write files incrementally instead of drafting them in its head.

## Privacy model

- Opt-in by use. Only members who used the agent have their messages stored, and only in public channels (where `@everyone` has View Channel and Read Message History; private channels and private threads are never indexed, and any previously stored rows for channels that are non-public or become private are purged automatically). Memory saving (`remember`) and dreaming are also disabled in private channels so private context cannot leak into shared server memory.
- Opting out deletes that member's stored messages, memories, reactions, timezone, and summon words, and blocks further use.
- All data stays local in `data/atelier.sqlite` (gitignored). Nothing is sent anywhere except the
  configured model provider, Exa when `web_search` is used, and the target host when `web_fetch` fetches a public URL.
- **Dreaming & compaction:** Before a channel session compacts at ~100k context tokens (or via `/agentadmin dream`), the agent runs a silent dream turn to deduplicate and consolidate durable member/server facts into SQLite `memories`, then compacts with Atelier-focused instructions. Relevant consolidated memories are automatically surfaced in background turn context so the agent doesn't rely solely on static skill files.
- **Reactions, Jev & clockboard (`⏰`):** Opted-in members' reactions are tracked and shown in turn context; the agent can react via `react` (reserving `⏰` sparingly for top-tier clockboard messages), can join in on other members' reactions without replying in chat (with per-channel cooldown, ignoring reactions on its own messages), and uses `[NO_REPLY]` to suppress reply text while still applying queued reactions and, on regular turns, delivering queued files. When TypeSafe's Jev is configured (`/agentadmin jev` or `TYPESAFE_API_KEY` / `JEV_*` env vars), Jev evaluates small truncated batches of opted-in public messages via `POST /v1/systemone` (`noul` + `choice` questions) and nominates standout candidates to Nib's stateless overflow reaction lane; Nib picks an emoji reflecting its own thoughts or outputs `[NO_REPLY]` to turn down false alarms.
