"""pi --mode rpc runtime: one child process per Discord channel."""

import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .agent_skills import load_skills, skills_prompt
from .prompt import COMPACT_INSTRUCTIONS, DREAM_PROMPT, WORKER_PROMPT

COMPACT_AT_TOKENS = 100_000
HARD_COMPACT_AT_TOKENS = 115_000
IDLE_SECONDS = 15 * 60
OVERFLOW_IDLE_SECONDS = 3 * 60
MAX_PRIMARY_CHILDREN = 6
MAX_OVERFLOW_IDLE = 4
MAX_GLOBAL_OVERFLOW = 8
DEFAULT_PREWARM_WORKERS = 2
MAINTENANCE_IDLE_SECONDS = 45.0
MAINTENANCE_URGENT_SECONDS = 2.0
STATS_FALLBACK_TURNS = 8
TURN_TIMEOUT = 120
REACTION_TIMEOUT = 30
JOB_TIMEOUT = 30 * 60
MAX_JOB_SUMMARY_CHARS = 6000
# Workers draft whole files while thinking, so a single message can think far longer than a chat turn.
MAX_JOB_THINKING_CHARS = 60_000
JOB_CANCELLED = "the job was cancelled"
MAX_ASSISTANT_CHARS = 3500
MAX_THINKING_CHARS = 12_000
PI_LOG_MAX_BYTES = 5 * 1024 * 1024
WORKER_RETRY_NOTE = (
    "\n\n[retry note: the previous attempt hit the reasoning limit before it could finish. "
    "Do not draft whole files in your thinking. Decide the structure briefly, then call write_file "
    "for one file at a time and edit it afterward. Files already in the workspace from the previous "
    "attempt are still there; list and read them before overwriting.]"
)
_REPETITION_MIN_UNIT = 12
_REPETITION_MAX_UNIT = 400
_REPETITION_REPEATS = 4
_SUBSTANTIVE_RE = re.compile(r"[A-Za-z0-9]")

# Built-in extensions stay loaded in pi 1.5.3 even with -ne (they are inline factories), so
# -t is the only way to keep the Atelier tools as the active set. `builtin:codemode` is loaded
# explicitly so sandboxed QuickJS tool-batching scripts are available alongside our tools.
ATELIER_TOOLS = "web_search,web_fetch,load_skill,remember,forget,recall_memory,search_messages,react,create_website,update_website_file,list_websites,read_website_file,publish_website,send_file,render_screenshot,start_coding_task,start_website_task,run_shell,codemode"
# Coding workers write files in their own job workspace, can research/load skills, render static HTML/CSS screenshots, and batch those tools via codemode; they cannot run or install project code.
WORKER_TOOLS = "list_files,read_file,write_file,edit_file,delete_file,web_search,web_fetch,load_skill,render_screenshot,codemode"
BASE_FLAGS = [
    "--mode",
    "rpc",
    "--thinking",
    "low",
    "-nbt",
    "-ne",
    "-e",
    "builtin:codemode",
    "-ns",
    "-np",
    "-nc",
    "--no-mcp",
    "--no-themes",
]
PI_FLAGS = [*BASE_FLAGS, "-t", ATELIER_TOOLS]
WORKER_FLAGS = [*BASE_FLAGS, "-t", WORKER_TOOLS]
STRIPPED_ENV = {"DISCORD_TOKEN", "ATELIER_API_KEY", "EXA_API_KEY", "CLOUDFLARE_API_TOKEN"}
# Core's bundled punch extension starts an HTTP server and A2A listener unless told not to.
FORCED_ENV = {"PUNCH_EMBEDDED_SERVER": "0", "PUNCH_A2A": "0", "PI_TELEMETRY": "0"}
# Methods whose RPC answer is awaited by the child; everything else is fire and forget.
UI_METHODS_NEEDING_REPLY = {"select", "confirm", "input", "editor"}


@dataclass(frozen=True)
class RuntimeConfig:
    provider: str
    model: str
    api_key: str
    exa_api_key: str | None
    db_path: str
    data_dir: str
    system_prompt: str
    skill_dirs: tuple[str, ...] = ()
    guild_id: int = 0
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    pages_project: str = ""
    pages_domain: str = ""


@dataclass(frozen=True)
class DreamResult:
    tokens_before: int
    tokens_after: int | None
    saved: int
    forgotten: int
    compacted: bool
    summary: str


class AgentError(Exception):
    """Message is safe to show users: no secrets."""


class ThinkingBudgetExceeded(AgentError):
    """The model thought past its reasoning budget instead of answering."""


@dataclass(eq=False)
class _Child:
    proc: asyncio.subprocess.Process
    config: RuntimeConfig
    next_id: int
    last_used: float
    stderr_tail: deque
    stderr_task: asyncio.Task
    broken: bool = False
    last_context_tokens: int = 0
    turns_since_stats: int = 0
    channel_public: bool = True


