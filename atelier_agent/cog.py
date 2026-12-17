import asyncio
import base64
import io
import json
import os
import re
import shutil
import time
import zipfile
from collections import OrderedDict
from pathlib import Path

import discord
from discord.ext import tasks

from .agent_skills import load_skills, skill_dirs, skills_prompt
from .jev import (
    DEFAULT_BASE_URL as JEV_DEFAULT_BASE_URL,
    DEFAULT_BATCH_WAIT_SECONDS,
    DEFAULT_DAILY_CALL_LIMIT,
    DEFAULT_MAX_CHARS_PER_MESSAGE,
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_MODEL as JEV_DEFAULT_MODEL,
    JevConfig,
    evaluate_batch as jev_evaluate_batch,
)
from .prompt import (
    AUTONOMOUS_REACTION_REMINDER,
    NO_REPLY_TOKEN,
    SYSTEM_PROMPT,
    build_autonomous_reaction_prompt,
    build_reaction_prompt,
    build_turn,
    build_worker_prompt,
    format_context,
    format_job_notes,
    format_memories,
    format_reactions,
    format_reply,
    speaker_label,
)
from .runtime import JOB_CANCELLED, REACTION_TIMEOUT, AgentError, AgentRuntime, RuntimeConfig, scrub_secrets
from .store import MAX_ACTIVE_JOBS, CodingJob, PendingFile, PendingReaction, Store, StoredMessage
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
MAX_REPLY_CHUNKS = 2
REACTION_COOLDOWN_SECONDS = 180
REACTION_MAX_AGE_SECONDS = 30 * 60
REACTION_ENGAGED_CAP = 500
MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_JOB_NOTES = 5
MAX_CHANNEL_CONCURRENCY = 5
OVERFLOW_BOT_MSG_CAP = 200
PUBLISH_TIMEOUT = 60
_NO_REPLY_RE = re.compile(re.escape(NO_REPLY_TOKEN), re.IGNORECASE)
_STRIP_FOR_SUMMON = re.compile(r"https?://\S+|<a?:\w+:\d+>|<@!?\d+>|<@&\d+>|<#\d+>")
NO_MENTIONS = discord.AllowedMentions(
    users=False, roles=False, everyone=False, replied_user=True
)

store: Store | None = None
runtime: AgentRuntime | None = None
_bot: discord.Bot | None = None
_guild_id: int | None = None
_channel_locks: dict[int, asyncio.Lock] = {}
_channel_overflow_sems: dict[int, asyncio.Semaphore] = {}
_overflow_bot_msgs: OrderedDict[int, None] = OrderedDict()
_typing_counts: dict[int, int] = {}
_typing_events: dict[int, asyncio.Event] = {}
_typing_tasks: dict[int, asyncio.Task] = {}
_publish_lock: asyncio.Lock | None = None
_turn_seq = 0
_reaction_cooldowns: dict[int, float] = {}
_reaction_engaged: OrderedDict[int, float] = OrderedDict()
_jev_buffers: dict[int, list[StoredMessage]] = {}
_jev_tasks: dict[int, asyncio.Task] = {}
# Finished coding jobs the channel's agent hears about on its next turn.
_job_notes: dict[int, list[str]] = {}
_job_tasks: set[asyncio.Task] = set()
_interrupted_jobs: list[CodingJob] = []


def _strip_no_reply(text: str) -> str:
    return _NO_REPLY_RE.sub("", text).strip()


def _channel_lock(channel_id: int) -> asyncio.Lock:
    return _channel_locks.setdefault(channel_id, asyncio.Lock())


def _overflow_sem(channel_id: int) -> asyncio.Semaphore:
    return _channel_overflow_sems.setdefault(
        channel_id, asyncio.Semaphore(max(1, MAX_CHANNEL_CONCURRENCY - 1))
    )


def _next_turn_slot(trigger_id: int) -> str:
    global _turn_seq
    _turn_seq += 1
    return f"{trigger_id}:{_turn_seq}"


def _mark_overflow_bot_msg(message_id: int) -> None:
    _overflow_bot_msgs[message_id] = None
    _overflow_bot_msgs.move_to_end(message_id)
    while len(_overflow_bot_msgs) > OVERFLOW_BOT_MSG_CAP:
        _overflow_bot_msgs.popitem(last=False)


def _get_publish_lock() -> asyncio.Lock:
    global _publish_lock
    if _publish_lock is None:
        _publish_lock = asyncio.Lock()
    return _publish_lock


async def _typing_loop(channel: discord.abc.Messageable, stop_event: asyncio.Event) -> None:
    cid = channel.id
    try:
        while _typing_counts.get(cid, 0) > 0:
            try:
                await channel.trigger_typing()
            except discord.HTTPException:
                pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=8.0)
                break
            except TimeoutError:
                continue
    finally:
        if _typing_tasks.get(cid) is asyncio.current_task():
            _typing_tasks.pop(cid, None)


class _ChannelTyping:
    """Non-blocking, deduplicated typing indicator so concurrent turns don't stall or spam /typing."""

    def __init__(self, channel: discord.abc.Messageable) -> None:
        self.channel = channel

    async def __aenter__(self):
        cid = self.channel.id
        _typing_counts[cid] = _typing_counts.get(cid, 0) + 1
        task = _typing_tasks.get(cid)
        if task is None or task.done():
            ev = asyncio.Event()
            _typing_events[cid] = ev
            _typing_tasks[cid] = asyncio.create_task(_typing_loop(self.channel, ev))
        return self

    async def __aexit__(self, *_exc):
        cid = self.channel.id
        remaining = _typing_counts.get(cid, 1) - 1
        if remaining <= 0:
            _typing_counts.pop(cid, None)
            _typing_tasks.pop(cid, None)
            ev = _typing_events.pop(cid, None)
            if ev is not None:
                ev.set()
        else:
            _typing_counts[cid] = remaining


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


def _emoji_key(emoji: discord.PartialEmoji | discord.Emoji | str) -> str:
    if isinstance(emoji, str):
        return emoji
    if getattr(emoji, "id", None) is not None:
        return f":{emoji.name}:"
    return emoji.name or str(emoji)


def _resolve_discord_emoji(guild: discord.Guild | None, raw: str):
    cleaned = raw.strip()
    if guild is not None:
        match = re.match(r"^<a?:([A-Za-z0-9_]{2,32}):(\d+)>$", cleaned)
        if match:
            target_id = int(match.group(2))
            for item in guild.emojis:
                if item.id == target_id:
                    return item
        short = re.match(r"^:?([A-Za-z0-9_]{2,32}):?$", cleaned)
        if short:
            name = short.group(1).lower()
            for item in guild.emojis:
                if item.name.lower() == name:
                    return item
            return None
    return cleaned


def _mark_reaction_engaged(message_id: int, now: float) -> None:
    _reaction_engaged[message_id] = now
    _reaction_engaged.move_to_end(message_id)
    while len(_reaction_engaged) > REACTION_ENGAGED_CAP:
        _reaction_engaged.popitem(last=False)


def _data_dir() -> Path:
    return Path(
        os.environ.get("ATELIER_DATA_DIR")
        or Path(__file__).resolve().parent.parent / "data"
    )


def _setting(key: str, env: str) -> str:
    return (store.get_setting(key) or os.environ.get(env) or "").strip()


def _parse_int_setting(key: str, env: str, default: int, *, minimum: int = 1) -> int:
    raw = _setting(key, env)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _parse_float_setting(
    key: str, env: str, default: float, *, minimum: float = 0.0, maximum: float | None = None
) -> float:
    raw = _setting(key, env)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value < minimum or (maximum is not None and value > maximum):
        return default
    return value


