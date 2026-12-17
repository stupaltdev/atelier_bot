import dataclasses
import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  user_id INTEGER PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('in','out')),
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  channel_name TEXT NOT NULL,
  author_id INTEGER NOT NULL,
  author_name TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  is_bot INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_channel ON messages(channel_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='id', tokenize='unicode61');
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  author_id INTEGER,
  content TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(content, content='memories', content_rowid='id', tokenize='unicode61');
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS channel_state (channel_id INTEGER PRIMARY KEY, last_seen_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS user_timezones (
  user_id INTEGER PRIMARY KEY,
  timezone TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS user_profiles (
  user_id INTEGER PRIMARY KEY,
  display_name TEXT NOT NULL,
  username TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS user_summon_words (
  user_id INTEGER NOT NULL,
  word TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, word)
);
CREATE TABLE IF NOT EXISTS message_reactions (
  message_id INTEGER NOT NULL,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  emoji TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id, emoji)
);
CREATE INDEX IF NOT EXISTS message_reactions_msg ON message_reactions(message_id);
CREATE TABLE IF NOT EXISTS pending_reactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  target_message_id INTEGER,
  emoji TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  turn_slot TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pending_reactions_channel ON pending_reactions(channel_id, turn_slot, id);
CREATE TABLE IF NOT EXISTS pending_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  filename TEXT NOT NULL,
  data BLOB NOT NULL,
  created_at INTEGER NOT NULL,
  turn_slot TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pending_files_channel ON pending_files(channel_id, turn_slot, id);
CREATE TABLE IF NOT EXISTS guild_emojis (
  guild_id INTEGER NOT NULL,
  emoji_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  animated INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, emoji_id)
);
CREATE TABLE IF NOT EXISTS dream_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  tokens_before INTEGER NOT NULL,
  saved_count INTEGER NOT NULL DEFAULT 0,
  forgotten_count INTEGER NOT NULL DEFAULT 0,
  summary TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS coding_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  title TEXT NOT NULL,
  task TEXT NOT NULL,
  base_job_id INTEGER,
  status TEXT NOT NULL,
  requester_id INTEGER,
  trigger_message_id INTEGER,
  summary TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  started_at INTEGER,
  finished_at INTEGER,
  site_name TEXT,
  turn_slot TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS coding_jobs_status ON coding_jobs(status, channel_id, turn_slot);
