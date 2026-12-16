import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import atelier_agent.agent_skills as agent_skills
import atelier_agent.cog as cog
import atelier_agent.prompt as prompt
import atelier_agent.runtime as runtime_mod
from atelier_agent.runtime import (
    HARD_COMPACT_AT_TOKENS,
    REACTION_TIMEOUT,
    AgentRuntime,
    RuntimeConfig,
    _has_repetition_loop,
)
from atelier_agent.store import MAX_ACTIVE_JOBS, CodingJob, Store, StoredMessage


FAKE_PI_SCRIPT = """#!/usr/bin/env python3
import json, os, sys, time

delay = float(os.environ.get("FAKE_PI_DELAY", "0.25"))
tokens = int(os.environ.get("FAKE_PI_TOKENS", "1000"))

for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    rtype = req.get("type")
    if rtype == "get_state":
        print(json.dumps({"id": rid, "type": "response", "command": "get_state", "success": True, "data": {}}), flush=True)
    elif rtype == "new_session":
        print(json.dumps({"id": rid, "type": "response", "command": "new_session", "success": True, "data": {"cancelled": False}}), flush=True)
    elif rtype == "get_last_assistant_text":
        raise SystemExit("unexpected get_last_assistant_text RPC when message_end provided text")
    elif rtype == "prompt":
        msg = req["message"]
        print(json.dumps({"id": rid, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}}), flush=True)
        if delay > 0:
            time.sleep(delay)
        first_line = msg.splitlines()[0]
        last_line = msg.splitlines()[-1]
        reply = f"ok({first_line}|{last_line})"
        print(json.dumps({
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "stop",
                "content": [{"type": "text", "text": reply}],
                "usage": {"input": tokens, "cacheRead": 0, "cacheWrite": 0, "output": 10, "totalTokens": tokens + 10},
            }
        }), flush=True)
        print(json.dumps({"type": "agent_settled", "aborted": False}), flush=True)
"""