def _jev_config() -> JevConfig:
    base_url = _setting("jev_base_url", "JEV_BASE_URL") or JEV_DEFAULT_BASE_URL
    api_key = _setting("jev_api_key", "JEV_API_KEY") or (os.environ.get("TYPESAFE_API_KEY") or "").strip()
    model = _setting("jev_model", "JEV_MODEL") or JEV_DEFAULT_MODEL
    raw_enabled = _setting("jev_enabled", "JEV_ENABLED").lower()
    if raw_enabled in {"0", "false", "off", "no"}:
        enabled = False
    elif raw_enabled in {"1", "true", "on", "yes", "shadow"}:
        enabled = True
    else:
        enabled = bool(api_key)
    raw_shadow = _setting("jev_shadow_mode", "JEV_SHADOW_MODE").lower()
    shadow_mode = raw_enabled == "shadow" or raw_shadow in {"1", "true", "on", "yes", "shadow"}
    return JevConfig(
        enabled=enabled,
        base_url=base_url,
        api_key=api_key,
        model=model,
        shadow_mode=shadow_mode,
        max_chars_per_message=_parse_int_setting(
            "jev_max_chars", "JEV_MAX_CHARS", DEFAULT_MAX_CHARS_PER_MESSAGE, minimum=40
        ),
        batch_wait_seconds=_parse_float_setting(
            "jev_batch_wait", "JEV_BATCH_WAIT", DEFAULT_BATCH_WAIT_SECONDS, minimum=0.0
        ),
        min_confidence=_parse_float_setting(
            "jev_min_confidence",
            "JEV_MIN_CONFIDENCE",
            DEFAULT_MIN_CONFIDENCE,
            minimum=0.0,
            maximum=1.0,
        ),
        daily_call_limit=_parse_int_setting(
            "jev_daily_limit", "JEV_DAILY_LIMIT", DEFAULT_DAILY_CALL_LIMIT, minimum=1
        ),
    )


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
        guild_id=_guild_id or 0,
        cloudflare_account_id=_setting("cloudflare_account_id", "CLOUDFLARE_ACCOUNT_ID"),
        cloudflare_api_token=_setting("cloudflare_api_token", "CLOUDFLARE_API_TOKEN"),
        pages_project=_setting("pages_project", "ATELIER_PAGES_PROJECT") or "atelier-nib-sites",
        pages_domain=_setting("pages_domain", "ATELIER_PAGES_DOMAIN"),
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


def _env_admin_ids() -> set[int]:
    raw = os.environ.get("ATELIER_ADMIN_IDS", "")
    return {int(tok) for tok in re.split(r"[\s,]+", raw.strip()) if tok.isdigit()}


async def _is_admin(user) -> bool:
    if await _is_owner(user):
        return True
    return user.id in _env_admin_ids() or store.is_admin(user.id)


def _is_public_channel(channel) -> bool:
    """True only for guild channels (and public threads in them) where @everyone can view and read history."""
    if channel is None:
        return False
    guild = getattr(channel, "guild", None)
    if guild is None or (_guild_id is not None and guild.id != _guild_id):
        return False
    default_role = getattr(guild, "default_role", None)
    if default_role is None:
        return False
    is_private = getattr(channel, "is_private", None)
    if callable(is_private) and is_private():
        return False
    if getattr(channel, "type", None) == discord.ChannelType.private_thread:
        return False
    if isinstance(channel, discord.Thread):
        channel = channel.parent
        if channel is None:
            return False
    permissions_for = getattr(channel, "permissions_for", None)
    if not callable(permissions_for):
        return False
    try:
        perms = permissions_for(default_role)
    except discord.ClientException:
        return False
    return bool(perms.view_channel and perms.read_message_history)


def _resolve_cached_channel(guild: discord.Guild | None, channel_id: int):
    if guild is not None:
        get_cot = getattr(guild, "get_channel_or_thread", None)
        if callable(get_cot):
            ch = get_cot(channel_id)
            if ch is not None:
                return ch
        ch = guild.get_channel(channel_id)
        if ch is not None:
            return ch
    return _bot.get_channel(channel_id) if _bot is not None else None


def _channel_and_child_thread_ids(guild: discord.Guild, channel) -> list[int]:
    ids = [channel.id]
    seen = {channel.id}
    for thread in getattr(channel, "threads", ()) or ():
        if thread.id not in seen:
            seen.add(thread.id)
            ids.append(thread.id)
    for thread in getattr(guild, "threads", ()) or ():
        if getattr(thread, "parent_id", None) == channel.id and thread.id not in seen:
            seen.add(thread.id)
            ids.append(thread.id)
    return ids


async def _purge_non_public_channels(guild: discord.Guild | None) -> int:
    if guild is None or guild.id != _guild_id or store is None:
        return 0
    to_purge: list[int] = []
    for cid in store.indexed_channel_ids(guild.id):
        channel = _resolve_cached_channel(guild, cid)
        if channel is None and _bot is not None:
            try:
                channel = await _bot.fetch_channel(cid)
            except (discord.NotFound, discord.Forbidden):
                channel = None
            except discord.HTTPException as exc:
                print(f"atelier agent: failed to verify channel {cid} visibility: {exc!r}")
                continue
        if not _is_public_channel(channel):
            to_purge.append(cid)
    deleted = store.purge_channels(to_purge)
    if to_purge:
        print(
            f"atelier agent: purged {deleted} stored message(s) across "
            f"{len(to_purge)} non-public/removed channel(s)"
        )
    return deleted


def _discord_name(user) -> str:
    return getattr(user, "global_name", None) or user.name


