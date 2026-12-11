# Atelier Agent

Atelier is a bring-your-own-key chatbot for the Atelier friend group, added to the existing py-cord bot.
The Discord side is Python; each channel gets a private `pi --mode rpc` child process from
[punch-bot/core](https://github.com/punch-bot/core) (`@punch-bot/cli` 1.5.3). The model only has
`web_search`, `load_skill` and server memory (`remember`, `forget`, `recall_memory`, `search_messages`).
No files, no shell. It can read images and sees the message being replied to.

## Setup

1. Node >= 22.13, Python >= 3.11.
2. Python deps: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. Pi runtime: `cd atelier_agent/pi && npm install --ignore-scripts`.
4. In the Discord developer portal, enable the **Message Content** and **Server Members** privileged
   intents for the bot.
5. Copy `.env.example` to `.env` and fill it in:
   - `DISCORD_TOKEN`, `ATELIER_GUILD_ID` (required), `ATELIER_OWNER_ID` (optional)
   - `ATELIER_DATA_DIR` (optional, default `./data`)
   - `ATELIER_RANDOM_REPLY_ODDS` (optional, default 500; `0` turns random replies off)
   - `ATELIER_PROVIDER` / `ATELIER_MODEL` / `ATELIER_API_KEY` / `EXA_API_KEY` (optional fallbacks)
6. Run: `set -a && . ./.env && set +a && .venv/bin/python bot.py` (nothing loads `.env` automatically).

## Using it

- `/ask prompt:... [image:...]`, or mention the bot, or reply to one of its messages.
- Images: attach up to 4 (png/jpeg/gif/webp, 10 MB each) to the message, or mention the bot in a reply to a message
  with images. The model needs image input (e.g. DeepSeek V4.1 Flash); core resizes large images.
- Replies: when you reply to a message and mention the bot, it sees that message too. Messages from people who
  haven't opted in stay hidden (same for their images).
- Random replies: about 1 in 500 messages from opted-in members get a reply even without a ping (set
  `ATELIER_RANDOM_REPLY_ODDS` to change N, `0` disables). It never opts anyone in and stays silent until a model is set up.
- `/agent optin`, `/agent optout`, `/agent status`.
- First use opts a member in automatically. Opted-out members are not stored and cannot use the bot.

## Owner dashboard

`/agentadmin` (ephemeral, owner only):

- `provider name:...` / `model name:...` / `apikey` / `exakey` (optional: search works keyless via Exa's MCP endpoint, a key only raises rate limits)
- `status` (provider, model, key tail, exa key, stats)
- `skills` (installed skills)
- `reset channel:...` (fresh session for a channel)
- `export` (download every stored message as `atelier-messages.jsonl`)

Changing provider, model or keys stops every child process (including one mid-turn) so the next turn uses the new config.
Keys are stored in plain text in `data/atelier.sqlite` and the private `data/pi/agent/auth.json` (mode 0600).

## Skills

Skills are folders with a `SKILL.md` (frontmatter `name:` matching the folder, and a one-line `description:`),
plus optional `.md`/`.txt` reference files. Their names and descriptions go into the system prompt; the model
loads one with the `load_skill` tool when a message matches. `load_skill` can only read `.md`/`.txt` files
inside skill folders, nothing else on disk.

- Bundled: `atelier_agent/skills/` (ships `slang`: AAVE grammar and words, queer/ballroom/drag slang).
- Your own: `data/skills/<name>/SKILL.md` (or under `ATELIER_DATA_DIR`). Same name overrides a bundled skill.
- `/agentadmin skills` lists what's installed. New skills apply on the next turn, no restart needed.

## Privacy model

- Opt-in by use. Only members who used the agent have their messages stored.
- Opting out deletes that member's stored messages and memories, and blocks further use.
- All data stays local in `data/atelier.sqlite` (gitignored). Nothing is sent anywhere except the
  configured model provider and Exa, when `web_search` is used.
- Sessions are compacted at ~100k context tokens.