def _write_fake_pi(root: Path) -> str:
    path = root / "fake_pi.py"
    path.write_text(FAKE_PI_SCRIPT, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


class StoreAndSkillsTests(unittest.TestCase):
    def test_legacy_migration_caches_and_turn_slot_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE pending_reactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    target_message_id INTEGER,
                    emoji TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE pending_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    data BLOB NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE coding_jobs (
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
                    finished_at INTEGER
                );
                """
            )
            conn.commit()
            conn.close()

            st = Store(db_path)
            self.assertEqual(MAX_ACTIVE_JOBS, 5)

            self.assertIsNone(st.get_setting("model"))
            st.set_setting("model", "deepseek")
            self.assertEqual(st.get_setting("model"), "deepseek")
            st.set_setting("model", None)
            self.assertIsNone(st.get_setting("model"))

            st.set_opt(101, "in")
            self.assertEqual(st.opt_status(101), "in")
            st.upsert_profile(101, "Alice", "alice")
            st.upsert_profile(101, "Alice", "alice")
            self.assertEqual(st.get_profiles([101]), {101: ("Alice", "alice")})
            st.add_summon_word(101, "nib")
            self.assertEqual(st.get_summon_words(101), ["nib"])
            st.set_timezone(101, "UTC")
            self.assertEqual(st.get_timezone(101), "UTC")
            st.set_opt(101, "out")
            self.assertEqual(st.opt_status(101), "out")
            self.assertEqual(st.get_summon_words(101), [])
            self.assertIsNone(st.get_timezone(101))
            self.assertEqual(st.get_profiles([101]), {})

            for mid in range(1, 6):
                st.add_message(
                    StoredMessage(
                        mid,
                        1,
                        500,
                        "general",
                        101 if mid % 2 else 999,
                        "Alice" if mid % 2 else "Nib",
                        f"msg {mid}",
                        1000 + mid,
                        is_bot=(mid % 2 == 0),
                    )
                )
            self.assertEqual(st.last_active_channel_id(1), 500)
            self.assertEqual([m.id for m in st.recent_messages(500, 5, 10)], [1, 2, 3, 4])
            self.assertEqual([m.id for m in st.recent_messages(500, None, 10)], [1, 2, 3, 4, 5])
            ctx = prompt.format_context(st.recent_messages(500, None, 10), bot_id=999)
            self.assertIn("you [msg:2]: msg 2", ctx)

            with st._lock, st._db:
                for i in range(5):
                    slot = f"slot-{i}"
                    st._db.execute(
                        "INSERT INTO pending_reactions(guild_id,channel_id,target_message_id,emoji,created_at,turn_slot)"
                        " VALUES (1,500,?,?,1,?)",
                        (100 + i, f"e{i}", slot),
                    )
                    st._db.execute(
                        "INSERT INTO pending_files(guild_id,channel_id,filename,data,created_at,turn_slot)"
                        " VALUES (1,500,?,?,1,?)",
                        (f"f{i}.txt", f"data{i}".encode(), slot),
                    )
                    st._db.execute(
                        "INSERT INTO coding_jobs(guild_id,channel_id,title,task,status,created_at,turn_slot)"
                        " VALUES (1,500,?,?,'pending',1,?)",
                        (f"job{i}", f"task{i}", slot),
                    )
            for i in range(5):
                slot = f"slot-{i}"
                rx = st.pop_pending_reactions(500, slot)
                fl = st.pop_pending_files(500, slot)
                jb = st.claim_pending_jobs(500, 1000 + i, 2000 + i, slot)
                self.assertEqual([r.emoji for r in rx], [f"e{i}"])
                self.assertEqual([f.filename for f in fl], [f"f{i}.txt"])
                self.assertEqual([j.title for j in jb], [f"job{i}"])
            st._db.close()

    def test_skill_mtime_cache_refreshes_on_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            sdir = root / "demo"
            sdir.mkdir(parents=True)
            smd = sdir / "SKILL.md"
            smd.write_text("---\nname: demo\ndescription: first desc\n---\nbody\n", encoding="utf-8")
            dirs = (str(root),)
            self.assertEqual(agent_skills.load_skills(dirs)[0].description, "first desc")
            self.assertEqual(agent_skills.load_skills(dirs)[0].description, "first desc")
            time.sleep(0.02)
            smd.write_text("---\nname: demo\ndescription: updated desc longer\n---\nbody\n", encoding="utf-8")
            self.assertEqual(agent_skills.load_skills(dirs)[0].description, "updated desc longer")

    def test_repetition_loop_detection(self):
        self.assertFalse(_has_repetition_loop("normal message without any repeated loops"))
        self.assertTrue(_has_repetition_loop("intro " + "repeated phrase block! " * 4))
        self.assertLessEqual(HARD_COMPACT_AT_TOKENS, 120_000)


class ConcurrencyAndAutoPublishTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "atelier.sqlite"
        self.data_dir = self.tmp_path / "data"
        self.data_dir.mkdir()
        self.store = Store(self.db_path)
        self.fake_pi = _write_fake_pi(self.tmp_path)
        self.runtime = AgentRuntime(pi_bin=self.fake_pi)
        self.config = RuntimeConfig(
            provider="testprov",
            model="testmodel",
            api_key="secret-key",
            exa_api_key=None,
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            system_prompt="sys",
            guild_id=1,
            cloudflare_account_id="acc",
            cloudflare_api_token="cf-secret",
            pages_project="atelier-nib-sites",
        )
        cog.store = self.store
        cog.runtime = self.runtime
        cog._guild_id = 1
        cog._bot = MagicMock()
        cog._bot.user = MagicMock(id=999)
        cog._channel_locks.clear()
        cog._channel_overflow_sems.clear()
        cog._overflow_bot_msgs.clear()
        cog._typing_counts.clear()
        cog._typing_events.clear()
        cog._typing_tasks.clear()
        cog._job_notes.clear()

    async def asyncTearDown(self):
        await self.runtime.shutdown_all()
        for task in list(cog._typing_tasks.values()):
            task.cancel()
        if cog._typing_tasks:
            await asyncio.gather(*cog._typing_tasks.values(), return_exceptions=True)
        cog._typing_counts.clear()
        cog._typing_events.clear()
        cog._typing_tasks.clear()
        self.store._db.close()
        self._tmp.cleanup()

    def test_channel_shell_directory_is_private_and_not_exposed_as_a_worker_tool(self):
        shell_dir = self.data_dir / "shell"
        shell_dir.mkdir(mode=0o755)
        for channel_id in (1, None):
            env = self.runtime._channel_env(self.config, self.data_dir, channel_id=channel_id)
            self.assertEqual(Path(env["ATELIER_SHELL_DIR"]), shell_dir)
        if os.name == "posix":
            self.assertEqual(shell_dir.stat().st_mode & 0o777, 0o700)
        self.assertIn("run_shell", runtime_mod.ATELIER_TOOLS.split(","))
        self.assertNotIn("run_shell", runtime_mod.WORKER_TOOLS.split(","))

    def _make_channel(self, cid: int = 500):
        channel = MagicMock()
        channel.id = cid
        channel.name = "general"
        channel.typing_calls = 0

        async def fake_typing():
            channel.typing_calls += 1
            await asyncio.sleep(0.01)

        channel.trigger_typing = fake_typing
        return channel

    def _make_message(self, channel, mid: int, uid: int):
        author = MagicMock()
        author.id = uid
        author.name = f"user{uid}"
        author.global_name = f"User {uid}"
        msg = MagicMock()
        msg.id = mid
        msg.channel = channel
        msg.author = author
        msg.guild = MagicMock(id=1)
        msg.replies = []

        async def fake_reply(content, **kwargs):
            msg.replies.append(content)
            return MagicMock(id=mid + 10_000)

        msg.reply = fake_reply
        return msg

    async def test_five_concurrent_prompts_run_in_parallel_and_recycle_pool(self):
        self.runtime.prewarm(self.config, channel_id=500)
        await asyncio.sleep(0.25)
        self.assertIn(500, self.runtime._children)
        self.assertEqual(len(self.runtime._overflow_idle), 2)

        channel = self._make_channel(500)
        msgs = [self._make_message(channel, 5000 + i, 1000 + i) for i in range(5)]

        with patch.dict(os.environ, {"FAKE_PI_DELAY": "0.3"}), patch.object(cog, "_config", return_value=self.config):
            t0 = time.perf_counter()
            await asyncio.gather(*(cog._run_turn(msgs[i], f"prompt {i}") for i in range(5)))
            elapsed = time.perf_counter() - t0

        for m in msgs:
            self.assertEqual(len(m.replies), 1)
        self.assertLess(elapsed, 1.0, f"5 concurrent turns should not serialize (took {elapsed:.2f}s)")
        self.assertEqual(channel.typing_calls, 1)
        self.assertEqual(len(cog._overflow_bot_msgs), 4)
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.runtime._overflow_idle), 4)

    async def test_channel_typing_back_to_back_never_drops_second_prompt(self):
        channel = self._make_channel(501)
        async with cog._ChannelTyping(channel):
            await asyncio.sleep(0.03)
        # Immediately enter again before old _typing_loop finishes teardown.
        async with cog._ChannelTyping(channel):
            await asyncio.sleep(0.03)
        self.assertGreaterEqual(channel.typing_calls, 2)

    async def test_parallel_image_downloads(self):
        attachments = []
        for _ in range(4):
            att = MagicMock()
            att.content_type = "image/png"
            att.size = 16

            async def read_slow():
                await asyncio.sleep(0.12)
                return b"pngdata"

            att.read = read_slow
            attachments.append(att)
        t0 = time.perf_counter()
        images = await cog._read_images(attachments)
        elapsed = time.perf_counter() - t0
        self.assertEqual(len(images), 4)
        self.assertLess(elapsed, 0.3)

    async def test_reaction_runs_on_overflow_and_sees_newer_messages(self):
        channel = self._make_channel(700)
        for mid in (10, 20, 30):
            self.store.add_message(
                StoredMessage(mid, 1, 700, "general", 100 + mid, f"U{mid}", f"line {mid}", 1000 + mid, is_bot=False)
            )
        old_msg = self._make_message(channel, 10, 110)
        real_msg = self._make_message(channel, 40, 140)

        captured_prompts: list[str] = []
        primary_calls: list[int] = []
        overflow_timeouts: list[float | None] = []
        orig_ask = self.runtime.ask
        orig_overflow = self.runtime.ask_overflow

        async def spy_ask(cid, cfg, msg, *a, **kw):
            primary_calls.append(cid)
            return await orig_ask(cid, cfg, msg, *a, **kw)

        async def spy_overflow(cid, cfg, msg, *a, **kw):
            captured_prompts.append(msg)
            overflow_timeouts.append(kw.get("timeout"))
            return await orig_overflow(cid, cfg, msg, *a, **kw)

        with patch.dict(os.environ, {"FAKE_PI_DELAY": "0.2"}), patch.object(cog, "_config", return_value=self.config), \
             patch.object(self.runtime, "ask", side_effect=spy_ask), \
             patch.object(self.runtime, "ask_overflow", side_effect=spy_overflow):
            rx_task = asyncio.create_task(cog._run_turn(old_msg, "someone reacted", reaction_event=True))
            await asyncio.sleep(0.02)
            self.assertFalse(cog._channel_lock(700).locked())
            real_task = asyncio.create_task(cog._run_turn(real_msg, "hey nib"))
            await asyncio.gather(rx_task, real_task)

        self.assertEqual(primary_calls, [700])
        self.assertEqual(overflow_timeouts, [REACTION_TIMEOUT])
        self.assertIn("line 20", captured_prompts[0])
        self.assertIn("line 30", captured_prompts[0])

    async def test_idle_deferred_compaction_debounces_and_fires_when_quiet(self):
        compacted: list[int] = []

        async def fake_compact(cid, _child):
            compacted.append(cid)

        with patch.dict(os.environ, {"FAKE_PI_DELAY": "0.05", "FAKE_PI_TOKENS": "105000"}), \
             patch.object(runtime_mod, "MAINTENANCE_IDLE_SECONDS", 0.3), \
             patch.object(runtime_mod, "MAINTENANCE_URGENT_SECONDS", 0.05), \
             patch.object(self.runtime, "_maybe_compact", side_effect=fake_compact):
            await self.runtime.ask(701, self.config, "turn 1")
            self.assertIn(701, self.runtime._maintenance_sleeping)
            await asyncio.sleep(0.12)
            self.assertEqual(compacted, [])
            await self.runtime.ask(701, self.config, "turn 2")
            await asyncio.sleep(0.18)
            self.assertEqual(compacted, [])
            await asyncio.sleep(0.2)
            self.assertEqual(compacted, [701])

    async def test_global_overflow_cap_and_primary_lru_eviction(self):
        max_active = 0
        orig_prompt = self.runtime._prompt

        async def track_prompt(child, *a, **kw):
            nonlocal max_active
            max_active = max(max_active, len(self.runtime._overflow_active))
            return await orig_prompt(child, *a, **kw)

        with patch.dict(
            os.environ,
            {"FAKE_PI_DELAY": "0.15", "ATELIER_MAX_OVERFLOW_WORKERS": "2", "ATELIER_MAX_PRIMARY_CHILDREN": "3"},
        ), patch.object(self.runtime, "_prompt", side_effect=track_prompt):
            await asyncio.gather(*(self.runtime.ask_overflow(600 + i, self.config, f"hi {i}") for i in range(5)))
            self.assertLessEqual(max_active, 2)

            for cid in (801, 802, 803, 804, 805):
                await self.runtime.ask(cid, self.config, f"hi {cid}")
            self.assertLessEqual(len(self.runtime._children), 3)
            self.assertIn(805, self.runtime._children)
            self.assertNotIn(801, self.runtime._children)

    async def test_website_job_auto_publishes_and_handles_publish_failure(self):
        job_id = 42
        work = AgentRuntime.job_workspace(str(self.data_dir), job_id)
        work.mkdir(parents=True)
        (work / "index.html").write_text("<h1>hello</h1>", encoding="utf-8")
        job = CodingJob(
            id=job_id,
            guild_id=1,
            channel_id=500,
            title="my-site",
            task="build it",
            base_job_id=None,
            status="running",
            requester_id=1001,
            trigger_message_id=5001,
            summary="",
            created_at=1,
            started_at=1,
            finished_at=None,
            site_name="my-site",
        )
        channel = self._make_channel(500)
        trig = self._make_message(channel, 5001, 1001)
        delivered: list[str] = []

        async def fake_deliver(_j, _trig, _auth, text, _files):
            delivered.append(text)

        with patch.object(self.runtime, "run_job", new=AsyncMock(return_value="built your site")), \
             patch.object(cog, "_publish_site", new=AsyncMock(return_value="https://sites.example.com/my-site/")), \
             patch.object(cog, "_deliver_job", new=fake_deliver):
            await cog._run_job(job, trig, trig.author, self.config)

        self.assertEqual(len(delivered), 1)
        self.assertIn("live at https://sites.example.com/my-site/", delivered[0])
        self.assertNotIn("ask me to publish", delivered[0])
        self.assertTrue((self.data_dir / "websites" / "my-site" / "index.html").is_file())
        self.assertTrue(any("live at https://sites.example.com/my-site/" in n for n in cog._job_notes[500]))

        delivered.clear()
        with patch.object(self.runtime, "run_job", new=AsyncMock(return_value="updated site")), \
             patch.object(cog, "_publish_site", new=AsyncMock(side_effect=runtime_mod.AgentError("Cloudflare 500"))), \
             patch.object(cog, "_deliver_job", new=fake_deliver):
            await cog._run_job(job, trig, trig.author, self.config)

        self.assertIn("publish failed: Cloudflare 500", delivered[0])


if __name__ == "__main__":
    unittest.main()