CREATE TABLE IF NOT EXISTS agent_admins (
  user_id INTEGER PRIMARY KEY,
  added_by INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS jev_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  batch_size INTEGER NOT NULL,
  candidate_message_id INTEGER,
  hint TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL DEFAULT 'skip',
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS jev_log_created ON jev_log(created_at);
"""

# External-content FTS5 tables need these to stay in sync with their source table.
FTS_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.id, old.content);
  INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_fts_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_fts_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_fts_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
  INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
END;
"""


@dataclasses.dataclass(frozen=True)
class StoredMessage:
    id: int
    guild_id: int
    channel_id: int
    channel_name: str
    author_id: int
    author_name: str
    content: str
    created_at: int
    is_bot: bool


@dataclasses.dataclass(frozen=True)
class StoredMemory:
    id: int
    author_id: int | None
    content: str
    created_at: int


@dataclasses.dataclass(frozen=True)
class PendingReaction:
    id: int
    channel_id: int
    target_message_id: int | None
    emoji: str


# Keep in sync with MAX_ACTIVE_JOBS in atelier_agent/pi/atelier-tools.ts.
MAX_ACTIVE_JOBS = 5
_JOB_COLUMNS = (
    "id, guild_id, channel_id, title, task, base_job_id, status, requester_id, trigger_message_id, summary,"
    " created_at, started_at, finished_at, site_name"
)


@dataclasses.dataclass(frozen=True)
class CodingJob:
    id: int
    guild_id: int
    channel_id: int
    title: str
    task: str
    base_job_id: int | None
    status: str
    requester_id: int | None
    trigger_message_id: int | None
    summary: str
    created_at: int
    started_at: int | None
    finished_at: int | None
    site_name: str | None = None


@dataclasses.dataclass(frozen=True)
class PendingFile:
    filename: str
    data: bytes


class Store:
    def __init__(self, path: str | os.PathLike) -> None:
        self.path = os.path.abspath(os.fspath(path))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._lock = threading.Lock()
        self._settings_cache: dict[str, str | None] = {}
        self._opt_cache: dict[int, str | None] = {}
        self._summon_cache: dict[int, tuple[str, ...]] = {}
        self._profile_cache: dict[int, tuple[str, str]] = {}
        self._tz_cache: dict[int, str | None] = {}
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA temp_store=MEMORY")
            self._db.execute("PRAGMA cache_size=-16000")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.execute("PRAGMA foreign_keys=ON")
            for table, col, ddl in (
                ("coding_jobs", "site_name", "TEXT"),
                ("coding_jobs", "turn_slot", "TEXT NOT NULL DEFAULT ''"),
                ("pending_reactions", "turn_slot", "TEXT NOT NULL DEFAULT ''"),
                ("pending_files", "turn_slot", "TEXT NOT NULL DEFAULT ''"),
            ):
                columns = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
                if columns and col not in columns:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            self._db.executescript(SCHEMA + FTS_TRIGGERS)
            self._db.commit()

    def opt_status(self, user_id: int) -> str | None:
        with self._lock:
            if user_id in self._opt_cache:
                return self._opt_cache[user_id]
            row = self._db.execute("SELECT status FROM users WHERE user_id=?", (user_id,)).fetchone()
            status = row[0] if row else None
            self._opt_cache[user_id] = status
            return status

    def set_opt(self, user_id: int, status: str) -> None:
        if status not in ("in", "out"):
            raise ValueError(f"invalid opt status: {status!r}")
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO users(user_id, status, updated_at) VALUES (?, ?, ?)",
                (user_id, status, int(time.time())),
            )
            self._opt_cache[user_id] = status
            if status == "out":
                self._db.execute(
                    "DELETE FROM message_reactions WHERE user_id=? OR message_id IN (SELECT id FROM messages WHERE author_id=?)",
                    (user_id, user_id),
                )
                self._db.execute("DELETE FROM messages WHERE author_id=?", (user_id,))
                self._db.execute("DELETE FROM memories WHERE author_id=?", (user_id,))
                self._db.execute("DELETE FROM user_timezones WHERE user_id=?", (user_id,))
                self._db.execute("DELETE FROM user_profiles WHERE user_id=?", (user_id,))
                self._db.execute("DELETE FROM user_summon_words WHERE user_id=?", (user_id,))
                self._db.execute("DELETE FROM coding_jobs WHERE requester_id=?", (user_id,))
                self._tz_cache.pop(user_id, None)
                self._profile_cache.pop(user_id, None)
                self._summon_cache.pop(user_id, None)

    def add_message(self, m: StoredMessage) -> None:
        with self._lock, self._db:
            self._db.execute(
                # Upsert, not INSERT OR REPLACE: REPLACE skips the delete trigger and leaves stale FTS rows.
                "INSERT INTO messages"
                "(id, guild_id, channel_id, channel_name, author_id, author_name, content, created_at, is_bot)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET guild_id=excluded.guild_id, channel_id=excluded.channel_id,"
                " channel_name=excluded.channel_name, author_id=excluded.author_id,"
                " author_name=excluded.author_name, content=excluded.content,"
                " created_at=excluded.created_at, is_bot=excluded.is_bot",
                (
                    m.id, m.guild_id, m.channel_id, m.channel_name, m.author_id,
                    m.author_name, m.content, m.created_at, int(m.is_bot),
                ),
            )

    def message_by_id(self, message_id: int) -> StoredMessage | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, guild_id, channel_id, channel_name, author_id, author_name, content,"
                " created_at, is_bot FROM messages WHERE id=?",
                (message_id,),
            ).fetchone()
        return StoredMessage(*row[:8], bool(row[8])) if row else None

    def edit_message(self, message_id: int, content: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE messages SET content=? WHERE id=?", (content, message_id))

    def delete_message(self, message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM message_reactions WHERE message_id=?", (message_id,))
            self._db.execute("DELETE FROM messages WHERE id=?", (message_id,))

    def messages_after(self, channel_id: int, after_id: int, limit: int) -> list[StoredMessage]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, guild_id, channel_id, channel_name, author_id, author_name, content,"
                " created_at, is_bot FROM messages WHERE channel_id=? AND id>?"
                " ORDER BY id DESC LIMIT ?",
                (channel_id, after_id, limit),
            ).fetchall()
        return [StoredMessage(*r[:8], bool(r[8])) for r in reversed(rows)]

    def recent_messages(self, channel_id: int, before_id: int | None, limit: int) -> list[StoredMessage]:
        with self._lock:
            if before_id is None:
                rows = self._db.execute(
                    "SELECT id, guild_id, channel_id, channel_name, author_id, author_name, content,"
                    " created_at, is_bot FROM messages WHERE channel_id=?"
                    " ORDER BY id DESC LIMIT ?",
                    (channel_id, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT id, guild_id, channel_id, channel_name, author_id, author_name, content,"
                    " created_at, is_bot FROM messages WHERE channel_id=? AND id<?"
                    " ORDER BY id DESC LIMIT ?",
                    (channel_id, before_id, limit),
                ).fetchall()
        return [StoredMessage(*r[:8], bool(r[8])) for r in reversed(rows)]

    def last_active_channel_id(self, guild_id: int) -> int | None:
        with self._lock:
            row = self._db.execute(
                "SELECT channel_id FROM messages WHERE guild_id=? ORDER BY id DESC LIMIT 1",
                (guild_id,),
            ).fetchone()
        return int(row[0]) if row else None

    def indexed_channel_ids(self, guild_id: int) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT channel_id FROM messages WHERE guild_id=?"
                " UNION SELECT DISTINCT channel_id FROM message_reactions WHERE guild_id=?"
                " UNION SELECT DISTINCT channel_id FROM channel_state",
                (guild_id, guild_id),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def purge_channels(self, channel_ids: Iterable[int]) -> int:
        ids = list(dict.fromkeys(int(cid) for cid in channel_ids))
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._lock, self._db:
            self._db.execute(
                f"DELETE FROM message_reactions WHERE channel_id IN ({placeholders})",
                ids,
            )
            self._db.execute(
                f"DELETE FROM jev_log WHERE channel_id IN ({placeholders})",
                ids,
            )
            cur = self._db.execute(
                f"DELETE FROM messages WHERE channel_id IN ({placeholders})",
                ids,
            )
            self._db.execute(
                f"DELETE FROM channel_state WHERE channel_id IN ({placeholders})",
                ids,
            )
        return cur.rowcount

    def last_seen(self, channel_id: int) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT last_seen_id FROM channel_state WHERE channel_id=?", (channel_id,)
            ).fetchone()
        return row[0] if row else 0

    def set_last_seen(self, channel_id: int, message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO channel_state(channel_id, last_seen_id) VALUES (?, ?)"
                " ON CONFLICT(channel_id) DO UPDATE SET"
                " last_seen_id = MAX(channel_state.last_seen_id, excluded.last_seen_id)",
                (channel_id, message_id),
            )

    def upsert_profile(self, user_id: int, display_name: str, username: str) -> None:
        profile = (display_name, username)
        with self._lock:
            if self._profile_cache.get(user_id) == profile:
                return
            with self._db:
                self._db.execute(
                    "INSERT INTO user_profiles(user_id, display_name, username, updated_at)"
                    " VALUES (?, ?, ?, ?)"
                    " ON CONFLICT(user_id) DO UPDATE SET"
                    " display_name=excluded.display_name, username=excluded.username, updated_at=excluded.updated_at",
                    (user_id, display_name, username, int(time.time())),
                )
            self._profile_cache[user_id] = profile

    def get_profiles(self, user_ids: Iterable[int]) -> dict[int, tuple[str, str]]:
        ids = list(dict.fromkeys(user_ids))
        if not ids:
            return {}
        result: dict[int, tuple[str, str]] = {}
        missing: list[int] = []
        with self._lock:
            for uid in ids:
                cached = self._profile_cache.get(uid)
                if cached is not None:
                    result[uid] = cached
                else:
                    missing.append(uid)
            if missing:
                placeholders = ",".join("?" for _ in missing)
                rows = self._db.execute(
                    f"SELECT user_id, display_name, username FROM user_profiles WHERE user_id IN ({placeholders})",
                    missing,
                ).fetchall()
                for uid, display_name, username in rows:
                    profile = (display_name, username)
                    self._profile_cache[uid] = profile
                    result[uid] = profile
        return result

    def get_summon_words(self, user_id: int) -> list[str]:
        with self._lock:
            cached = self._summon_cache.get(user_id)
            if cached is not None:
                return list(cached)
            rows = self._db.execute(
                "SELECT word FROM user_summon_words WHERE user_id=? ORDER BY word",
                (user_id,),
            ).fetchall()
            words = tuple(row[0] for row in rows)
            self._summon_cache[user_id] = words
            return list(words)

    def add_summon_word(self, user_id: int, word: str) -> bool:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO user_summon_words(user_id, word, created_at) VALUES (?, ?, ?)",
                (user_id, word, int(time.time())),
            )
            self._summon_cache.pop(user_id, None)
        return cur.rowcount > 0

    def remove_summon_word(self, user_id: int, word: str) -> bool:
        with self._lock, self._db:
            cur = self._db.execute(
                "DELETE FROM user_summon_words WHERE user_id=? AND word=?",
                (user_id, word),
            )
            self._summon_cache.pop(user_id, None)
        return cur.rowcount > 0

    def clear_summon_words(self, user_id: int) -> int:
        with self._lock, self._db:
            cur = self._db.execute(
                "DELETE FROM user_summon_words WHERE user_id=?",
                (user_id,),
            )
            self._summon_cache.pop(user_id, None)
        return cur.rowcount

    def is_admin(self, user_id: int) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM agent_admins WHERE user_id=?", (user_id,)
            ).fetchone()
        return row is not None

    def list_admins(self) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT user_id FROM agent_admins ORDER BY created_at, user_id"
            ).fetchall()
        return [int(row[0]) for row in rows]

    def add_admin(self, user_id: int, added_by: int) -> bool:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO agent_admins(user_id, added_by, created_at) VALUES (?, ?, ?)",
                (user_id, added_by, int(time.time())),
            )
        return cur.rowcount > 0

    def remove_admin(self, user_id: int) -> bool:
        with self._lock, self._db:
            cur = self._db.execute(
                "DELETE FROM agent_admins WHERE user_id=?", (user_id,)
            )
        return cur.rowcount > 0

    def clear_admins(self) -> int:
        with self._lock, self._db:
            cur = self._db.execute("DELETE FROM agent_admins")
        return cur.rowcount

    def relevant_memories(
        self,
        guild_id: int,
        user_ids: Iterable[int],
        *,
        per_turn_user_limit: int = 8,
        server_limit: int = 6,
    ) -> list[StoredMemory]:
        ids = list(dict.fromkeys(user_ids))
        with self._lock:
            rows: list[tuple] = []
            if ids:
                placeholders = ",".join("?" for _ in ids)
                rows.extend(
                    self._db.execute(
                        f"SELECT m.id, m.author_id, m.content, m.created_at FROM memories m"
                        f" LEFT JOIN users u ON u.user_id = m.author_id"
                        f" WHERE m.guild_id=? AND m.author_id IN ({placeholders})"
                        f" AND (u.status IS NULL OR u.status != 'out')"
                        f" ORDER BY m.id DESC LIMIT ?",
                        (guild_id, *ids, per_turn_user_limit),
                    ).fetchall()
                )
            rows.extend(
                self._db.execute(
                    "SELECT id, author_id, content, created_at FROM memories"
                    " WHERE guild_id=? AND author_id IS NULL"
                    " ORDER BY id DESC LIMIT ?",
                    (guild_id, server_limit),
                ).fetchall()
            )
        seen: set[int] = set()
        result: list[StoredMemory] = []
        for row in rows:
            if row[0] not in seen:
                seen.add(row[0])
                result.append(StoredMemory(*row))
        return result

    def record_dream(
        self,
        guild_id: int,
        channel_id: int,
        tokens_before: int,
        saved_count: int,
        forgotten_count: int,
        summary: str,
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO dream_log(guild_id, channel_id, tokens_before, saved_count, forgotten_count, summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild_id, channel_id, tokens_before, saved_count, forgotten_count, summary[:500], int(time.time())),
            )

    def add_reaction(
        self, message_id: int, guild_id: int, channel_id: int, user_id: int, emoji: str
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO message_reactions(message_id, guild_id, channel_id, user_id, emoji, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (message_id, guild_id, channel_id, user_id, emoji, int(time.time())),
            )

    def remove_reaction(self, message_id: int, user_id: int, emoji: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM message_reactions WHERE message_id=? AND user_id=? AND emoji=?",
                (message_id, user_id, emoji),
            )

    def clear_message_reactions(self, message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM message_reactions WHERE message_id=?", (message_id,))

    def clear_emoji_reactions(self, message_id: int, emoji: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM message_reactions WHERE message_id=? AND emoji=?",
                (message_id, emoji),
            )

    def reactions_for_messages(
        self, message_ids: Iterable[int]
    ) -> dict[int, list[tuple[str, int]]]:
        ids = list(dict.fromkeys(message_ids))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._db.execute(
                f"SELECT r.message_id, r.emoji, r.user_id FROM message_reactions r"
                f" LEFT JOIN users u ON u.user_id = r.user_id"
                f" WHERE r.message_id IN ({placeholders})"
                f" AND (u.status IS NULL OR u.status != 'out')"
                f" ORDER BY r.created_at, r.user_id",
                ids,
            ).fetchall()
        grouped: dict[int, list[tuple[str, int]]] = {}
        for message_id, emoji, user_id in rows:
            grouped.setdefault(message_id, []).append((emoji, user_id))
        return grouped

    def reaction_count(self, message_id: int, emoji: str, *, exclude_user_id: int | None = None) -> int:
        with self._lock:
            if exclude_user_id is not None:
                row = self._db.execute(
                    "SELECT count(*) FROM message_reactions WHERE message_id=? AND emoji=? AND user_id!=?",
                    (message_id, emoji, exclude_user_id),
                ).fetchone()
            else:
                row = self._db.execute(
                    "SELECT count(*) FROM message_reactions WHERE message_id=? AND emoji=?",
                    (message_id, emoji),
                ).fetchone()
        return int(row[0]) if row else 0

    def pop_pending_reactions(self, channel_id: int, turn_slot: str = "") -> list[PendingReaction]:
        with self._lock, self._db:
            rows = self._db.execute(
                "SELECT id, channel_id, target_message_id, emoji FROM pending_reactions"
                " WHERE channel_id=? AND turn_slot=? ORDER BY id",
                (channel_id, turn_slot),
            ).fetchall()
            if rows:
                self._db.execute(
                    "DELETE FROM pending_reactions WHERE channel_id=? AND turn_slot=?",
                    (channel_id, turn_slot),
                )
        return [PendingReaction(*row) for row in rows]

    def clear_pending_reactions(self, channel_id: int, turn_slot: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM pending_reactions WHERE channel_id=? AND turn_slot=?",
                (channel_id, turn_slot),
            )

    def pop_pending_files(self, channel_id: int, turn_slot: str = "") -> list[PendingFile]:
        with self._lock, self._db:
            rows = self._db.execute(
                "DELETE FROM pending_files WHERE channel_id=? AND turn_slot=? RETURNING id, filename, data",
                (channel_id, turn_slot),
            ).fetchall()
        return [PendingFile(filename, data) for _, filename, data in sorted(rows)]

    def clear_pending_files(self, channel_id: int, turn_slot: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM pending_files WHERE channel_id=? AND turn_slot=?",
                (channel_id, turn_slot),
            )

    def clear_pending_jobs(self, channel_id: int, turn_slot: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM coding_jobs WHERE channel_id=? AND turn_slot=? AND status='pending'",
                (channel_id, turn_slot),
            )

    def claim_pending_jobs(
        self, channel_id: int, requester_id: int, trigger_message_id: int, turn_slot: str = ""
    ) -> list[CodingJob]:
        """Jobs the agent queued this turn start running on behalf of the member who triggered it."""
        with self._lock, self._db:
            rows = self._db.execute(
                "UPDATE coding_jobs SET status='running', requester_id=?, trigger_message_id=?, started_at=?"
                f" WHERE channel_id=? AND turn_slot=? AND status='pending' RETURNING {_JOB_COLUMNS}",
                (requester_id, trigger_message_id, int(time.time()), channel_id, turn_slot),
            ).fetchall()
        return [CodingJob(*row) for row in sorted(rows)]

    def finish_job(self, job_id: int, status: str, summary: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE coding_jobs SET status=?, summary=?, finished_at=? WHERE id=?",
                (status, summary[:2000], int(time.time()), job_id),
            )

    def get_job(self, job_id: int) -> CodingJob | None:
        with self._lock:
            row = self._db.execute(f"SELECT {_JOB_COLUMNS} FROM coding_jobs WHERE id=?", (job_id,)).fetchone()
        return CodingJob(*row) if row else None

    def active_jobs(self) -> list[CodingJob]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_JOB_COLUMNS} FROM coding_jobs WHERE status='running' ORDER BY id"
            ).fetchall()
        return [CodingJob(*row) for row in rows]

    def interrupt_running_jobs(self) -> list[CodingJob]:
        """At startup: jobs from a previous process can't resume, so mark them interrupted."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM coding_jobs WHERE status='pending'")
            rows = self._db.execute(
                "UPDATE coding_jobs SET status='interrupted', finished_at=?"
                f" WHERE status='running' RETURNING {_JOB_COLUMNS}",
                (int(time.time()),),
            ).fetchall()
        return [CodingJob(*row) for row in sorted(rows)]

    def sync_guild_emojis(self, guild_id: int, emojis: Iterable[tuple[int, str, bool]]) -> None:
        items = [(guild_id, eid, name, int(animated)) for eid, name, animated in emojis]
        with self._lock, self._db:
            self._db.execute("DELETE FROM guild_emojis WHERE guild_id=?", (guild_id,))
            if items:
                self._db.executemany(
                    "INSERT INTO guild_emojis(guild_id, emoji_id, name, animated) VALUES (?, ?, ?, ?)",
                    items,
                )

    def get_setting(self, key: str) -> str | None:
        with self._lock:
            if key in self._settings_cache:
                return self._settings_cache[key]
            row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            val = row[0] if row else None
            self._settings_cache[key] = val
            return val

    def set_setting(self, key: str, value: str | None) -> None:
        with self._lock, self._db:
            if value is None:
                self._db.execute("DELETE FROM settings WHERE key=?", (key,))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value)
                )
            self._settings_cache[key] = value

    def get_timezone(self, user_id: int) -> str | None:
        with self._lock:
            if user_id in self._tz_cache:
                return self._tz_cache[user_id]
            row = self._db.execute(
                "SELECT timezone FROM user_timezones WHERE user_id=?", (user_id,)
            ).fetchone()
            tz = row[0] if row else None
            self._tz_cache[user_id] = tz
            return tz

    def set_timezone(self, user_id: int, timezone: str | None) -> None:
        with self._lock, self._db:
            if timezone is None:
                self._db.execute("DELETE FROM user_timezones WHERE user_id=?", (user_id,))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO user_timezones(user_id, timezone, updated_at) VALUES (?, ?, ?)",
                    (user_id, timezone, int(time.time())),
                )
            self._tz_cache[user_id] = timezone

    def export_jsonl(self, guild_id: int) -> bytes:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, guild_id, channel_id, channel_name, author_id, author_name, content,"
                " created_at, is_bot FROM messages WHERE guild_id=? ORDER BY id",
                (guild_id,),
            ).fetchall()
        lines = [
            json.dumps(dataclasses.asdict(StoredMessage(*r[:8], bool(r[8]))), ensure_ascii=False)
            for r in rows
        ]
        return "".join(line + "\n" for line in lines).encode("utf-8")

    def record_jev_check(
        self,
        guild_id: int,
        channel_id: int,
        batch_size: int,
        *,
        candidate_message_id: int | None = None,
        hint: str = "",
        reason: str = "",
        confidence: float = 0.0,
        outcome: str = "skip",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        created_at: int | None = None,
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO jev_log(guild_id, channel_id, batch_size, candidate_message_id, hint, reason,"
                " confidence, outcome, prompt_tokens, completion_tokens, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    guild_id,
                    channel_id,
                    batch_size,
                    candidate_message_id,
                    hint[:40],
                    reason[:120],
                    float(confidence),
                    outcome[:24],
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(time.time() if created_at is None else created_at),
                ),
            )

    def jev_daily_stats(self, since_ts: int | None = None) -> dict[str, int]:
        cutoff = int(time.time()) - 86400 if since_ts is None else int(since_ts)
        with self._lock:
            row = self._db.execute(
                "SELECT count(*),"
                " sum(CASE WHEN candidate_message_id IS NOT NULL THEN 1 ELSE 0 END),"
                " sum(CASE WHEN outcome='reacted' THEN 1 ELSE 0 END),"
                " sum(CASE WHEN outcome='vetoed' THEN 1 ELSE 0 END),"
                " sum(CASE WHEN outcome='shadow' THEN 1 ELSE 0 END),"
                " sum(prompt_tokens),"
                " sum(completion_tokens)"
                " FROM jev_log WHERE created_at >= ?",
                (cutoff,),
            ).fetchone()
        return {
            "calls": int(row[0] or 0),
            "candidates": int(row[1] or 0),
            "reacted": int(row[2] or 0),
            "vetoed": int(row[3] or 0),
            "shadow": int(row[4] or 0),
            "prompt_tokens": int(row[5] or 0),
            "completion_tokens": int(row[6] or 0),
        }

    def stats(self) -> dict[str, int]:
        with self._lock:
            users = dict(
                self._db.execute("SELECT status, count(*) FROM users GROUP BY status").fetchall()
            )
            messages = self._db.execute("SELECT count(*) FROM messages").fetchone()[0]
            memories = self._db.execute("SELECT count(*) FROM memories").fetchone()[0]
            reactions = self._db.execute("SELECT count(*) FROM message_reactions").fetchone()[0]
            dreams = self._db.execute("SELECT count(*) FROM dream_log").fetchone()[0]
        return {
            "users_in": users.get("in", 0),
            "users_out": users.get("out", 0),
            "messages": messages,
            "memories": memories,
            "reactions": reactions,
            "dreams": dreams,
        }
