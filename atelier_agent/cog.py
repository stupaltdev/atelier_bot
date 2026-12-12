import asyncio
import base64
import io
import os
import re
from pathlib import Path

import discord
from discord.ext import tasks

from .agent_skills import load_skills, skill_dirs, skills_prompt
from .prompt import SYSTEM_PROMPT, build_turn, format_context, format_reply, speaker_label
from .runtime import AgentError, AgentRuntime, RuntimeConfig
from .store import Store, StoredMessage
from .tz import format_local_now, parse_timezone, resolve_tzinfo, suggest_timezones

OPT_IN_NOTICE = (
    "you're opted in: your messages in this server are now part of Atelier's context "
    "(and may be used for training, kept within Atelier). `/agent optout` to stop."
)
OPT_OUT_NOTICE = "you've opted out. `/agent optin` to use Atelier again."
NOT_CONFIGURED = "the owner hasn't set up a model yet"
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_SUMMON_WORDS = 10
MIN_SUMMON_LEN = 2
MAX_SUMMON_LEN = 40
_STRIP_FOR_SUMMON = re.compile(r"https?://\S+|<a?:\w+:\d+>|<@!?\d+>|<@&\d+>|<#\d+>")
NO_MENTIONS = discord.AllowedMentions(
    users=False, roles=False, everyone=False, replied_user=True
)

store: Store | None = None
runtime: AgentRuntime | None = None
_bot: discord.Bot | None = None
_guild_id: int | None = None
_channel_locks: dict[int, asyncio.Lock] = {}


def _channel_lock(channel_id: int) -> asyncio.Lock:
    return _channel_locks.setdefault(channel_id, asyncio.Lock())


def _normalize_summon_word(raw: str) -> str:
    return " ".join(raw.strip().split()).lower()


def _matches_summon_word(content: str, words: list[str]) -> bool:
    if not content or not words:
        return False
    cleaned = " ".join(_STRIP_FOR_SUMMON.sub(" ", content).split())
    if not cleaned:
        return False
    for word in words:
        prefix = r"(?<!\w)" if word[0].isalnum() or word[0] == "_" else ""
        suffix = r"(?!\w)" if word[-1].isalnum() or word[-1] == "_" else ""
        if re.search(prefix + re.escape(word) + suffix, cleaned, re.IGNORECASE):
            return True
    return False


def _data_dir() -> Path:
    return Path(
        os.environ.get("ATELIER_DATA_DIR")
        or Path(__file__).resolve().parent.parent / "data"
    )


def _setting(key: str, env: str) -> str:
    return (store.get_setting(key) or os.environ.get(env) or "").strip()


def _config() -> RuntimeConfig:
    data_dir = str(_data_dir())
    # Rescanned every turn: adding a skill or changing a name/description changes the prompt, which restarts
    # the channel's child. Edits to skill bodies need nothing, load_skill reads them fresh.
    dirs = skill_dirs(data_dir)
    index = skills_prompt(load_skills(dirs))
    return RuntimeConfig(
        provider=_setting("provider", "ATELIER_PROVIDER"),
        model=_setting("model", "ATELIER_MODEL"),
        api_key=_setting("api_key", "ATELIER_API_KEY"),
        exa_api_key=_setting("exa_api_key", "EXA_API_KEY") or None,
        db_path=store.path,
        data_dir=data_dir,
        system_prompt=SYSTEM_PROMPT + ("\n" + index + "\n" if index else ""),
        skill_dirs=dirs,
    )


def _configured(config: RuntimeConfig) -> bool:
    return bool(config.provider and config.model and config.api_key)


def _can_use(member) -> tuple[bool, str]:
    if member is None or getattr(member, "bot", False):
        return False, ""
    guild = getattr(member, "guild", None)
    if guild is None or guild.id != _guild_id:
        return False, ""
    status = store.opt_status(member.id)
    if status == "out":
        return False, ""
    if status is None:
        store.set_opt(member.id, "in")
        return True, OPT_IN_NOTICE
    return True, ""


async def _is_owner(user) -> bool:
    owner = os.environ.get("ATELIER_OWNER_ID", "").strip()
    if owner:
        return str(user.id) == owner
    return await _bot.is_owner(user)


