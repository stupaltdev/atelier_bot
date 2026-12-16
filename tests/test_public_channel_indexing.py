import asyncio
import datetime
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import atelier_agent.cog as cog
from atelier_agent.runtime import AgentRuntime, RuntimeConfig, _Child, _wrap_turn
from atelier_agent.store import Store, StoredMessage


def _perms(*, view_channel: bool = True, read_message_history: bool = True) -> discord.Permissions:
    return discord.Permissions(
        view_channel=view_channel,
        read_message_history=read_message_history,
    )


def _make_guild(guild_id: int = 1, *, channels=None, threads=None):
    default_role = MagicMock()
    default_role.is_default.return_value = True
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.default_role = default_role
    guild.self_role = None
    guild.emojis = []
    by_id = {}
    for ch in channels or ():
        by_id[ch.id] = ch
    for th in threads or ():
        by_id[th.id] = th
    guild.threads = list(threads or ())
    guild.get_channel.side_effect = lambda cid: by_id.get(cid)
    guild.get_channel_or_thread.side_effect = lambda cid: by_id.get(cid)
    return guild


def _make_text_channel(
    cid: int,
    name: str,
    guild,
    *,
    view_channel: bool = True,
    read_message_history: bool = True,
    threads=(),
):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = cid
    ch.name = name
    ch.guild = guild
    ch.type = discord.ChannelType.text
    ch.threads = list(threads)
    ch.permissions_for.return_value = _perms(
        view_channel=view_channel,
        read_message_history=read_message_history,
    )
    return ch


def _make_thread(cid: int, name: str, guild, parent, *, private: bool = False):
    th = MagicMock(spec=discord.Thread)
    th.id = cid
    th.name = name
    th.guild = guild
    th.parent = parent
    th.parent_id = parent.id if parent is not None else None
    th.type = discord.ChannelType.private_thread if private else discord.ChannelType.public_thread
    th.is_private.return_value = private
    if parent is not None:
        th.permissions_for.side_effect = parent.permissions_for
    else:
        th.permissions_for.side_effect = discord.ClientException("Parent channel not found")
    return th


class PublicChannelVisibilityTests(unittest.TestCase):
    def setUp(self):
        self._orig_guild_id = cog._guild_id
        cog._guild_id = 1

    def tearDown(self):
        cog._guild_id = self._orig_guild_id

    def test_is_public_channel_checks_everyone_permissions_and_threads(self):
        guild = _make_guild(1)
        public_ch = _make_text_channel(10, "general", guild, view_channel=True, read_message_history=True)
        private_ch = _make_text_channel(20, "mod-chat", guild, view_channel=False, read_message_history=True)
        no_hist_ch = _make_text_channel(30, "dropbox", guild, view_channel=True, read_message_history=False)

        pub_thread_in_pub = _make_thread(11, "pub-thread", guild, public_ch, private=False)
        priv_thread_in_pub = _make_thread(12, "priv-thread", guild, public_ch, private=True)
        pub_thread_in_priv = _make_thread(21, "mod-thread", guild, private_ch, private=False)
        orphan_thread = _make_thread(22, "orphan", guild, None, private=False)

        other_guild = _make_guild(999)
        other_guild_ch = _make_text_channel(40, "general", other_guild)
        dm_ch = MagicMock(spec=discord.DMChannel)
        dm_ch.guild = None

        self.assertTrue(cog._is_public_channel(public_ch))
        self.assertTrue(cog._is_public_channel(pub_thread_in_pub))

        self.assertFalse(cog._is_public_channel(private_ch))
        self.assertFalse(cog._is_public_channel(no_hist_ch))
        self.assertFalse(cog._is_public_channel(priv_thread_in_pub))
        self.assertFalse(cog._is_public_channel(pub_thread_in_priv))
        self.assertFalse(cog._is_public_channel(orphan_thread))
        self.assertFalse(cog._is_public_channel(other_guild_ch))
        self.assertFalse(cog._is_public_channel(dm_ch))
        self.assertFalse(cog._is_public_channel(None))

    def test_clean_text_does_not_reveal_private_channel_names(self):
        guild = _make_guild(1)
        public_ch = _make_text_channel(100, "general", guild, view_channel=True, read_message_history=True)
        private_ch = _make_text_channel(200, "secret-staff", guild, view_channel=False, read_message_history=True)

        msg = MagicMock(spec=discord.Message)
        msg.guild = guild
        msg.channel_mentions = [public_ch, private_ch]
        msg.mentions = []
        msg.role_mentions = []

        cleaned = cog._clean_text("check <#100> and <#200>", msg)
        self.assertIn("#general", cleaned)
        self.assertNotIn("secret-staff", cleaned)
        self.assertIn("<#200>", cleaned)


class StorePurgeAndRuntimePrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "atelier.sqlite"
        self.store = Store(self.db_path)
        self._orig_store = cog.store
        self._orig_bot = cog._bot
        self._orig_guild_id = cog._guild_id
        cog.store = self.store
        cog._guild_id = 1

    async def asyncTearDown(self):
        cog.store = self._orig_store
        cog._bot = self._orig_bot
        cog._guild_id = self._orig_guild_id
        self.store._db.close()
        self._tmp.cleanup()

    def test_purge_channels_removes_messages_fts_reactions_and_state(self):
        self.store.add_message(StoredMessage(1, 1, 100, "general", 10, "Alice", "public hello world", 1000, False))
        self.store.add_message(StoredMessage(2, 1, 200, "mod-chat", 11, "Mod", "secretbanplan alpha", 1001, False))
        self.store.add_reaction(1, 1, 100, 10, "🔥")
        self.store.add_reaction(2, 1, 200, 11, "👀")
        self.store.set_last_seen(100, 1)
        self.store.set_last_seen(200, 2)

        self.assertEqual(set(self.store.indexed_channel_ids(1)), {100, 200})

        deleted = self.store.purge_channels([200])
        self.assertEqual(deleted, 1)
        self.assertEqual(self.store.indexed_channel_ids(1), [100])
        self.assertIsNotNone(self.store.message_by_id(1))
        self.assertIsNone(self.store.message_by_id(2))
        self.assertEqual(self.store.reactions_for_messages([1, 2]), {1: [("🔥", 10)]})
        self.assertEqual(self.store.last_seen(100), 1)
        self.assertEqual(self.store.last_seen(200), 0)

        # Verify FTS5 index no longer matches purged private messages.
        conn = sqlite3.connect(self.db_path)
        try:
            priv_hits = conn.execute(
                "SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?",
                ('"secretbanplan"',),
            ).fetchall()
            pub_hits = conn.execute(
                "SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?",
                ('"public"',),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(priv_hits, [])
        self.assertEqual(pub_hits, [(1,)])

    async def test_purge_non_public_channels_cleans_private_and_deleted_channels(self):
        guild = _make_guild(1)
        public_ch = _make_text_channel(100, "general", guild, view_channel=True, read_message_history=True)
        private_ch = _make_text_channel(200, "staff", guild, view_channel=False, read_message_history=True)
        priv_thread = _make_thread(201, "secret-thread", guild, public_ch, private=True)
        archived_pub_thread = _make_thread(101, "old-public-thread", guild, public_ch, private=False)

        guild = _make_guild(1, channels=[public_ch, private_ch], threads=[priv_thread])
        public_ch.guild = guild
        private_ch.guild = guild
        priv_thread.guild = guild
        archived_pub_thread.guild = guild

        bot = MagicMock()
        bot.get_channel.return_value = None

        async def fake_fetch(cid):
            if cid == 101:
                return archived_pub_thread
            resp = SimpleNamespace(status=404, reason="Not Found")
            raise discord.NotFound(resp, "Unknown Channel")

        bot.fetch_channel = AsyncMock(side_effect=fake_fetch)
        cog._bot = bot

        for mid, cid, name, text in (
            (1, 100, "general", "public msg"),
            (2, 101, "old-public-thread", "archived public msg"),
            (3, 200, "staff", "private msg"),
            (4, 201, "secret-thread", "private thread msg"),
            (5, 300, "deleted-mod", "deleted channel msg"),
        ):
            self.store.add_message(StoredMessage(mid, 1, cid, name, 10, "User", text, 1000 + mid, False))

        deleted = await cog._purge_non_public_channels(guild)
        self.assertEqual(deleted, 3)
        self.assertEqual(set(self.store.indexed_channel_ids(1)), {100, 101})

    async def test_setup_listeners_only_index_public_channels_and_purge_on_privatize(self):
        listeners: dict[str, list] = {}

        class FakeBot:
            def __init__(self):
                self.user = MagicMock(id=999)
                self._guild = None

            def listen(self, name):
                def decorator(fn):
                    listeners.setdefault(name, []).append(fn)
                    return fn

                return decorator

            def slash_command(self, **_kw):
                return lambda fn: fn

            def create_group(self, *_a, **_kw):
                grp = MagicMock()
                grp.command.return_value = lambda fn: fn
                sub = MagicMock()
                sub.command.return_value = lambda fn: fn
                grp.create_subgroup.return_value = sub
                return grp

            def get_guild(self, gid):
                return self._guild if self._guild and self._guild.id == gid else None

            def get_channel(self, cid):
                return self._guild.get_channel_or_thread(cid) if self._guild else None

        fake_bot = FakeBot()
        with patch.dict(
            os.environ,
            {"ATELIER_GUILD_ID": "1", "ATELIER_DATA_DIR": str(self.tmp_path / "botdata")},
        ):
            cog.setup(fake_bot)

        try:
            public_ch = _make_text_channel(100, "general", None, view_channel=True, read_message_history=True)
            private_ch = _make_text_channel(200, "admin", None, view_channel=False, read_message_history=True)
            pub_thread = _make_thread(101, "topic", None, public_ch, private=False)
            public_ch.threads = [pub_thread]
            guild = _make_guild(1, channels=[public_ch, private_ch], threads=[pub_thread])
            public_ch.guild = guild
            private_ch.guild = guild
            pub_thread.guild = guild
            fake_bot._guild = guild

            cog.store.set_opt(50, "in")

            def _msg(mid, ch, content):
                m = MagicMock(spec=discord.Message)
                m.id = mid
                m.guild = guild
                m.channel = ch
                m.type = discord.MessageType.default
                m.content = content
                m.attachments = []
                m.mentions = []
                m.channel_mentions = []
                m.role_mentions = []
                m.raw_role_mentions = []
                m.mention_everyone = False
                m.created_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
                author = MagicMock()
                author.id = 50
                author.name = "alice"
                author.global_name = "Alice"
                author.bot = False
                m.author = author
                return m

            on_message = listeners["on_message"][0]
            await on_message(_msg(1001, public_ch, "hello public"))
            await on_message(_msg(1002, pub_thread, "hello public thread"))
            await on_message(_msg(1003, private_ch, "top secret mod discussion"))

            self.assertIsNotNone(cog.store.message_by_id(1001))
            self.assertIsNotNone(cog.store.message_by_id(1002))
            self.assertIsNone(cog.store.message_by_id(1003))

            # When general becomes private, both general and its child thread are purged immediately.
            after_private = _make_text_channel(
                100, "general", guild, view_channel=False, read_message_history=True, threads=[pub_thread]
            )
            pub_thread.parent = after_private
            pub_thread.permissions_for.side_effect = after_private.permissions_for
            on_ch_update = listeners["on_guild_channel_update"][0]
            await on_ch_update(public_ch, after_private)

            self.assertIsNone(cog.store.message_by_id(1001))
            self.assertIsNone(cog.store.message_by_id(1002))
        finally:
            cog.store._db.close()

    async def test_private_channel_compaction_skips_dreaming_and_wraps_visibility(self):
        self.assertEqual(
            _wrap_turn(500, "123:1", "hello", channel_public=True),
            "[[atelier_ctx:500:public:123:1]]\nhello",
        )
        self.assertEqual(
            _wrap_turn(500, "123:1", "secret", channel_public=False),
            "[[atelier_ctx:500:private:123:1]]\nsecret",
        )

        rt = AgentRuntime()
        cfg = RuntimeConfig(
            provider="p",
            model="m",
            api_key="k",
            exa_api_key=None,
            db_path=str(self.db_path),
            data_dir=str(self.tmp_path),
            system_prompt="sys",
            guild_id=1,
        )
        child = _Child(
            proc=MagicMock(),
            config=cfg,
            next_id=1,
            last_used=0.0,
            stderr_tail=MagicMock(),
            stderr_task=MagicMock(),
            channel_public=False,
        )

        requests: list[dict] = []

        async def fake_request(_child, payload):
            requests.append(payload)
            if payload["type"] == "get_session_stats":
                return {"data": {"contextUsage": {"tokens": 120_000}}}
            return {"data": {"estimatedTokensAfter": 10_000}}

        dream_mock = AsyncMock()
        with patch.object(rt, "_request", side_effect=fake_request), patch.object(
            rt, "_dream_and_compact", dream_mock
        ):
            await rt._maybe_compact(200, child)

        dream_mock.assert_not_awaited()
        self.assertEqual([r["type"] for r in requests], ["get_session_stats", "compact"])
        self.assertEqual(child.last_context_tokens, 10_000)


if __name__ == "__main__":
    unittest.main()