def scrub_secrets(config: RuntimeConfig, text: str) -> str:
    for secret in (config.api_key, config.exa_api_key, config.cloudflare_api_token):
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


_scrub = scrub_secrets


def _wrap_turn(
    channel_id: int, turn_slot: str, message: str, *, channel_public: bool = True
) -> str:
    vis = "public" if channel_public else "private"
    return f"[[atelier_ctx:{channel_id}:{vis}:{turn_slot}]]\n{message}"


def _extract_assistant_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        return "\n".join(parts).strip()
    return ""


def _extract_context_tokens(msg: dict) -> int:
    usage = msg.get("usage")
    if not isinstance(usage, dict):
        return 0
    inp = usage.get("input")
    cache_read = usage.get("cacheRead")
    cache_write = usage.get("cacheWrite")
    total = 0
    for val in (inp, cache_read, cache_write):
        if isinstance(val, (int, float)) and val > 0:
            total += int(val)
    if total > 0:
        return total
    raw_total = usage.get("totalTokens")
    return int(raw_total) if isinstance(raw_total, (int, float)) and raw_total > 0 else 0


def _prewarm_target() -> int:
    raw = os.environ.get("ATELIER_PREWARM_WORKERS", "").strip()
    if raw.isdigit():
        return min(int(raw), MAX_OVERFLOW_IDLE)
    return DEFAULT_PREWARM_WORKERS