def _discord_name(user) -> str:
    return getattr(user, "global_name", None) or user.name


def _clean_text(text: str, message: discord.Message) -> str:
    transformations = {
        re.escape(f"<#{channel.id}>"): f"#{channel.name}"
        for channel in message.channel_mentions
    }
    for member in message.mentions:
        label = speaker_label(_discord_name(member), member.id, member.name)
        transformations[re.escape(f"<@{member.id}>")] = f"@{label}"
        transformations[re.escape(f"<@!{member.id}>")] = f"@{label}"
    if message.guild is not None:
        for role in message.role_mentions:
            transformations[re.escape(f"<@&{role.id}>")] = f"@{role.name}"
    content = text
    if transformations:
        pattern = re.compile("|".join(transformations))
        content = pattern.sub(lambda m: transformations.get(re.escape(m.group(0)), ""), content)
    return discord.utils.escape_mentions(content)


def _clean_content(message: discord.Message) -> str:
    return _clean_text(message.content, message)


def _content_of(message: discord.Message) -> str:
    content = _clean_content(message)
    for attachment in message.attachments:
        content += f" [attachment: {attachment.filename}]"
    return content


def _stored(message: discord.Message, is_bot: bool = False) -> StoredMessage:
    return StoredMessage(
        id=message.id,
        guild_id=message.guild.id,
        channel_id=message.channel.id,
        channel_name=getattr(message.channel, "name", None) or "unknown",
        author_id=message.author.id,
        author_name=_discord_name(message.author),
        content=_content_of(message),
        created_at=int(message.created_at.timestamp()),
        is_bot=is_bot,
    )


def _split(text: str, limit: int = 2000) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in text.splitlines(keepends=True):
        while len(piece) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece[:limit])
            piece = piece[limit:]
        if current and len(current) + len(piece) > limit:
            chunks.append(current)
            current = ""
        current += piece
    if current:
        chunks.append(current)
    chunks = [c.rstrip("\n") for c in chunks if c.strip()]
    return chunks or [text[:limit]]


def _trim(messages: list[StoredMessage], limit: int) -> list[StoredMessage]:
    total = sum(len(m.content) for m in messages)
    while messages and total > limit:
        total -= len(messages.pop(0).content)
    return messages