def _clean_text(text: str, message: discord.Message) -> str:
    transformations = {
        re.escape(f"<#{channel.id}>"): f"#{channel.name}"
        for channel in message.channel_mentions
        if _is_public_channel(channel)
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
    eligible: list[tuple[discord.Attachment, str]] = []
    for attachment in attachments:
        mime = (attachment.content_type or "").split(";")[0].strip()
        if mime not in IMAGE_TYPES or attachment.size > MAX_IMAGE_BYTES:
            continue
        eligible.append((attachment, mime))
        if len(eligible) == MAX_IMAGES:
            break
    if not eligible:
        return []

    async def _fetch(attachment: discord.Attachment, mime: str) -> dict | None:
        try:
            data = await attachment.read()
        except discord.HTTPException:
            return None
        return {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime}

    results = await asyncio.gather(*(_fetch(att, mime) for att, mime in eligible))
    return [img for img in results if img is not None]


async def _apply_pending_reactions(
    channel: discord.abc.Messageable,
    trigger: discord.Message,
    pending: list[PendingReaction],
) -> int:
    if not pending:
        return 0
    guild = getattr(trigger, "guild", None)
    bot_id = _bot.user.id if _bot and _bot.user else None
    cache: dict[int, discord.Message | None] = {trigger.id: trigger}
    applied = 0
    for item in pending:
        target_id = item.target_message_id or trigger.id
        target = cache.get(target_id)
        if target_id not in cache:
            try:
                target = await channel.fetch_message(target_id)
            except discord.HTTPException:
                target = None
            cache[target_id] = target
        if target is None:
            continue
        if target.author.id != bot_id and store.opt_status(target.author.id) != "in":
            continue
        resolved = _resolve_discord_emoji(guild, item.emoji)
        if resolved is None:
            continue
        try:
            await target.add_reaction(resolved)
        except discord.HTTPException:
            continue
        applied += 1
        if bot_id is not None and guild is not None and _is_public_channel(channel):
            store.add_reaction(target.id, guild.id, channel.id, bot_id, _emoji_key(resolved))
    return applied


def _build_turn_payload(
    channel: discord.abc.Messageable,
    trigger: discord.Message,
    author,
    prompt: str,
    images: list[dict],
    reply: str,
    tz_name: str | None,
    tz_info,
    bot_id: int | None,
    *,
    reaction_event: bool,
    use_primary: bool,
    reaction_reminder: str | None = None,
) -> str:
    if use_primary:
        seen = store.last_seen(channel.id)
        # The primary session already has its own replies in history, but needs any overflow replies too.
        background = [
            m
            for m in store.messages_after(channel.id, seen, 40)
            if (m.id != trigger.id if reaction_event else m.id < trigger.id)
            and (not m.is_bot or m.id in _overflow_bot_msgs)
        ]
    else:
        # Overflow workers are stateless (--no-session), so give them recent channel history including Nib's replies.
        # For reactions on older messages, show the latest channel history instead of stopping at the old message id.
        if reaction_event:
            background = [m for m in store.recent_messages(channel.id, None, 30) if m.id != trigger.id]
        else:
            background = store.recent_messages(channel.id, trigger.id, 30)
    trimmed = _trim(background, 6000)
    bg_reactions = store.reactions_for_messages([m.id for m in trimmed])
    speaker_ids = {author.id, *(m.author_id for m in trimmed if not m.is_bot)}
    if trigger.author.id != bot_id:
        speaker_ids.add(trigger.author.id)
    memories_list = store.relevant_memories(_guild_id, speaker_ids)
    profile_ids = (
        speaker_ids
        | {uid for rx in bg_reactions.values() for _, uid in rx}
        | {mem.author_id for mem in memories_list if mem.author_id is not None}
    )
    profiles = store.get_profiles(profile_ids)
    context = format_context(
        trimmed,
        tz=tz_info,
        zone_label=tz_name or "UTC",
        profiles=profiles,
        reactions=bg_reactions,
        bot_id=bot_id,
    )
    memories_block = format_memories(memories_list, profiles)
    if not reaction_event:
        notes = _job_notes.pop(channel.id, []) if use_primary else list(_job_notes.get(channel.id, []))
        notes_block = format_job_notes(notes)
        context = "\n\n".join(block for block in (notes_block, context) if block)
    return build_turn(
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
        memories=memories_block,
        message_id=trigger.id,
        reaction_event=reaction_event,
        reaction_reminder=reaction_reminder,
    )


async def _run_turn(
    trigger: discord.Message,
    prompt: str,
    author=None,
    notice: str = "",
    attachments: list[discord.Attachment] | None = None,
    reply: str = "",
    reaction_event: bool = False,
    reaction_reminder: str | None = None,
) -> int:
    author = author or trigger.author
    channel = trigger.channel
    config = _config()
    if not _configured(config):
        if not reaction_event:
            await trigger.reply(_with_notice(notice, NOT_CONFIGURED), allowed_mentions=NO_MENTIONS)
        return 0

    tz_name = store.get_timezone(author.id)
    tz_info = resolve_tzinfo(tz_name) if tz_name else None
    if tz_name and tz_info is None:
        tz_name = None

    bot_id = _bot.user.id if _bot and _bot.user else None
    is_public = _is_public_channel(channel)
    turn_slot = _next_turn_slot(trigger.id)
    pending: list[PendingReaction] = []
    pending_files: list[PendingFile] = []
    jobs: list[CodingJob] = []
    answer_error: AgentError | None = None

    async def _execute_on_lane(images: list[dict], *, use_primary: bool) -> str:
        nonlocal answer_error, pending, pending_files, jobs
        turn = _build_turn_payload(
            channel,
            trigger,
            author,
            prompt,
            images,
            reply,
            tz_name,
            tz_info,
            bot_id,
            reaction_event=reaction_event,
            use_primary=use_primary,
            reaction_reminder=reaction_reminder,
        )
        store.clear_pending_reactions(channel.id, turn_slot)
        store.clear_pending_files(channel.id, turn_slot)
        store.clear_pending_jobs(channel.id, turn_slot)
        try:
            if use_primary:
                ans = await runtime.ask(
                    channel.id, config, turn, images, turn_slot=turn_slot, channel_public=is_public
                )
                if not reaction_event and is_public:
                    store.set_last_seen(channel.id, trigger.id)
            else:
                ans = await runtime.ask_overflow(
                    channel.id,
                    config,
                    turn,
                    images,
                    turn_slot=turn_slot,
                    timeout=REACTION_TIMEOUT if reaction_event else None,
                    channel_public=is_public,
                )
            return ans
        except AgentError as e:
            answer_error = e
            return NO_REPLY_TOKEN if reaction_event else f"something went wrong: {e}"
        finally:
            pending = store.pop_pending_reactions(channel.id, turn_slot)
            if reaction_event:
                store.clear_pending_files(channel.id, turn_slot)
                store.clear_pending_jobs(channel.id, turn_slot)
            else:
                pending_files = store.pop_pending_files(channel.id, turn_slot)
                jobs = store.claim_pending_jobs(channel.id, author.id, trigger.id, turn_slot)

    primary_lock = _channel_lock(channel.id)
    if reaction_event:
        # Run silent reaction turns on a stateless overflow worker so they never block
        # the primary channel lock or pollute the persistent session's context window.
        sem = _overflow_sem(channel.id)
        if primary_lock.locked() or runtime.is_primary_busy(channel.id) or sem.locked():
            return 0
        async with sem:
            answer = await _execute_on_lane([], use_primary=False)
        return await _apply_pending_reactions(channel, trigger, pending)

    use_primary = False
    async with _ChannelTyping(channel):
        images = await _read_images(attachments or [])
        if not primary_lock.locked() and not runtime.is_primary_busy(channel.id):
            use_primary = True
            async with primary_lock:
                answer = await _execute_on_lane(images, use_primary=True)
        else:
            async with _overflow_sem(channel.id):
                answer = await _execute_on_lane(images, use_primary=False)

    await _apply_pending_reactions(channel, trigger, pending)
    for job in jobs:
        _launch_job(job, trigger, author, config)
    if answer_error is not None and (pending or pending_files) and str(answer_error) == "the agent did not answer":
        if use_primary and is_public:
            store.set_last_seen(channel.id, trigger.id)
        answer = ""
    answer = _strip_no_reply(answer)
    if not answer and not pending_files:
        return 0

    chunks = _split(_with_notice(notice, answer)) if answer else [None]
    if len(chunks) > MAX_REPLY_CHUNKS:
        chunks = chunks[:MAX_REPLY_CHUNKS]
        suffix = "\n[truncated]"
        chunks[-1] = chunks[-1][: 2000 - len(suffix)].rstrip() + suffix
    for index, chunk in enumerate(chunks):
        if index == 0:
            if pending_files:
                files = [discord.File(io.BytesIO(file.data), filename=file.filename) for file in pending_files]
                sent = await trigger.reply(chunk, files=files, allowed_mentions=NO_MENTIONS)
            else:
                sent = await trigger.reply(chunk, allowed_mentions=NO_MENTIONS)
        else:
            sent = await channel.send(chunk, allowed_mentions=NO_MENTIONS)
        if not use_primary and sent is not None:
            _mark_overflow_bot_msg(sent.id)
    return 0


async def _flush_jev_channel(channel: discord.abc.Messageable) -> None:
    channel_id = getattr(channel, "id", None)
    if channel_id is None or store is None:
        return
    batch = _jev_buffers.pop(channel_id, [])
    if not batch:
        return
    jev_cfg = _jev_config()
    if not jev_cfg.configured or not _is_public_channel(channel):
        return
    if not jev_cfg.shadow_mode and not _configured(_config()):
        return

    now = time.time()
    if now - _reaction_cooldowns.get(channel_id, 0.0) < REACTION_COOLDOWN_SECONDS:
        return
    daily = store.jev_daily_stats()
    if daily["calls"] >= jev_cfg.daily_call_limit:
        return

    eligible: list[StoredMessage] = []
    seen_ids: set[int] = set()
    for msg in batch:
        if msg.id in seen_ids or msg.id in _reaction_engaged or msg.is_bot:
            continue
        if now - msg.created_at > REACTION_MAX_AGE_SECONDS:
            continue
        if store.opt_status(msg.author_id) != "in":
            continue
        seen_ids.add(msg.id)
        eligible.append(msg)
    if not eligible:
        return

    by_id = {m.id: m for m in eligible}
    profiles = store.get_profiles({m.author_id for m in eligible})
    result = await jev_evaluate_batch(
        jev_cfg,
        eligible,
        channel_name=getattr(channel, "name", None) or "unknown",
        profiles=profiles,
    )
    guild_id = _guild_id or eligible[-1].guild_id
    if result.error:
        store.record_jev_check(
            guild_id,
            channel_id,
            len(eligible),
            outcome="error",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        print(f"atelier jev error in #{getattr(channel, 'name', channel_id)}: {scrub_secrets(result.error, [jev_cfg.api_key])}")
        return

    candidate = result.candidate
    if candidate is None or candidate.message_id not in by_id:
        store.record_jev_check(
            guild_id,
            channel_id,
            len(eligible),
            outcome="skip",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        return

    if jev_cfg.shadow_mode:
        store.record_jev_check(
            guild_id,
            channel_id,
            len(eligible),
            candidate_message_id=candidate.message_id,
            hint=candidate.hint,
            reason=candidate.reason,
            confidence=candidate.confidence,
            outcome="shadow",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        return

    if (
        candidate.message_id in _reaction_engaged
        or _channel_lock(channel_id).locked()
        or (runtime is not None and runtime.is_primary_busy(channel_id))
        or _overflow_sem(channel_id).locked()
        or not hasattr(channel, "fetch_message")
    ):
        store.record_jev_check(
            guild_id,
            channel_id,
            len(eligible),
            candidate_message_id=candidate.message_id,
            hint=candidate.hint,
            reason=candidate.reason,
            confidence=candidate.confidence,
            outcome="busy",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        return

    target_stored = by_id[candidate.message_id]
    if store.opt_status(target_stored.author_id) != "in":
        return

    _mark_reaction_engaged(candidate.message_id, now)
    _reaction_cooldowns[channel_id] = now

    try:
        target_msg = await channel.fetch_message(candidate.message_id)
    except discord.HTTPException:
        store.record_jev_check(
            guild_id,
            channel_id,
            len(eligible),
            candidate_message_id=candidate.message_id,
            hint=candidate.hint,
            reason=candidate.reason,
            confidence=candidate.confidence,
            outcome="error",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        return

    bot_id = _bot.user.id if _bot and _bot.user else None
    rx_list = store.reactions_for_messages([candidate.message_id]).get(candidate.message_id, [])
    rx_profiles = store.get_profiles({uid for _, uid in rx_list} | {target_stored.author_id})
    rx_summary = format_reactions(rx_list, rx_profiles, bot_id)
    target_profile = rx_profiles.get(target_stored.author_id)
    autonomous_prompt = build_autonomous_reaction_prompt(
        target_profile[0] if target_profile else target_stored.author_name,
        target_stored.author_id,
        target_profile[1] if target_profile else None,
        target_stored.content,
        target_stored.id,
        jev_hint=candidate.hint,
        jev_reason=candidate.reason,
        reactions_summary=rx_summary,
    )
    applied = await _run_turn(
        target_msg,
        autonomous_prompt,
        author=target_msg.author,
        reaction_event=True,
        reaction_reminder=AUTONOMOUS_REACTION_REMINDER,
    )
    store.record_jev_check(
        guild_id,
        channel_id,
        len(eligible),
        candidate_message_id=candidate.message_id,
        hint=candidate.hint,
        reason=candidate.reason,
        confidence=candidate.confidence,
        outcome="reacted" if applied > 0 else "vetoed",
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
    )


def _enqueue_jev_message(channel: discord.abc.Messageable, stored_msg: StoredMessage) -> None:
    jev_cfg = _jev_config()
    if not jev_cfg.configured or not _is_public_channel(channel):
        return
    channel_id = getattr(channel, "id", None)
    if channel_id is None:
        return
    buf = _jev_buffers.setdefault(channel_id, [])
    buf.append(stored_msg)
    max_keep = jev_cfg.max_batch_messages * 2
    if len(buf) > max_keep:
        del buf[:-max_keep]

    async def _runner(delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await _flush_jev_channel(channel)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"atelier jev runner error: {exc}")
        finally:
            if _jev_tasks.get(channel_id) is asyncio.current_task():
                _jev_tasks.pop(channel_id, None)

    existing = _jev_tasks.get(channel_id)
    if len(buf) >= jev_cfg.max_batch_messages:
        if existing is not None and not existing.done():
            existing.cancel()
        _jev_tasks[channel_id] = asyncio.create_task(_runner(0.0))
    elif existing is None or existing.done():
        _jev_tasks[channel_id] = asyncio.create_task(_runner(jev_cfg.batch_wait_seconds))


def _launch_job(job: CodingJob, trigger: discord.Message, author, config: RuntimeConfig) -> None:
    task = asyncio.create_task(_run_job(job, trigger, author, config))
    _job_tasks.add(task)
    task.add_done_callback(_job_tasks.discard)


def _job_label(job: CodingJob) -> str:
    return f"website job #{job.id}: {job.site_name}" if job.site_name else f"coding job #{job.id}: {job.title}"


def _site_dir(data_dir: str, name: str) -> Path:
    return Path(data_dir) / "websites" / name


def _workspace_names(job: CodingJob, data_dir: str) -> list[str]:
    root = AgentRuntime.job_workspace(data_dir, job.id)
    if not root.is_dir():
        return []
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def _install_site(job: CodingJob, data_dir: str) -> None:
    """Swap the finished workspace in as the saved site, so a failed job never leaves a half-built site behind."""
    work = AgentRuntime.job_workspace(data_dir, job.id)
    if not (work / "index.html").is_file():
        raise ValueError("the worker didn't write an index.html")
    target = _site_dir(data_dir, job.site_name)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = work.parent / "site"
    previous = work.parent / "previous-site"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(previous, ignore_errors=True)
    shutil.copytree(work, staging, symlinks=False)
    if target.exists():
        target.rename(previous)
    staging.rename(target)
    shutil.rmtree(previous, ignore_errors=True)


def _job_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "files"


def _pack_job_files(job: CodingJob, data_dir: str) -> tuple[list[tuple[str, bytes]], list[str], str]:
    """Attachments for a job's workspace: flat small sets go as-is, anything nested or bigger as one zip."""
    root = AgentRuntime.job_workspace(data_dir, job.id)
    paths = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink()) if root.is_dir() else []
    names = [p.relative_to(root).as_posix() for p in paths]
    if not paths:
        return [], names, ""
    sizes = [p.stat().st_size for p in paths]
    if len(paths) <= MAX_ATTACHMENTS and "/" not in "".join(names) and sum(sizes) <= MAX_ATTACHMENT_BYTES:
        return [(name, p.read_bytes()) for name, p in zip(names, paths)], names, ""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, p in zip(names, paths):
            archive.write(p, name)
    data = buffer.getvalue()
    if len(data) > MAX_ATTACHMENT_BYTES:
        return [], names, f"the files are too big to attach ({len(data) // (1024 * 1024)} MB zipped)"
    return [(f"job-{job.id}-{_job_slug(job.title)}.zip", data)], names, ""


async def _deliver_job(job: CodingJob, trigger: discord.Message, author, text: str, files: list[tuple[str, bytes]]):
    channel = trigger.channel
    chunks = _split(text)[:MAX_REPLY_CHUNKS]
    attachments = [discord.File(io.BytesIO(data), filename=name) for name, data in files]
    try:
        await trigger.reply(chunks[0], files=attachments, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        # The original message is gone: post in the channel and ping the requester instead.
        attachments = [discord.File(io.BytesIO(data), filename=name) for name, data in files]
        await channel.send(
            f"<@{author.id}> {chunks[0]}"[:2000],
            files=attachments,
            allowed_mentions=discord.AllowedMentions(users=[author], roles=False, everyone=False),
        )
    for chunk in chunks[1:]:
        await channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())


def _pages_configured(config: RuntimeConfig) -> bool:
    return bool(config.cloudflare_account_id and config.cloudflare_api_token and config.pages_project)


async def _publish_site(config: RuntimeConfig, site_name: str) -> str:
    """Publish saved websites via site-publisher.ts directly, without an extra LLM turn."""
    script = Path(__file__).parent / "pi" / "publish-site.ts"
    node_bin = shutil.which("node") or "node"
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DISCORD_TOKEN", "ATELIER_API_KEY", "EXA_API_KEY", "CLOUDFLARE_API_TOKEN"}
    }
    env["ATELIER_SITE_DIR"] = str(Path(config.data_dir) / "websites")
    env["CLOUDFLARE_ACCOUNT_ID"] = config.cloudflare_account_id
    env["CLOUDFLARE_API_TOKEN"] = config.cloudflare_api_token
    env["ATELIER_PAGES_PROJECT"] = config.pages_project
    if config.pages_domain:
        env["ATELIER_PAGES_DOMAIN"] = config.pages_domain

    async with _get_publish_lock():
        try:
            proc = await asyncio.create_subprocess_exec(
                node_bin,
                "--experimental-strip-types",
                str(script),
                site_name,
                cwd=str(script.parent),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise AgentError(f"cannot start publisher: {exc}") from None
        try:
            async with asyncio.timeout(PUBLISH_TIMEOUT):
                stdout, stderr = await proc.communicate()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise AgentError("publishing timed out") from None

    if proc.returncode != 0:
        err = scrub_secrets(config, stderr.decode("utf-8", "replace").strip()[:300])
        raise AgentError(err or "publish failed")
    try:
        data = json.loads(stdout.decode("utf-8", "replace").strip())
        url = str(data.get("url") or "").strip()
    except (ValueError, AttributeError):
        url = ""
    if not url:
        raise AgentError("publisher did not return a URL")
    return url


def _prewarm_runtime() -> None:
    if store is None or runtime is None:
        return
    cfg = _config()
    if not _configured(cfg):
        return
    channel_id = store.last_active_channel_id(_guild_id) if _guild_id is not None else None
    runtime.prewarm(cfg, channel_id=channel_id)


async def _run_job(job: CodingJob, trigger: discord.Message, author, config: RuntimeConfig) -> None:
    requester = speaker_label(_discord_name(author), author.id, author.name)
    kind = "website job" if job.site_name else "coding job"
    if job.site_name:
        base = _site_dir(config.data_dir, job.site_name)
        base = base if base.is_dir() else None
    else:
        base = AgentRuntime.job_workspace(config.data_dir, job.base_job_id) if job.base_job_id else None
    prompt = build_worker_prompt(
        job.title,
        job.task,
        requester,
        getattr(trigger.channel, "name", None) or "unknown",
        job.base_job_id,
        site=job.site_name,
        site_exists=base is not None,
    )
    try:
        summary = await runtime.run_job(job.id, config, prompt, base)
        status = "done"
    except AgentError as e:
        summary = str(e)
        status = "cancelled" if summary == JOB_CANCELLED else "failed"
    except Exception as e:
        print(f"atelier agent: {kind} {job.id} crashed: {e!r}")
        summary, status = f"the {kind} crashed", "failed"
    summary = _strip_no_reply(summary)
    files: list[tuple[str, bytes]] = []
    files_note = ""
    published_url = ""
    publish_error = ""
    try:
        if job.site_name:
            names = await asyncio.to_thread(_workspace_names, job, config.data_dir)
            if status == "done":
                await asyncio.to_thread(_install_site, job, config.data_dir)
        else:
            files, names, files_note = await asyncio.to_thread(_pack_job_files, job, config.data_dir)
    except (OSError, ValueError) as e:
        print(f"atelier agent: {kind} {job.id} files: {e!r}")
        names = []
        if job.site_name and status == "done":
            summary, status = str(e) if isinstance(e, ValueError) else "couldn't save the site", "failed"
        else:
            files_note = "couldn't read the files"
    if job.site_name and status == "done" and _pages_configured(config):
        try:
            published_url = await _publish_site(config, job.site_name)
        except AgentError as e:
            publish_error = str(e)
    store.finish_job(job.id, status, summary)

    header = f"-# {_job_label(job)}"
    if status == "done":
        body = summary or "done"
        if job.site_name:
            if published_url:
                body += f"\n-# live at {published_url}"
            elif publish_error:
                body += f"\n-# saved as `{job.site_name}`, publish failed: {publish_error}"
            else:
                body += f"\n-# saved as `{job.site_name}` (cloudflare pages not configured)"
    else:
        body = f"cancelled that {kind}" if status == "cancelled" else f"that {kind} failed: {summary}"
        if files:
            body += "\nhere's what it wrote before stopping"
        elif job.site_name and base is not None:
            body += "\nthe saved site is unchanged"
    text = "\n".join(part for part in (header, body, files_note and f"-# {files_note}") if part)
    try:
        await _deliver_job(job, trigger, author, text, files)
    except discord.HTTPException as e:
        print(f"atelier agent: {kind} {job.id} reply failed: {e!r}")

    listed = ", ".join(names[:8]) + (f" (+{len(names) - 8} more)" if len(names) > 8 else "")
    what = f'website "{job.site_name}"' if job.site_name else f'"{job.title}"'
    note = f"#{job.id} {what} for {requester}: {status}. {summary[:400]}"
    if published_url:
        note += f" live at {published_url}"
    if listed:
        note += f" files: {listed}"
    notes = _job_notes.setdefault(trigger.channel.id, [])
    notes.append(note)
    del notes[:-MAX_JOB_NOTES]


async def _report_interrupted_jobs() -> None:
    while _interrupted_jobs:
        job = _interrupted_jobs.pop(0)
        channel = _bot.get_channel(job.channel_id)
        if channel is None or job.requester_id is None:
            continue
        text = f"-# {_job_label(job)}\ni got restarted mid job so that one got cut off, ask again"
        try:
            trigger = await channel.fetch_message(job.trigger_message_id)
            await trigger.reply(text, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            try:
                await channel.send(
                    f"<@{job.requester_id}> {text}",
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
            except discord.HTTPException:
                continue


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


def _sync_emojis_from_guild(guild: discord.Guild | None) -> None:
    if guild is None or guild.id != _guild_id or store is None:
        return
    store.sync_guild_emojis(
        guild.id,
        [(e.id, e.name, bool(e.animated)) for e in guild.emojis],
    )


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
        _prewarm_runtime()


class _PagesModal(discord.ui.Modal):
    def __init__(self):
        super().__init__(title="Configure Cloudflare Pages")
        self.account_id = discord.ui.InputText(label="Cloudflare account id", required=True)
        self.api_token = discord.ui.InputText(
            label="API token (Pages Write)", style=discord.InputTextStyle.long, required=True
        )
        self.project = discord.ui.InputText(
            label="Pages project name", required=True, placeholder="atelier-nib-sites"
        )
        self.domain = discord.ui.InputText(
            label="Custom subdomain (optional)", required=False, placeholder="sites.example.com"
        )
        for item in (self.account_id, self.api_token, self.project, self.domain):
            self.add_item(item)

    async def callback(self, interaction: discord.Interaction):
        store.set_setting("cloudflare_account_id", self.account_id.value.strip())
        store.set_setting("cloudflare_api_token", self.api_token.value.strip())
        store.set_setting("pages_project", self.project.value.strip() or "atelier-nib-sites")
        store.set_setting("pages_domain", self.domain.value.strip().removeprefix("https://").removeprefix("http://").strip("/"))
        await interaction.response.send_message("cloudflare pages configuration saved.", ephemeral=True)
        await runtime.shutdown_all()
        _prewarm_runtime()


class _JevModal(discord.ui.Modal):
    def __init__(self):
        super().__init__(title="Configure TypeSafe Jev")
        current = _jev_config()
        current_mode = "off" if not current.enabled else ("shadow" if current.shadow_mode else "on")
        self.api_key = discord.ui.InputText(
            label="TypeSafe API key (blank keeps saved key)",
            style=discord.InputTextStyle.long,
            required=not bool(current.api_key),
        )
        self.model = discord.ui.InputText(
            label="Jev model",
            required=True,
            value=current.model,
            placeholder=JEV_DEFAULT_MODEL,
        )
        self.mode = discord.ui.InputText(
            label="Mode: on, shadow (log only), or off",
            required=True,
            value=current_mode,
            placeholder="on",
        )
        self.daily_limit = discord.ui.InputText(
            label="Daily call limit",
            required=False,
            value=str(current.daily_call_limit),
            placeholder=str(DEFAULT_DAILY_CALL_LIMIT),
        )
        self.base_url = discord.ui.InputText(
            label="TypeSafe base URL",
            required=False,
            value=current.base_url,
            placeholder=JEV_DEFAULT_BASE_URL,
        )
        for item in (self.api_key, self.model, self.mode, self.daily_limit, self.base_url):
            self.add_item(item)

    async def callback(self, interaction: discord.Interaction):
        mode = self.mode.value.strip().lower()
        if mode not in {"on", "shadow", "off"}:
            await interaction.response.send_message(
                "mode must be `on`, `shadow`, or `off`.", ephemeral=True
            )
            return
        store.set_setting("jev_base_url", (self.base_url.value.strip() or JEV_DEFAULT_BASE_URL).rstrip("/"))
        store.set_setting("jev_model", self.model.value.strip() or JEV_DEFAULT_MODEL)
        key_val = self.api_key.value.strip()
        if key_val:
            store.set_setting("jev_api_key", key_val)
        store.set_setting("jev_enabled", "false" if mode == "off" else "true")
        store.set_setting("jev_shadow_mode", "true" if mode == "shadow" else "false")
        raw_limit = self.daily_limit.value.strip()
        if raw_limit.isdigit() and int(raw_limit) > 0:
            store.set_setting("jev_daily_limit", raw_limit)
        await interaction.response.send_message(
            f"jev configuration saved (mode: {mode}).", ephemeral=True
        )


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
    _interrupted_jobs.extend(store.interrupt_running_jobs())

    @tasks.loop(minutes=1)
    async def _reaper():
        runtime.reap_idle()

    @bot.listen("on_ready")
    async def _start_reaper():
        if not _reaper.is_running():
            _reaper.start()
        guild = bot.get_guild(_guild_id)
        _sync_emojis_from_guild(guild)
        await _purge_non_public_channels(guild)
        _prewarm_runtime()
        await _report_interrupted_jobs()

    @bot.listen("on_guild_emojis_update")
    async def _on_guild_emojis_update(guild: discord.Guild, _before, _after):
        _sync_emojis_from_guild(guild)

    @bot.listen("on_guild_channel_update")
    async def _on_guild_channel_update(before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        if after.guild.id != _guild_id:
            return
        if not _is_public_channel(after):
            store.purge_channels(_channel_and_child_thread_ids(after.guild, after))
            if _is_public_channel(before):
                await _purge_non_public_channels(after.guild)

    @bot.listen("on_guild_channel_delete")
    async def _on_guild_channel_delete(channel: discord.abc.GuildChannel):
        if channel.guild.id != _guild_id:
            return
        store.purge_channels(_channel_and_child_thread_ids(channel.guild, channel))

    @bot.listen("on_thread_update")
    async def _on_thread_update(_before: discord.Thread, after: discord.Thread):
        if after.guild.id != _guild_id:
            return
        if not _is_public_channel(after):
            store.purge_channels([after.id])

    @bot.listen("on_thread_delete")
    async def _on_thread_delete(thread: discord.Thread):
        if thread.guild.id != _guild_id:
            return
        store.purge_channels([thread.id])

    @bot.listen("on_guild_role_update")
    async def _on_guild_role_update(before: discord.Role, after: discord.Role):
        if after.guild.id != _guild_id or not after.is_default():
            return
        if (
            before.permissions.view_channel != after.permissions.view_channel
            or before.permissions.read_message_history != after.permissions.read_message_history
        ):
            await _purge_non_public_channels(after.guild)

    @bot.listen("on_message")
    async def _on_message(message: discord.Message):
        if message.guild is None or message.guild.id != _guild_id:
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        if not message.content and not message.attachments:
            return

        is_public = _is_public_channel(message.channel)
        is_self = _bot.user is not None and message.author.id == _bot.user.id
        opt_status = None if is_self else store.opt_status(message.author.id)
        stored_msg: StoredMessage | None = None
        if is_public and (is_self or opt_status == "in"):
            if not is_self:
                store.upsert_profile(message.author.id, _discord_name(message.author), message.author.name)
            stored_msg = _stored(message, is_bot=is_self)
            store.add_message(stored_msg)
        if message.author.bot:
            return

        if _bot.user is None:
            return
        # Nib's own managed role often shares its name, so pinging that role counts as a direct mention.
        self_role = message.guild.self_role
        self_role_pinged = self_role is not None and self_role.id in message.raw_role_mentions
        mentioned = _bot.user in message.mentions or self_role_pinged
        # @everyone/@here and other role pings are broadcasts, not requests for Nib. Unless Nib itself is
        # mentioned (directly, via its own role, or via a reply-ping on one of its messages), ignore them,
        # summon words included.
        if not mentioned and (message.mention_everyone or message.raw_role_mentions):
            return
        summon_matched = False
        if not mentioned and opt_status != "out":
            summon_matched = _matches_summon_word(
                message.content, store.get_summon_words(message.author.id)
            )
        if not (mentioned or summon_matched):
            if is_public and opt_status == "in" and stored_msg is not None:
                _enqueue_jev_message(message.channel, stored_msg)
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
        if self_role_pinged:
            raw_prompt = raw_prompt.replace(f"<@&{self_role.id}>", "")
        prompt = _clean_text(raw_prompt, message).strip()
        if not prompt and not has_image:
            return
        prompt = prompt or "(no text, just the image)"
        reply = ""
        if parent is not None:
            parent_rx = store.reactions_for_messages([parent.id]).get(parent.id) if parent_ok else None
            rx_profiles = (
                store.get_profiles({uid for _, uid in parent_rx}) if parent_rx else None
            )
            reply = format_reply(
                _discord_name(parent.author),
                parent.author.id,
                _content_of(parent) if parent_ok else None,
                parent.author.id == _bot.user.id,
                author_username=parent.author.name,
                message_id=parent.id if parent_ok else None,
                reactions=parent_rx,
                profiles=rx_profiles,
                bot_id=_bot.user.id,
            )

        allowed, notice = _can_use(message.author)
        if not allowed:
            await message.reply(OPT_OUT_NOTICE, allowed_mentions=NO_MENTIONS)
            return
        if notice:
            store.upsert_profile(message.author.id, _discord_name(message.author), message.author.name)
            if is_public:
                store.add_message(_stored(message))
        await _run_turn(message, prompt, notice=notice, attachments=attachments, reply=reply)

    @bot.listen("on_raw_reaction_add")
    async def _on_raw_reaction_add(payload: discord.RawReactionActionEvent):
        if payload.guild_id != _guild_id or _bot.user is None:
            return
        guild = bot.get_guild(_guild_id)
        channel = _resolve_cached_channel(guild, payload.channel_id)
        if not _is_public_channel(channel):
            return
        is_self = payload.user_id == _bot.user.id
        if not is_self and store.opt_status(payload.user_id) != "in":
            return
        stored_msg = store.message_by_id(payload.message_id)
        if stored_msg is None:
            return
        if not stored_msg.is_bot and store.opt_status(stored_msg.author_id) != "in":
            return

        if payload.member is not None and not payload.member.bot:
            store.upsert_profile(payload.member.id, _discord_name(payload.member), payload.member.name)

        emoji = _emoji_key(payload.emoji)
        store.add_reaction(payload.message_id, payload.guild_id, payload.channel_id, payload.user_id, emoji)
        if is_self or stored_msg.is_bot:
            return

        now = time.time()
        age = now - stored_msg.created_at
        if age > REACTION_MAX_AGE_SECONDS:
            return
        if payload.message_id in _reaction_engaged:
            return
        if now - _reaction_cooldowns.get(payload.channel_id, 0.0) < REACTION_COOLDOWN_SECONDS:
            return
        if (
            _channel_lock(payload.channel_id).locked()
            or runtime.is_primary_busy(payload.channel_id)
            or _overflow_sem(payload.channel_id).locked()
        ):
            return

        rx_list = store.reactions_for_messages([payload.message_id]).get(payload.message_id, [])
        if any(uid == _bot.user.id and rx_emoji == emoji for rx_emoji, uid in rx_list):
            return

        if channel is None or not hasattr(channel, "fetch_message"):
            return
        reactor = payload.member or (guild.get_member(payload.user_id) if guild else None)
        if reactor is None or getattr(reactor, "bot", False):
            return

        _mark_reaction_engaged(payload.message_id, now)
        _reaction_cooldowns[payload.channel_id] = now

        try:
            target_msg = await channel.fetch_message(payload.message_id)
        except discord.HTTPException:
            return

        rx_profiles = store.get_profiles(
            {uid for _, uid in rx_list} | {stored_msg.author_id, reactor.id}
        )
        rx_summary = format_reactions(rx_list, rx_profiles, _bot.user.id)
        target_profile = rx_profiles.get(stored_msg.author_id)
        reaction_prompt = build_reaction_prompt(
            _discord_name(reactor),
            reactor.id,
            reactor.name,
            emoji,
            target_profile[0] if target_profile else stored_msg.author_name,
            stored_msg.author_id,
            target_profile[1] if target_profile else None,
            stored_msg.is_bot,
            stored_msg.content,
            stored_msg.id,
            rx_summary,
        )
        await _run_turn(target_msg, reaction_prompt, author=reactor, reaction_event=True)

    @bot.listen("on_raw_reaction_remove")
    async def _on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
        if payload.guild_id != _guild_id:
            return
        store.remove_reaction(payload.message_id, payload.user_id, _emoji_key(payload.emoji))

    @bot.listen("on_raw_reaction_clear")
    async def _on_raw_reaction_clear(payload: discord.RawReactionClearEvent):
        if payload.guild_id != _guild_id:
            return
        store.clear_message_reactions(payload.message_id)

    @bot.listen("on_raw_reaction_clear_emoji")
    async def _on_raw_reaction_clear_emoji(payload: discord.RawReactionClearEmojiEvent):
        if payload.guild_id != _guild_id:
            return
        store.clear_emoji_reactions(payload.message_id, _emoji_key(payload.emoji))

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
        if _is_public_channel(message.channel):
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
            "you're out. deleted your stored messages, memories, reactions, timezone, and summon words. `/agent optin` to come back.",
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

    @agent_group.command(name="jobs", description="List running background jobs")
    async def agent_jobs(ctx: discord.ApplicationContext):
        active = store.active_jobs()
        if not active:
            await ctx.respond("no background jobs running", ephemeral=True)
            return
        now = int(time.time())
        lines = [f"{len(active)}/{MAX_ACTIVE_JOBS} background jobs running:"]
        for job in active:
            minutes = max(0, now - (job.started_at or now)) // 60
            what = f"website `{job.site_name}`" if job.site_name else job.title
            lines.append(f"**#{job.id}** {what} for <@{job.requester_id}> in <#{job.channel_id}>, {minutes}m in")
        await ctx.respond("\n".join(lines)[:2000], ephemeral=True)

    @agent_group.command(name="canceljob", description="Cancel a background job you started")
    async def agent_canceljob(
        ctx: discord.ApplicationContext,
        job_id: discord.Option(int, "Job number from /agent jobs", name="id", min_value=1),
    ):
        job = store.get_job(job_id)
        if job is None or job.status != "running":
            await ctx.respond(f"no running job #{job_id}", ephemeral=True)
            return
        if job.requester_id != ctx.author.id and not await _is_admin(ctx.author):
            await ctx.respond("only the person who asked (or an admin) can cancel it", ephemeral=True)
            return
        cancelled = await runtime.cancel_job(job_id)
        await ctx.respond(
            f"cancelling job #{job_id}" if cancelled else f"job #{job_id} isn't running here",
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
        "agentadmin", "Atelier Nib admin dashboard", guild_ids=guild_ids
    )

    async def owner_only(ctx: discord.ApplicationContext) -> bool:
        if await _is_owner(ctx.author):
            return True
        await ctx.respond("owner only", ephemeral=True)
        return False

    async def admin_only(ctx: discord.ApplicationContext) -> bool:
        if await _is_admin(ctx.author):
            return True
        await ctx.respond("admin only", ephemeral=True)
        return False

    @admin_group.command(name="provider", description="Set the LLM provider")
    async def admin_provider(
        ctx: discord.ApplicationContext,
        name: discord.Option(str, "provider name"),
    ):
        if not await admin_only(ctx):
            return
        value = name.strip()
        store.set_setting("provider", value)
        await ctx.respond(f"provider set to {value}", ephemeral=True)
        await runtime.shutdown_all()
        _prewarm_runtime()

    @admin_group.command(name="model", description="Set the LLM model")
    async def admin_model(
        ctx: discord.ApplicationContext,
        name: discord.Option(str, "model name"),
    ):
        if not await admin_only(ctx):
            return
        value = name.strip()
        store.set_setting("model", value)
        await ctx.respond(f"model set to {value}", ephemeral=True)
        await runtime.shutdown_all()
        _prewarm_runtime()

    @admin_group.command(name="apikey", description="Set the LLM API key")
    async def admin_apikey(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        await ctx.send_modal(_KeyModal("Set API key", "api_key", "api key"))

    @admin_group.command(name="exakey", description="Set an optional Exa API key for higher search limits")
    async def admin_exakey(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        await ctx.send_modal(_KeyModal("Set Exa API key", "exa_api_key", "exa api key"))


    @admin_group.command(name="pages", description="Configure Cloudflare Pages publishing")
    async def admin_pages(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        await ctx.send_modal(_PagesModal())

    @admin_group.command(name="jev", description="Configure Jev autonomous reaction spotter")
    async def admin_jev(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        await ctx.send_modal(_JevModal())

    @admin_group.command(name="skills", description="List the skills the agent can load")
    async def admin_skills(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        skills = load_skills(skill_dirs(str(_data_dir())))
        lines = [f"**{s.name}**: {s.description}"[:300] for s in skills] or ["no skills installed"]
        lines.append(f"\nadd your own as folders with a SKILL.md in `{_data_dir() / 'skills'}`")
        await ctx.respond("\n".join(lines)[:2000], ephemeral=True)

    @admin_group.command(name="status", description="Show agent configuration and stats")
    async def admin_status(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        config = _config()
        api_key = config.api_key
        stats = store.stats()
        jev_cfg = _jev_config()
        jev_stats = store.jev_daily_stats()
        if jev_cfg.configured:
            jev_mode = "shadow" if jev_cfg.shadow_mode else "on"
            jev_line = (
                f"jev: {jev_mode} ({jev_cfg.model}, {jev_stats['calls']}/{jev_cfg.daily_call_limit} calls 24h: "
                f"{jev_stats['candidates']} flagged, {jev_stats['reacted']} reacted, {jev_stats['vetoed']} vetoed)"
            )
        elif jev_cfg.api_key:
            jev_line = "jev: off"
        else:
            jev_line = "jev: not configured"
        admin_count = len(set(store.list_admins()) | _env_admin_ids())
        await ctx.respond(
            "\n".join(
                [
                    f"provider: {config.provider or 'not set'}",
                    f"model: {config.model or 'not set'}",
                    f"api key: {'...' + api_key[-4:] if api_key else 'not set'}",
                    f"exa key: {'set' if config.exa_api_key else 'not set (keyless search, rate limited)'}",
                    f"pages: {config.pages_project} ({'cloudflare configured' if config.cloudflare_account_id and config.cloudflare_api_token else 'cloudflare not configured'})",
                    f"pages domain: {config.pages_domain or 'not set'}",
                    jev_line,
                    f"admins: {admin_count}",
                    f"users in: {stats['users_in']}, users out: {stats['users_out']}",
                    f"messages: {stats['messages']}, memories: {stats['memories']}",
                    f"reactions: {stats['reactions']}, dreams: {stats['dreams']}",
                ]
            ),
            ephemeral=True,
        )

    @admin_group.command(name="dream", description="Consolidate channel memories now (and optionally compact)")
    async def admin_dream(
        ctx: discord.ApplicationContext,
        channel: discord.Option(
            discord.TextChannel, "channel (default: this one)", required=False
        ),
        compact: discord.Option(
            bool, "also compact the session after dreaming (default: true)", default=True
        ),
    ):
        if not await admin_only(ctx):
            return
        config = _config()
        if not _configured(config):
            await ctx.respond(NOT_CONFIGURED, ephemeral=True)
            return
        target = channel or ctx.channel
        if not _is_public_channel(target):
            await ctx.respond(
                "dreaming is disabled for private channels so private context isn't saved to shared server memory.",
                ephemeral=True,
            )
            return
        await ctx.defer(ephemeral=True)
        try:
            result = await runtime.dream(target.id, config, compact=compact)
        except AgentError as e:
            await ctx.followup.send(f"dream failed: {e}", ephemeral=True)
            return
        tok = f"{result.tokens_before} -> {result.tokens_after}" if result.tokens_after is not None else str(result.tokens_before)
        await ctx.followup.send(
            f"dreamed #{target.name}: +{result.saved} saved, -{result.forgotten} forgotten, "
            f"compacted={result.compacted} (tokens: {tok})\n{result.summary[:400]}",
            ephemeral=True,
        )

    @admin_group.command(name="reset", description="Reset a channel's agent session")
    async def admin_reset(
        ctx: discord.ApplicationContext,
        channel: discord.Option(
            discord.TextChannel, "channel (default: this one)", required=False
        ),
    ):
        if not await admin_only(ctx):
            return
        target = channel or ctx.channel
        await ctx.defer(ephemeral=True)
        await runtime.reset(target.id)
        await ctx.followup.send(f"reset the session for #{target.name}", ephemeral=True)

    @admin_group.command(name="export", description="Export all stored messages")
    async def admin_export(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        data = store.export_jsonl(_guild_id)
        await ctx.respond(
            file=discord.File(io.BytesIO(data), filename="atelier-messages.jsonl"),
            ephemeral=True,
        )

    admins_group = admin_group.create_subgroup(
        "admins", "Manage Atelier Nib admins"
    )

    @admins_group.command(name="add", description="Grant Atelier Nib admin access to a member (owner only)")
    async def admins_add(
        ctx: discord.ApplicationContext,
        user: discord.Option(discord.Member, "Member to add as an Atelier Nib admin"),
    ):
        if not await owner_only(ctx):
            return
        if user.bot:
            await ctx.respond("bots cannot be added as admins.", ephemeral=True)
            return
        if await _is_owner(user):
            await ctx.respond(f"{user.mention} is already the owner.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        if not store.add_admin(user.id, ctx.author.id):
            await ctx.respond(f"{user.mention} is already an Atelier Nib admin.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        await ctx.respond(f"added {user.mention} as an Atelier Nib admin.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admins_group.command(name="remove", description="Revoke Atelier Nib admin access from a member (owner only)")
    async def admins_remove(
        ctx: discord.ApplicationContext,
        user: discord.Option(discord.Member, "Member to remove from Atelier Nib admins"),
    ):
        if not await owner_only(ctx):
            return
        removed = store.remove_admin(user.id)
        in_env = user.id in _env_admin_ids()
        if not removed and not in_env:
            await ctx.respond(f"{user.mention} wasn't an Atelier Nib admin.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        if removed and in_env:
            await ctx.respond(
                f"removed {user.mention} from stored admins (note: still listed in `ATELIER_ADMIN_IDS`).",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        if in_env:
            await ctx.respond(
                f"{user.mention} is configured via `ATELIER_ADMIN_IDS` in the environment, remove them there.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await ctx.respond(f"removed {user.mention} from Atelier Nib admins.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admins_group.command(name="list", description="List Atelier Nib admins")
    async def admins_list(ctx: discord.ApplicationContext):
        if not await admin_only(ctx):
            return
        stored = store.list_admins()
        env_ids = sorted(_env_admin_ids() - set(stored))
        lines = []
        if stored:
            lines.append("stored admins: " + ", ".join(f"<@{uid}> (`{uid}`)" for uid in stored))
        if env_ids:
            lines.append("env admins (`ATELIER_ADMIN_IDS`): " + ", ".join(f"<@{uid}> (`{uid}`)" for uid in env_ids))
        if not lines:
            lines.append("no delegated Atelier Nib admins set (owner only).")
        await ctx.respond("\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admins_group.command(name="clear", description="Remove all stored Atelier Nib admins (owner only)")
    async def admins_clear(ctx: discord.ApplicationContext):
        if not await owner_only(ctx):
            return
        count = store.clear_admins()
        if count == 0:
            await ctx.respond("there were no stored Atelier Nib admins.", ephemeral=True)
            return
        await ctx.respond(f"cleared {count} stored Atelier Nib admin{'s' if count != 1 else ''}.", ephemeral=True)