def _max_primary_children() -> int:
    raw = os.environ.get("ATELIER_MAX_PRIMARY_CHILDREN", "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return MAX_PRIMARY_CHILDREN


def _max_global_overflow() -> int:
    raw = os.environ.get("ATELIER_MAX_OVERFLOW_WORKERS", "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return MAX_GLOBAL_OVERFLOW


def _append_pi_log(label: str, line: str) -> None:
    """Append a scrubbed pi stderr line to ATELIER_PI_LOG when set, rotating once at 5 MiB."""
    path = os.environ.get("ATELIER_PI_LOG", "").strip()
    if not path:
        return
    try:
        if os.path.exists(path) and os.path.getsize(path) >= PI_LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            f.write(f"{stamp} [{label}] {line}\n")
    except OSError:
        pass


def _has_repetition_loop(text: str) -> bool:
    """Detect degenerate model loops (same 12..400-char substantive block repeated 4+ times at the tail)."""
    n = len(text)
    if n < _REPETITION_MIN_UNIT * _REPETITION_REPEATS:
        return False
    tail = text[-(_REPETITION_MAX_UNIT * _REPETITION_REPEATS) :]
    tlen = len(tail)
    last = tail[-1]
    max_unit = min(_REPETITION_MAX_UNIT, tlen // _REPETITION_REPEATS)
    for unit_len in range(_REPETITION_MIN_UNIT, max_unit + 1):
        if tail[tlen - 1 - unit_len] != last:
            continue
        unit = tail[tlen - unit_len :]
        if tail[tlen - 2 * unit_len : tlen - unit_len] != unit:
            continue
        if tail.endswith(unit * _REPETITION_REPEATS) and len(_SUBSTANTIVE_RE.findall(unit)) >= 4:
            return True
    return False


def _default_pi_bin() -> str:
    local = Path(__file__).parent / "pi" / "node_modules" / ".bin" / "pi"
    if local.exists():
        return str(local)
    return os.environ.get("ATELIER_PI_BIN") or shutil.which("pi") or "pi"


def _resolve_guild_id(config: RuntimeConfig) -> int:
    if config.guild_id:
        return config.guild_id
    raw = os.environ.get("ATELIER_GUILD_ID", "").strip()
    return int(raw) if raw.isdigit() else 0


def _memory_ids(db_path: str, guild_id: int) -> set[int]:
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            rows = conn.execute("SELECT id FROM memories WHERE guild_id=?", (guild_id,)).fetchall()
            return {int(r[0]) for r in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return set()


def _finalize_dream_db(
    db_path: str,
    guild_id: int,
    channel_id: int,
    tokens_before: int,
    saved: int,
    forgotten: int,
    summary: str | None,
) -> None:
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            with conn:
                conn.execute("DELETE FROM pending_files WHERE channel_id=? AND turn_slot=''", (channel_id,))
                conn.execute(
                    "DELETE FROM coding_jobs WHERE channel_id=? AND turn_slot='' AND status='pending'",
                    (channel_id,),
                )
                if summary is None:
                    return
                conn.execute("DELETE FROM pending_reactions WHERE channel_id=? AND turn_slot=''", (channel_id,))
                conn.execute(
                    "INSERT INTO dream_log(guild_id, channel_id, tokens_before, saved_count, forgotten_count, summary, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (guild_id, channel_id, tokens_before, saved, forgotten, summary[:500], int(time.time())),
                )
        finally:
            conn.close()
    except sqlite3.Error:
        pass


class AgentRuntime:
    def __init__(self, pi_bin: str | None = None) -> None:
        self.pi_bin = pi_bin or _default_pi_bin()
        self._children: dict[int, _Child] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._configs: dict[int, RuntimeConfig] = {}
        self._reaper_tasks: set[asyncio.Task] = set()
        self._maintenance_tasks: dict[int, asyncio.Task] = {}
        self._maintenance_sleeping: set[int] = set()
        self._jobs: dict[int, _Child] = {}
        self._cancelled_jobs: set[int] = set()
        self._overflow_idle: deque[_Child] = deque()
        self._overflow_active: set[_Child] = set()
        self._overflow_seq = 0
        self._overflow_sem: asyncio.Semaphore | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._auth_written: tuple[str, str, str] | None = None

    @property
    def tools_path(self) -> str:
        return str(Path(__file__).parent / "pi" / "atelier-tools.ts")

    @property
    def worker_tools_path(self) -> str:
        return str(Path(__file__).parent / "pi" / "worker-tools.ts")

    @staticmethod
    def job_workspace(data_dir: str, job_id: int) -> Path:
        return Path(data_dir) / "jobs" / str(job_id) / "work"

    async def run_job(
        self, job_id: int, config: RuntimeConfig, prompt: str, base: Path | None = None
    ) -> str:
        """Run a coding job in its own pi process, outside every channel lock. Returns the worker's summary."""
        job_root = Path(config.data_dir) / "jobs" / str(job_id)
        work = self.job_workspace(config.data_dir, job_id)
        session = job_root / "session"
        for directory in (job_root.parent, job_root, session):
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        if not work.exists():
            if base is not None and base.is_dir():
                shutil.copytree(base, work, symlinks=False)
            else:
                work.mkdir(mode=0o700)
        agent_dir = self._prepare_agent_dir(config)
        env = self._base_env(config, agent_dir)
        env["ATELIER_JOB_DIR"] = str(work)
        skill_index = skills_prompt(load_skills(config.skill_dirs)) if config.skill_dirs else ""
        worker_system = WORKER_PROMPT + ("\n" + skill_index + "\n" if skill_index else "")
        args = [
            self.pi_bin,
            *WORKER_FLAGS,
            "--provider",
            config.provider,
            "--model",
            config.model,
            "--system-prompt",
            worker_system,
            "--session-dir",
            str(session),
            "-e",
            self.tools_path,
            "-e",
            self.worker_tools_path,
        ]
        deadline = time.monotonic() + JOB_TIMEOUT
        job_prompt = prompt
        for attempt in range(2):
            child = await self._start(args, work, env, config, label=f"job:{job_id}")
            self._jobs[job_id] = child
            try:
                remaining = max(1.0, deadline - time.monotonic())
                async with asyncio.timeout(remaining):
                    return await self._prompt(
                        child, job_prompt, max_chars=MAX_JOB_SUMMARY_CHARS, max_thinking=MAX_JOB_THINKING_CHARS
                    )
            except TimeoutError:
                raise AgentError("the job took too long") from None
            except ThinkingBudgetExceeded as exc:
                if job_id in self._cancelled_jobs:
                    raise AgentError(JOB_CANCELLED) from None
                # Workers often draft whole files while thinking and hit the cap without looping.
                # Retry once with a nudge to write incrementally; files from attempt one stay in the workspace.
                if attempt == 0:
                    job_prompt = prompt + WORKER_RETRY_NOTE
                    continue
                raise AgentError(str(exc)) from None
            except AgentError:
                if job_id in self._cancelled_jobs:
                    raise AgentError(JOB_CANCELLED) from None
                raise
            finally:
                self._jobs.pop(job_id, None)
                self._cancelled_jobs.discard(job_id)
                await self._terminate(child)

    async def cancel_job(self, job_id: int) -> bool:
        child = self._jobs.get(job_id)
        if child is None:
            return False
        self._cancelled_jobs.add(job_id)
        await self._terminate(child)
        return True

    def _lock(self, channel_id: int) -> asyncio.Lock:
        return self._locks.setdefault(channel_id, asyncio.Lock())

    def is_primary_busy(self, channel_id: int) -> bool:
        lock = self._locks.get(channel_id)
        return lock is not None and lock.locked()

    def _track_bg(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def ask(
        self,
        channel_id: int,
        config: RuntimeConfig,
        message: str,
        images: list[dict] | None = None,
        *,
        turn_slot: str = "",
        channel_public: bool = True,
    ) -> str:
        """images: core ImageContent dicts, {"type": "image", "data": <base64>, "mimeType": ...}; core resizes them."""
        wrapped = _wrap_turn(channel_id, turn_slot, message, channel_public=channel_public)
        if channel_id in self._maintenance_sleeping:
            self._cancel_maintenance(channel_id)
        try:
            async with asyncio.timeout(TURN_TIMEOUT):
                async with self._lock(channel_id):
                    self._configs[channel_id] = config
                    child = await self._ensure_child(channel_id, config)
                    child.channel_public = channel_public
                    try:
                        text = await self._prompt(child, wrapped, images)
                    except AgentError:
                        if child.broken or child.proc.returncode is not None:
                            await self._stop_child(channel_id)
                        raise
                    child.last_used = time.monotonic()
        except TimeoutError:
            await self._stop_child(channel_id)
            raise AgentError("the agent took too long to answer") from None
        if child.last_context_tokens >= HARD_COMPACT_AT_TOKENS:
            self._schedule_maintenance(channel_id, child, delay=MAINTENANCE_URGENT_SECONDS)
        elif child.last_context_tokens >= COMPACT_AT_TOKENS or (
            child.last_context_tokens == 0 and child.turns_since_stats >= STATS_FALLBACK_TURNS
        ):
            self._schedule_maintenance(channel_id, child, delay=MAINTENANCE_IDLE_SECONDS)
        return text

    def _get_overflow_sem(self) -> asyncio.Semaphore:
        if self._overflow_sem is None:
            self._overflow_sem = asyncio.Semaphore(_max_global_overflow())
        return self._overflow_sem

    async def ask_overflow(
        self,
        channel_id: int,
        config: RuntimeConfig,
        message: str,
        images: list[dict] | None = None,
        *,
        turn_slot: str = "",
        timeout: float | None = None,
        channel_public: bool = True,
    ) -> str:
        """Run a concurrent turn on a pooled stateless (--no-session) pi worker so bursts don't queue."""
        wrapped = _wrap_turn(channel_id, turn_slot, message, channel_public=channel_public)
        effective_timeout = TURN_TIMEOUT if timeout is None else timeout
        async with self._get_overflow_sem():
            child = await self._acquire_overflow(config)
            self._overflow_active.add(child)
            keep_warm = False
            try:
                async with asyncio.timeout(effective_timeout):
                    text = await self._prompt(child, wrapped, images)
                child.last_used = time.monotonic()
                keep_warm = not child.broken and child.proc.returncode is None
                return text
            except TimeoutError:
                child.broken = True
                raise AgentError("the agent took too long to answer") from None
            except AgentError:
                keep_warm = not child.broken and child.proc.returncode is None
                raise
            finally:
                self._overflow_active.discard(child)
                if keep_warm:
                    self._track_bg(self._recycle_overflow(child))
                else:
                    self._track_bg(self._terminate(child))

    async def _acquire_overflow(self, config: RuntimeConfig) -> _Child:
        while self._overflow_idle:
            child = self._overflow_idle.popleft()
            if child.config == config and not child.broken and child.proc.returncode is None:
                return child
            self._track_bg(self._terminate(child))
        return await self._spawn_overflow(config)

    async def _recycle_overflow(self, child: _Child) -> None:
        if child.broken or child.proc.returncode is not None or len(self._overflow_idle) >= MAX_OVERFLOW_IDLE:
            await self._terminate(child)
            return
        try:
            async with asyncio.timeout(10):
                await self._request(child, {"type": "new_session"})
            if child.broken or child.proc.returncode is not None or len(self._overflow_idle) >= MAX_OVERFLOW_IDLE:
                await self._terminate(child)
                return
            child.last_used = time.monotonic()
            child.last_context_tokens = 0
            child.turns_since_stats = 0
            self._overflow_idle.append(child)
        except (TimeoutError, AgentError, asyncio.CancelledError):
            await self._terminate(child)

    def prewarm(self, config: RuntimeConfig, channel_id: int | None = None) -> None:
        """Warm overflow workers (and optionally the most active channel's primary) in the background."""
        target = _prewarm_target()
        if target <= 0 and channel_id is None:
            return
        self._track_bg(self._run_prewarm(config, channel_id, target))

    async def _run_prewarm(self, config: RuntimeConfig, channel_id: int | None, target: int) -> None:
        tasks: list = []
        if channel_id is not None and channel_id not in self._children:
            tasks.append(self._prewarm_primary(channel_id, config))
        needed = max(0, target - len(self._overflow_idle))
        for _ in range(needed):
            tasks.append(self._prewarm_one_overflow(config))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _prewarm_primary(self, channel_id: int, config: RuntimeConfig) -> None:
        lock = self._lock(channel_id)
        if lock.locked() or channel_id in self._children:
            return
        try:
            async with lock:
                if channel_id in self._children:
                    return
                self._configs[channel_id] = config
                child = await self._ensure_child(channel_id, config)
                async with asyncio.timeout(15):
                    await self._request(child, {"type": "get_state"})
                child.last_used = time.monotonic()
        except (TimeoutError, AgentError, asyncio.CancelledError):
            await self._stop_child(channel_id)

    async def _prewarm_one_overflow(self, config: RuntimeConfig) -> None:
        if len(self._overflow_idle) >= MAX_OVERFLOW_IDLE:
            return
        child: _Child | None = None
        try:
            child = await self._spawn_overflow(config)
            async with asyncio.timeout(15):
                await self._request(child, {"type": "get_state"})
            if len(self._overflow_idle) < MAX_OVERFLOW_IDLE and not child.broken and child.proc.returncode is None:
                child.last_used = time.monotonic()
                self._overflow_idle.append(child)
                child = None
        except (TimeoutError, AgentError, asyncio.CancelledError):
            pass
        finally:
            if child is not None:
                await self._terminate(child)

    async def dream(
        self, channel_id: int, config: RuntimeConfig, *, compact: bool = True
    ) -> DreamResult:
        """Run a silent memory-consolidation dream pass on a channel session, then optionally compact."""
        async with self._lock(channel_id):
            self._configs[channel_id] = config
            child = await self._ensure_child(channel_id, config)
            try:
                async with asyncio.timeout(TURN_TIMEOUT):
                    result = await self._dream_and_compact(channel_id, child, compact=compact)
            except TimeoutError:
                await self._stop_child(channel_id)
                raise AgentError("the dream pass took too long") from None
            except AgentError:
                if child.broken or child.proc.returncode is not None:
                    await self._stop_child(channel_id)
                raise
            child.last_used = time.monotonic()
            return result

    async def reset(self, channel_id: int) -> None:
        self._cancel_maintenance(channel_id)
        async with self._lock(channel_id):
            await self._stop_child(channel_id)
            config = self._configs.get(channel_id)
            data_dir = config.data_dir if config else os.environ.get("ATELIER_DATA_DIR")
            if not data_dir:
                data_dir = str(Path(__file__).resolve().parent.parent / "data")
            shutil.rmtree(Path(data_dir) / "pi" / "sessions" / str(channel_id), ignore_errors=True)

    async def shutdown_all(self) -> None:
        for channel_id in list(self._maintenance_tasks):
            self._cancel_maintenance(channel_id)
        bg = list(self._bg_tasks)
        for task in bg:
            task.cancel()
        if bg:
            await asyncio.gather(*bg, return_exceptions=True)
        children = list(self._children.values()) + list(self._overflow_idle) + list(self._overflow_active)
        self._children.clear()
        self._overflow_idle.clear()
        self._overflow_active.clear()
        self._auth_written = None
        await asyncio.gather(*(self._terminate(child) for child in children), return_exceptions=True)

    def reap_idle(self) -> None:
        now = time.monotonic()
        for channel_id, child in list(self._children.items()):
            lock = self._locks.get(channel_id)
            if lock is not None and lock.locked():
                continue
            if now - child.last_used < IDLE_SECONDS:
                continue
            del self._children[channel_id]
            task = asyncio.create_task(self._terminate(child))
            self._reaper_tasks.add(task)
            task.add_done_callback(self._reaper_tasks.discard)
        self._evict_excess_primaries()
        kept: deque[_Child] = deque()
        while self._overflow_idle:
            child = self._overflow_idle.popleft()
            if child.broken or child.proc.returncode is not None or now - child.last_used >= OVERFLOW_IDLE_SECONDS:
                task = asyncio.create_task(self._terminate(child))
                self._reaper_tasks.add(task)
                task.add_done_callback(self._reaper_tasks.discard)
            else:
                kept.append(child)
        self._overflow_idle = kept

    def _evict_excess_primaries(self, *, exclude: int | None = None) -> None:
        cap = _max_primary_children()
        if len(self._children) <= cap:
            return
        candidates = [
            (child.last_used, cid, child)
            for cid, child in self._children.items()
            if cid != exclude and not self.is_primary_busy(cid)
        ]
        candidates.sort()
        excess = len(self._children) - cap
        for _, cid, child in candidates[:excess]:
            if self._children.get(cid) is child and not self.is_primary_busy(cid):
                del self._children[cid]
                task = asyncio.create_task(self._terminate(child))
                self._reaper_tasks.add(task)
                task.add_done_callback(self._reaper_tasks.discard)

    def _schedule_maintenance(self, channel_id: int, child: _Child, *, delay: float = MAINTENANCE_IDLE_SECONDS) -> None:
        existing = self._maintenance_tasks.get(channel_id)
        if existing is not None and not existing.done():
            if channel_id in self._maintenance_sleeping:
                existing.cancel()
            else:
                return
        self._maintenance_sleeping.add(channel_id)
        task = asyncio.create_task(self._run_maintenance(channel_id, child, delay))
        self._maintenance_tasks[channel_id] = task
        task.add_done_callback(lambda t: self._clear_maintenance(channel_id, t))

    def _clear_maintenance(self, channel_id: int, task: asyncio.Task) -> None:
        if self._maintenance_tasks.get(channel_id) is task:
            self._maintenance_tasks.pop(channel_id, None)
            self._maintenance_sleeping.discard(channel_id)

    def _cancel_maintenance(self, channel_id: int) -> None:
        self._maintenance_sleeping.discard(channel_id)
        task = self._maintenance_tasks.pop(channel_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def _run_maintenance(self, channel_id: int, child: _Child, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        finally:
            if self._maintenance_tasks.get(channel_id) is asyncio.current_task():
                self._maintenance_sleeping.discard(channel_id)
        try:
            lock = self._lock(channel_id)
            if lock.locked():
                return
            async with lock:
                if self._children.get(channel_id) is not child:
                    return
                if child.broken or child.proc.returncode is not None:
                    return
                if delay > MAINTENANCE_URGENT_SECONDS and time.monotonic() - child.last_used < delay - 0.5:
                    return
                await self._maybe_compact(channel_id, child)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _ensure_child(self, channel_id: int, config: RuntimeConfig) -> _Child:
        child = self._children.get(channel_id)
        if child is not None and (child.config != config or child.broken or child.proc.returncode is not None):
            await self._stop_child(channel_id)
            child = None
        if child is None:
            child = await self._spawn(channel_id, config)
            self._children[channel_id] = child
            self._evict_excess_primaries(exclude=channel_id)
        return child

    def _prepare_agent_dir(self, config: RuntimeConfig) -> Path:
        root = Path(config.data_dir) / "pi"
        empty = root / "empty"
        agent_dir = root / "agent"
        cache_key = (config.data_dir, config.provider, config.api_key)
        if self._auth_written == cache_key and (agent_dir / "auth.json").exists() and empty.is_dir():
            return agent_dir
        for directory in (root, empty, agent_dir):
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        # pi resolves auth.json keys as config values: "$" templates and a leading "!" runs a shell command.
        auth_key = config.api_key.replace("$", "$$")
        if auth_key.startswith("!"):
            auth_key = "$" + auth_key
        tmp_path = agent_dir / f"auth.json.{os.getpid()}.{id(config)}.tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({config.provider: {"type": "api_key", "key": auth_key}}, f)
        os.replace(tmp_path, agent_dir / "auth.json")
        self._auth_written = cache_key
        return agent_dir

    @staticmethod
    def _base_env(config: RuntimeConfig, agent_dir: Path) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if key not in STRIPPED_ENV}
        env.update(FORCED_ENV)
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
        env["ATELIER_DB"] = config.db_path
        env["ATELIER_SKILL_DIRS"] = os.pathsep.join(config.skill_dirs)
        env["ATELIER_PYTHON"] = sys.executable
        guild_id = _resolve_guild_id(config)
        if guild_id:
            env["ATELIER_GUILD_ID"] = str(guild_id)
        if config.exa_api_key:
            env["EXA_API_KEY"] = config.exa_api_key
        return env

    def _channel_env(self, config: RuntimeConfig, agent_dir: Path, channel_id: int | None = None) -> dict[str, str]:
        env = self._base_env(config, agent_dir)
        if channel_id is not None:
            env["ATELIER_CHANNEL_ID"] = str(channel_id)
        env["ATELIER_SITE_DIR"] = str(Path(config.data_dir) / "websites")
        shell_dir = Path(config.data_dir).absolute() / "shell"
        shell_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            shell_fd = os.open(shell_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(shell_fd, 0o700)
            finally:
                os.close(shell_fd)
        env["ATELIER_SHELL_DIR"] = str(shell_dir)
        if config.cloudflare_account_id:
            env["CLOUDFLARE_ACCOUNT_ID"] = config.cloudflare_account_id
        if config.cloudflare_api_token:
            env["CLOUDFLARE_API_TOKEN"] = config.cloudflare_api_token
        if config.pages_project:
            env["ATELIER_PAGES_PROJECT"] = config.pages_project
        if config.pages_domain:
            env["ATELIER_PAGES_DOMAIN"] = config.pages_domain
        return env

    async def _spawn(self, channel_id: int, config: RuntimeConfig) -> _Child:
        agent_dir = self._prepare_agent_dir(config)
        root = agent_dir.parent
        sessions = root / "sessions" / str(channel_id)
        sessions.mkdir(parents=True, exist_ok=True)
        os.chmod(sessions, 0o700)

        env = self._channel_env(config, agent_dir, channel_id=channel_id)
        args = [
            self.pi_bin,
            *PI_FLAGS,
            "--provider",
            config.provider,
            "--model",
            config.model,
            "--system-prompt",
            config.system_prompt,
            "--session-dir",
            str(sessions),
            "--continue",
            "-e",
            self.tools_path,
        ]
        return await self._start(args, root / "empty", env, config, label=f"channel:{channel_id}")

    async def _spawn_overflow(self, config: RuntimeConfig) -> _Child:
        agent_dir = self._prepare_agent_dir(config)
        root = agent_dir.parent
        self._overflow_seq += 1
        env = self._channel_env(config, agent_dir, channel_id=None)
        args = [
            self.pi_bin,
            *PI_FLAGS,
            "--provider",
            config.provider,
            "--model",
            config.model,
            "--system-prompt",
            config.system_prompt,
            "--no-session",
            "-e",
            self.tools_path,
        ]
        return await self._start(args, root / "empty", env, config, label=f"overflow:{self._overflow_seq}")

    async def _start(
        self, args: list[str], cwd: Path, env: dict[str, str], config: RuntimeConfig, *, label: str
    ) -> _Child:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
        except OSError as exc:
            raise AgentError(f"cannot start the agent: {exc}") from None

        tail: deque = deque(maxlen=40)
        stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr, tail, config, label))
        return _Child(proc, config, 1, time.monotonic(), tail, stderr_task)

    @staticmethod
    async def _drain_stderr(
        stream: asyncio.StreamReader, tail: deque, config: RuntimeConfig, label: str
    ) -> None:
        while True:
            line = await stream.readline()
            if not line:
                return
            text = _scrub(config, line.decode("utf-8", "replace").strip()[:500])
            if text:
                tail.append(text)
                _append_pi_log(label, text)

    async def _prompt(
        self,
        child: _Child,
        message: str,
        images: list[dict] | None = None,
        *,
        guard_output: bool = True,
        max_chars: int = MAX_ASSISTANT_CHARS,
        max_thinking: int = MAX_THINKING_CHARS,
    ) -> str:
        request_id = self._next_id(child)
        payload = {"id": request_id, "type": "prompt", "message": message}
        if images:
            payload["images"] = images
        await self._send(child, payload)
        delivery = ""
        assistant_text = ""
        error = ""
        text_buf = ""
        thinking_buf = ""
        last_text_check = 0
        last_thinking_check = 0
        while True:
            event = await self._read(child)
            kind = event.get("type")
            if kind == "response" and event.get("id") == request_id:
                if not event.get("success"):
                    raise AgentError(self._safe(child, event.get("error") or "the agent rejected the prompt"))
                continue
            if kind == "message_update" and guard_output:
                sub = event.get("assistantMessageEvent") or {}
                sub_type = sub.get("type")
                delta = sub.get("delta")
                if isinstance(delta, str) and delta:
                    if sub_type == "text_delta":
                        text_buf += delta
                        if len(text_buf) > max_chars or (
                            len(text_buf) - last_text_check >= 32 and _has_repetition_loop(text_buf)
                        ):
                            child.broken = True
                            raise AgentError("the model got stuck in a repetition loop")
                        if len(text_buf) - last_text_check >= 32:
                            last_text_check = len(text_buf)
                    elif sub_type == "thinking_delta":
                        thinking_buf += delta
                        if len(thinking_buf) > max_thinking:
                            child.broken = True
                            raise ThinkingBudgetExceeded("the model hit its reasoning budget")
                        if (
                            len(thinking_buf) - last_thinking_check >= 64
                            and _has_repetition_loop(thinking_buf)
                        ):
                            child.broken = True
                            raise AgentError("the model got stuck in a reasoning loop")
                        if len(thinking_buf) - last_thinking_check >= 64:
                            last_thinking_check = len(thinking_buf)
            if kind == "message_end":
                msg = event.get("message") or {}
                if msg.get("role") == "assistant":
                    # Only the final assistant message counts: an error after a tool call fails the turn.
                    failed = msg.get("stopReason") == "error"
                    error = str(msg.get("errorMessage") or "the model call failed") if failed else ""
                    assistant_text = _extract_assistant_text(msg)
                    ctx_tokens = _extract_context_tokens(msg)
                    if ctx_tokens > 0:
                        child.last_context_tokens = ctx_tokens
                        child.turns_since_stats = 0
                    else:
                        child.turns_since_stats += 1
                    text_buf = ""
                    thinking_buf = ""
                    last_text_check = 0
                    last_thinking_check = 0
            if kind == "delivery":
                text = (event.get("delivery") or {}).get("text")
                if text:
                    delivery = text
            if kind == "agent_settled":
                break
        if error:
            raise AgentError(self._safe(child, error[:300]))
        text = (assistant_text or delivery).strip()
        if not text:
            response = await self._request(child, {"type": "get_last_assistant_text"})
            text = ((response.get("data") or {}).get("text") or "").strip()
        if not text:
            raise AgentError("the agent did not answer")
        if guard_output and (len(text) > max_chars or _has_repetition_loop(text)):
            child.broken = True
            raise AgentError("the model got stuck in a repetition loop")
        return text

    async def _dream_and_compact(
        self, channel_id: int, child: _Child, *, compact: bool = True
    ) -> DreamResult:
        stats = await self._request(child, {"type": "get_session_stats"})
        raw_tokens = ((stats.get("data") or {}).get("contextUsage") or {}).get("tokens")
        tokens_before = int(raw_tokens) if isinstance(raw_tokens, (int, float)) else 0
        guild_id = _resolve_guild_id(child.config)
        before_ids = _memory_ids(child.config.db_path, guild_id)

        try:
            summary = await self._prompt(child, DREAM_PROMPT)
        except (AgentError, asyncio.CancelledError):
            _finalize_dream_db(child.config.db_path, guild_id, channel_id, tokens_before, 0, 0, None)
            raise
        after_ids = _memory_ids(child.config.db_path, guild_id)
        saved = len(after_ids - before_ids)
        forgotten = len(before_ids - after_ids)

        compacted = False
        tokens_after: int | None = None
        if compact:
            try:
                res = await self._request(
                    child,
                    {"type": "compact", "customInstructions": COMPACT_INSTRUCTIONS},
                )
                compacted = True
                after = (res.get("data") or {}).get("estimatedTokensAfter")
                if isinstance(after, (int, float)):
                    tokens_after = int(after)
            except AgentError:
                pass

        _finalize_dream_db(
            child.config.db_path,
            guild_id,
            channel_id,
            tokens_before,
            saved,
            forgotten,
            summary,
        )
        return DreamResult(
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            saved=saved,
            forgotten=forgotten,
            compacted=compacted,
            summary=summary,
        )

    async def _maybe_compact(self, channel_id: int, child: _Child) -> None:
        try:
            async with asyncio.timeout(TURN_TIMEOUT):
                child.turns_since_stats = 0
                stats = await self._request(child, {"type": "get_session_stats"})
                tokens = ((stats.get("data") or {}).get("contextUsage") or {}).get("tokens")
                if isinstance(tokens, (int, float)):
                    child.last_context_tokens = int(tokens)
                if isinstance(tokens, (int, float)) and tokens > COMPACT_AT_TOKENS:
                    if child.channel_public:
                        result = await self._dream_and_compact(channel_id, child, compact=True)
                        child.last_context_tokens = result.tokens_after or 0
                    else:
                        res = await self._request(
                            child,
                            {"type": "compact", "customInstructions": COMPACT_INSTRUCTIONS},
                        )
                        after = (res.get("data") or {}).get("estimatedTokensAfter")
                        child.last_context_tokens = int(after) if isinstance(after, (int, float)) else 0
        except TimeoutError:
            await self._stop_child(channel_id)
        except AgentError:
            pass

    async def _request(self, child: _Child, payload: dict) -> dict:
        request_id = self._next_id(child)
        await self._send(child, {**payload, "id": request_id})
        while True:
            event = await self._read(child)
            if event.get("type") == "response" and event.get("id") == request_id:
                if not event.get("success"):
                    raise AgentError(self._safe(child, event.get("error") or "the agent returned an error"))
                return event

    async def _read(self, child: _Child) -> dict:
        while True:
            line = await child.proc.stdout.readline()
            if not line:
                tail = " | ".join(list(child.stderr_tail)[-3:])
                message = "the agent process exited"
                raise AgentError(f"{message}: {tail}" if tail else message)
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "extension_ui_request":
                if event.get("method") in UI_METHODS_NEEDING_REPLY:
                    try:
                        await self._send(child, {"type": "extension_ui_response", "id": event["id"], "cancelled": True})
                    except AgentError:
                        pass
                continue
            if event.get("type") == "extension_error":
                child.broken = True
                error = self._safe(child, event.get("error") or "unknown error")
                raise AgentError(f"the agent tools failed to load: {error}")
            return event

    @staticmethod
    def _next_id(child: _Child) -> str:
        request_id = str(child.next_id)
        child.next_id += 1
        return request_id

    async def _send(self, child: _Child, payload: dict) -> None:
        stdin = child.proc.stdin
        if stdin is None or stdin.is_closing():
            raise AgentError("the agent process is not running")
        try:
            stdin.write((json.dumps(payload) + "\n").encode())
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise AgentError("the agent process is not running") from None

    @staticmethod
    def _safe(child: _Child, message: str) -> str:
        return _scrub(child.config, str(message))

    async def _stop_child(self, channel_id: int) -> None:
        child = self._children.pop(channel_id, None)
        if child is not None:
            await self._terminate(child)

    async def _terminate(self, child: _Child) -> None:
        proc = child.proc
        child.stderr_task.cancel()
        stdin = proc.stdin
        if stdin is not None and not stdin.is_closing():
            try:
                stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass
        if proc.returncode is None:
            proc.terminate()
            try:
                async with asyncio.timeout(5):
                    await proc.wait()
            except TimeoutError:
                proc.kill()
                await proc.wait()
        await asyncio.gather(child.stderr_task, return_exceptions=True)