async def _read_images(attachments: list[discord.Attachment]) -> list[dict]:
    """Image attachments as core ImageContent dicts. Core downsizes them before they reach the model."""
    images = []
    for attachment in attachments:
        mime = (attachment.content_type or "").split(";")[0].strip()
        if mime not in IMAGE_TYPES or attachment.size > MAX_IMAGE_BYTES:
            continue
        try:
            data = await attachment.read()
        except discord.HTTPException:
            continue
        images.append({"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime})
        if len(images) == MAX_IMAGES:
            break
    return images


async def _run_turn(
    trigger: discord.Message,
    prompt: str,
    author=None,
    notice: str = "",
    attachments: list[discord.Attachment] | None = None,
    reply: str = "",
) -> None:
    author = author or trigger.author
    channel = trigger.channel
    config = _config()
    if not _configured(config):
        await trigger.reply(_with_notice(notice, NOT_CONFIGURED), allowed_mentions=NO_MENTIONS)
        return

    tz_name = store.get_timezone(author.id)
    tz_info = resolve_tzinfo(tz_name) if tz_name else None
    if tz_name and tz_info is None:
        tz_name = None

    async with _channel_lock(channel.id):
        seen = store.last_seen(channel.id)
        # The agent's own replies are already in its session history.
        background = [
            m for m in store.messages_after(channel.id, seen, 40)
            if m.id < trigger.id and not m.is_bot
        ]
        profiles = store.get_profiles({m.author_id for m in background})
        context = format_context(
            _trim(background, 6000),
            tz=tz_info,
            zone_label=tz_name or "UTC",
            profiles=profiles,
        )
        async with channel.typing():
            images = await _read_images(attachments or [])
            turn = build_turn(
                _discord_name(author),
                author.id,
                getattr(channel, "name", None) or "unknown",
                context,
                prompt,
                len(images),
                reply,
                user_tz=tz_name,
                tz=tz_info,
                user_handle=author.name,
            )
            try:
                answer = await runtime.ask(channel.id, config, turn, images)
                store.set_last_seen(channel.id, trigger.id)
            except AgentError as e:
                answer = f"something went wrong: {e}"

    for index, chunk in enumerate(_split(_with_notice(notice, answer))):
        if index == 0:
            await trigger.reply(chunk, allowed_mentions=NO_MENTIONS)
        else:
            await channel.send(chunk, allowed_mentions=NO_MENTIONS)


def _with_notice(notice: str, text: str) -> str:
    return f"{notice}\n\n{text}" if notice else text


async def _replied_to(message: discord.Message) -> discord.Message | None:
    reference = message.reference
    if message.type != discord.MessageType.reply or reference is None or reference.message_id is None:
        return None
    if isinstance(reference.resolved, discord.Message):
        return reference.resolved
    try:
        return await message.channel.fetch_message(reference.message_id)
    except discord.HTTPException:
        return None


class _KeyModal(discord.ui.Modal):
    def __init__(self, title: str, key: str, label: str):
        super().__init__(title=title)
        self.key = key
        self.value = discord.ui.InputText(
            label=label, style=discord.InputTextStyle.long, required=True
        )
        self.add_item(self.value)

    async def callback(self, interaction: discord.Interaction):
        store.set_setting(self.key, self.value.value.strip())
        await interaction.response.send_message(f"{self.key} saved.", ephemeral=True)
        await runtime.shutdown_all()


def setup(bot: discord.Bot) -> None:
    global store, runtime, _bot, _guild_id

    raw_guild = os.environ.get("ATELIER_GUILD_ID", "").strip()
    if not raw_guild.isdigit():
        print("atelier agent: ATELIER_GUILD_ID is not set, agent disabled")
        return

    _bot = bot
    _guild_id = int(raw_guild)
    guild_ids = [_guild_id]
    data_dir = _data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(data_dir / "atelier.sqlite")
    runtime = AgentRuntime()

    @tasks.loop(minutes=1)
    async def _reaper():
        runtime.reap_idle()

    @bot.listen("on_ready")
    async def _start_reaper():
        if not _reaper.is_running():
            _reaper.start()

    @bot.listen("on_message")
    async def _on_message(message: discord.Message):
        if message.guild is None or message.guild.id != _guild_id:
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        if not message.content and not message.attachments:
            return

        is_self = _bot.user is not None and message.author.id == _bot.user.id
        opt_status = None if is_self else store.opt_status(message.author.id)
        if is_self or opt_status == "in":
            if not is_self:
                store.upsert_profile(message.author.id, _discord_name(message.author), message.author.name)
            store.add_message(_stored(message, is_bot=is_self))
        if message.author.bot:
            return

        if _bot.user is None:
            return
        mentioned = _bot.user in message.mentions
        summon_matched = False
        if not mentioned and opt_status != "out":
            summon_matched = _matches_summon_word(
                message.content, store.get_summon_words(message.author.id)
            )
        if not (mentioned or summon_matched):
            return

        parent = await _replied_to(message)

        # Images on the message itself, plus the one it replies to ("@Atelier what is this?" on someone's photo),
        # but only when the parent's author consented: never-users and opted-out members stay out.
        parent_ok = parent is not None and (
            parent.author.id in (message.author.id, _bot.user.id)
            or store.opt_status(parent.author.id) == "in"
        )
        if parent_ok and not parent.author.bot:
            store.upsert_profile(parent.author.id, _discord_name(parent.author), parent.author.name)
        attachments = list(message.attachments) + (list(parent.attachments) if parent_ok else [])
        has_image = any(
            (a.content_type or "").split(";")[0].strip() in IMAGE_TYPES for a in attachments
        )
        raw_prompt = message.content.replace(f"<@!{_bot.user.id}>", "").replace(f"<@{_bot.user.id}>", "")
        prompt = _clean_text(raw_prompt, message).strip()
        if not prompt and not has_image:
            return
        prompt = prompt or "(no text, just the image)"
        reply = ""
        if parent is not None:
            reply = format_reply(
                _discord_name(parent.author),
                parent.author.id,
                _content_of(parent) if parent_ok else None,
                parent.author.id == _bot.user.id,
                author_username=parent.author.name,
            )

        allowed, notice = _can_use(message.author)
        if not allowed:
            await message.reply(OPT_OUT_NOTICE, allowed_mentions=NO_MENTIONS)
            return
        if notice:
            store.upsert_profile(message.author.id, _discord_name(message.author), message.author.name)
            store.add_message(_stored(message))
        await _run_turn(message, prompt, notice=notice, attachments=attachments, reply=reply)

    @bot.listen("on_raw_message_edit")
    async def _on_raw_message_edit(payload: discord.RawMessageUpdateEvent):
        content = payload.data.get("content")
        if content is not None:
            store.edit_message(payload.message_id, content)

    @bot.listen("on_raw_message_delete")
    async def _on_raw_message_delete(payload: discord.RawMessageDeleteEvent):
        store.delete_message(payload.message_id)

    @bot.slash_command(
        name="ask", description="Ask Atelier something", guild_ids=guild_ids
    )
    async def ask(
        ctx: discord.ApplicationContext,
        prompt: discord.Option(str, "What to ask"),
        image: discord.Option(discord.Attachment, "An image for Atelier to look at", required=False),
    ):
        allowed, notice = _can_use(ctx.author)
        if not allowed:
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        if image is not None and (image.content_type or "").split(";")[0].strip() not in IMAGE_TYPES:
            await ctx.respond("that attachment isn't a png, jpeg, gif or webp image", ephemeral=True)
            return
        if image is not None and image.size > MAX_IMAGE_BYTES:
            await ctx.respond("that image is too big (10 MB max)", ephemeral=True)
            return
        with_image = f" [image: {image.filename}]" if image else ""
        author_name = _discord_name(ctx.author)
        store.upsert_profile(ctx.author.id, author_name, ctx.author.name)
        await ctx.respond(
            f"**{author_name}** asked: {prompt}{with_image}"[:2000],
            allowed_mentions=discord.AllowedMentions.none(),
        )
        message = await ctx.interaction.original_response()
        store.add_message(
            StoredMessage(
                id=message.id,
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                channel_name=getattr(message.channel, "name", None) or "unknown",
                author_id=ctx.author.id,
                author_name=author_name,
                content=prompt + with_image,
                created_at=int(message.created_at.timestamp()),
                is_bot=False,
            )
        )
        await _run_turn(
            message, prompt, author=ctx.author, notice=notice, attachments=[image] if image else None
        )

    agent_group = bot.create_group(
        "agent", "Atelier agent settings", guild_ids=guild_ids
    )

    @agent_group.command(name="optin", description="Opt back in to Atelier's context")
    async def agent_optin(ctx: discord.ApplicationContext):
        store.set_opt(ctx.author.id, "in")
        await ctx.respond(
            "you're in. your messages here are part of Atelier's context again.",
            ephemeral=True,
        )

    @agent_group.command(
        name="optout", description="Opt out and delete your stored messages and memories"
    )
    async def agent_optout(ctx: discord.ApplicationContext):
        store.set_opt(ctx.author.id, "out")
        await ctx.respond(
            "you're out. deleted your stored messages, memories, timezone, and summon words. `/agent optin` to come back.",
            ephemeral=True,
        )

    @agent_group.command(name="status", description="Show your Atelier opt status")
    async def agent_status(ctx: discord.ApplicationContext):
        status = store.opt_status(ctx.author.id) or "not set"
        tz = store.get_timezone(ctx.author.id)
        tz_line = f"{tz} ({format_local_now(tz)})" if tz else "not set"
        words = store.get_summon_words(ctx.author.id)
        summon_line = ", ".join(f"`{w}`" for w in words) if words else "none"
        await ctx.respond(
            f"your status: {status}\nyour timezone: {tz_line}\nyour summon words: {summon_line}",
            ephemeral=True,
        )

    summon_group = agent_group.create_subgroup(
        "summon", "Manage your personal summon words"
    )

    async def summon_remove_autocomplete(ctx: discord.AutocompleteContext):
        query = ctx.value.strip().lower()
        words = store.get_summon_words(ctx.interaction.user.id)
        if not query:
            return words[:25]
        return [w for w in words if query in w][:25]

    @summon_group.command(name="list", description="List your personal summon words")
    async def summon_list(ctx: discord.ApplicationContext):
        if store.opt_status(ctx.author.id) == "out":
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        words = store.get_summon_words(ctx.author.id)
        if not words:
            await ctx.respond(
                "you have no summon words set. add one with `/agent summon add`.",
                ephemeral=True,
            )
            return
        await ctx.respond(
            "your summon words: " + ", ".join(f"`{w}`" for w in words),
            ephemeral=True,
        )

    @summon_group.command(name="add", description="Add a word or phrase that summons Atelier for your messages")
    async def summon_add(
        ctx: discord.ApplicationContext,
        word: discord.Option(str, "Word or phrase (2-40 chars, case-insensitive)"),
    ):
        if store.opt_status(ctx.author.id) == "out":
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        normalized = _normalize_summon_word(word)
        if len(normalized) < MIN_SUMMON_LEN or len(normalized) > MAX_SUMMON_LEN:
            await ctx.respond(
                f"summon words must be between {MIN_SUMMON_LEN} and {MAX_SUMMON_LEN} characters.",
                ephemeral=True,
            )
            return
        existing = store.get_summon_words(ctx.author.id)
        if normalized in existing:
            await ctx.respond(f"`{normalized}` is already in your summon words.", ephemeral=True)
            return
        if len(existing) >= MAX_SUMMON_WORDS:
            await ctx.respond(
                f"you can have up to {MAX_SUMMON_WORDS} summon words. remove one first with `/agent summon remove`.",
                ephemeral=True,
            )
            return
        store.add_summon_word(ctx.author.id, normalized)
        await ctx.respond(f"added `{normalized}` to your summon words.", ephemeral=True)

    @summon_group.command(name="remove", description="Remove one of your summon words")
    async def summon_remove(
        ctx: discord.ApplicationContext,
        word: discord.Option(str, "Summon word to remove", autocomplete=summon_remove_autocomplete),
    ):
        if store.opt_status(ctx.author.id) == "out":
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        normalized = _normalize_summon_word(word)
        if not store.remove_summon_word(ctx.author.id, normalized):
            await ctx.respond(f"`{normalized}` wasn't in your summon words.", ephemeral=True)
            return
        await ctx.respond(f"removed `{normalized}` from your summon words.", ephemeral=True)

    @summon_group.command(name="clear", description="Remove all of your summon words")
    async def summon_clear(ctx: discord.ApplicationContext):
        if store.opt_status(ctx.author.id) == "out":
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        count = store.clear_summon_words(ctx.author.id)
        if count == 0:
            await ctx.respond("you didn't have any summon words set.", ephemeral=True)
            return
        await ctx.respond(f"cleared {count} summon word{'s' if count != 1 else ''}.", ephemeral=True)

    async def timezone_autocomplete(ctx: discord.AutocompleteContext):
        return suggest_timezones(ctx.value)

    @agent_group.command(name="timezone", description="View, set, or clear your timezone")
    async def agent_timezone(
        ctx: discord.ApplicationContext,
        zone: discord.Option(
            str,
            "IANA timezone (e.g. America/New_York), UTC offset (e.g. UTC+2), or 'clear'",
            autocomplete=timezone_autocomplete,
            required=False,
        ),
    ):
        if store.opt_status(ctx.author.id) == "out":
            await ctx.respond(OPT_OUT_NOTICE, ephemeral=True)
            return
        if zone is None:
            current = store.get_timezone(ctx.author.id)
            if not current:
                await ctx.respond(
                    "you haven't set a timezone yet. run `/agent timezone` with a zone like "
                    "`America/New_York`, `Europe/London`, or `UTC+2`.",
                    ephemeral=True,
                )
                return
            await ctx.respond(
                f"your timezone is `{current}` ({format_local_now(current)}). "
                "use `/agent timezone clear` to remove it.",
                ephemeral=True,
            )
            return
        if zone.strip().lower() in {"clear", "none", "off", "reset", "remove", "unset"}:
            store.set_timezone(ctx.author.id, None)
            await ctx.respond("cleared your timezone.", ephemeral=True)
            return
        normalized = parse_timezone(zone)
        if normalized is None:
            await ctx.respond(
                f"couldn't recognize `{zone}` as a timezone. try an IANA name like "
                "`America/New_York` or `Europe/London`, or an offset like `UTC+2`.",
                ephemeral=True,
            )
            return
        store.set_timezone(ctx.author.id, normalized)
        await ctx.respond(
            f"timezone set to `{normalized}` ({format_local_now(normalized)}).",
            ephemeral=True,
        )

    admin_group = bot.create_group(
        "agentadmin", "Atelier agent owner dashboard", guild_ids=guild_ids
    )

    async def owner_only(ctx: discord.ApplicationContext) -> bool:
        if await _is_owner(ctx.author):
            return True
        await ctx.respond("owner only", ephemeral=True)
        return False

    @admin_group.command(name="provider", description="Set the LLM provider")
    async def admin_provider(
        ctx: discord.ApplicationContext,
        name: discord.Option(str, "provider name"),
    ):
        if not await owner_only(ctx):
            return
        value = name.strip()
        store.set_setting("provider", value)
        await ctx.respond(f"provider set to {value}", ephemeral=True)
        await runtime.shutdown_all()

    @admin_group.command(name="model", description="Set the LLM model")
    async def admin_model(
        ctx: discord.ApplicationContext,
        name: discord.Option(str, "model name"),
    ):
        if not await owner_only(ctx):
            return
        value = name.strip()
        store.set_setting("model", value)
        await ctx.respond(f"model set to {value}", ephemeral=True)
        await runtime.shutdown_all()

    @admin_group.command(name="apikey", description="Set the LLM API key")
    async def admin_apikey(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        await ctx.send_modal(_KeyModal("Set API key", "api_key", "api key"))

    @admin_group.command(name="exakey", description="Set an optional Exa API key for higher search limits")
    async def admin_exakey(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        await ctx.send_modal(_KeyModal("Set Exa API key", "exa_api_key", "exa api key"))

    @admin_group.command(name="skills", description="List the skills the agent can load")
    async def admin_skills(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        skills = load_skills(skill_dirs(str(_data_dir())))
        lines = [f"**{s.name}**: {s.description}"[:300] for s in skills] or ["no skills installed"]
        lines.append(f"\nadd your own as folders with a SKILL.md in `{_data_dir() / 'skills'}`")
        await ctx.respond("\n".join(lines)[:2000], ephemeral=True)

    @admin_group.command(name="status", description="Show agent configuration and stats")
    async def admin_status(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        config = _config()
        api_key = config.api_key
        stats = store.stats()
        await ctx.respond(
            "\n".join(
                [
                    f"provider: {config.provider or 'not set'}",
                    f"model: {config.model or 'not set'}",
                    f"api key: {'...' + api_key[-4:] if api_key else 'not set'}",
                    f"exa key: {'set' if config.exa_api_key else 'not set (keyless search, rate limited)'}",
                    f"users in: {stats['users_in']}, users out: {stats['users_out']}",
                    f"messages: {stats['messages']}, memories: {stats['memories']}",
                ]
            ),
            ephemeral=True,
        )

    @admin_group.command(name="reset", description="Reset a channel's agent session")
    async def admin_reset(
        ctx: discord.ApplicationContext,
        channel: discord.Option(
            discord.TextChannel, "channel (default: this one)", required=False
        ),
    ):
        if not await owner_only(ctx):
            return
        target = channel or ctx.channel
        await ctx.defer(ephemeral=True)
        await runtime.reset(target.id)
        await ctx.followup.send(f"reset the session for #{target.name}", ephemeral=True)

    @admin_group.command(name="export", description="Export all stored messages")
    async def admin_export(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        data = store.export_jsonl(_guild_id)
        await ctx.respond(
            file=discord.File(io.BytesIO(data), filename="atelier-messages.jsonl"),
            ephemeral=True,
        )
