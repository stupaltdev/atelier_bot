import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import atelier_agent.cog as cog
import atelier_agent.jev as jev
import atelier_agent.prompt as prompt
from atelier_agent.store import Store, StoredMessage


def _msg(
    mid: int,
    content: str,
    *,
    author_id: int = 101,
    author_name: str = "Juniper",
    channel_id: int = 500,
    guild_id: int = 1,
    created_at: int | None = None,
    is_bot: bool = False,
) -> StoredMessage:
    return StoredMessage(
        id=mid,
        guild_id=guild_id,
        channel_id=channel_id,
        channel_name="general",
        author_id=author_id,
        author_name=author_name,
        content=content,
        created_at=int(time.time()) if created_at is None else created_at,
        is_bot=is_bot,
    )


class JevParsingAndFormattingTests(unittest.TestCase):
    def test_truncate_and_format_batch(self):
        long_text = "hello   world\n\n" + ("a" * 300)
        truncated = jev.truncate_message(long_text, max_chars=40)
        self.assertLessEqual(len(truncated), 40)
        self.assertTrue(truncated.endswith("…"))
        self.assertNotIn("\n", truncated)

        msgs = [_msg(i, f"message {i} " + ("x" * 100), author_id=101) for i in range(1, 15)]
        batch_text, valid_ids = jev.format_batch(
            msgs,
            channel_name="general",
            profiles={101: ("Juni", "juniper")},
            max_chars=50,
            max_messages=5,
        )
        self.assertEqual(valid_ids, {10, 11, 12, 13, 14})
        self.assertIn("Channel: #general", batch_text)
        self.assertIn("[msg:14] Juni:", batch_text)
        self.assertNotIn("[msg:9]", batch_text)

    def test_parse_jev_response_validation(self):
        valid_ids = {1001, 1002}
        self.assertIsNone(jev.parse_jev_response('{"react": false}', valid_ids))

        cand = jev.parse_jev_response(
            '```json\n{"react": true, "message_id": "1002", "hint": "clock", "reason": "got clocked hard", "confidence": 0.92}\n```',
            valid_ids,
            min_confidence=0.8,
        )
        self.assertIsNotNone(cand)
        self.assertEqual(cand.message_id, 1002)
        self.assertEqual(cand.hint, "clock")
        self.assertAlmostEqual(cand.confidence, 0.92)

        # Hallucinated message ID not in batch is rejected.
        self.assertIsNone(
            jev.parse_jev_response(
                '{"react": true, "message_id": 9999, "hint": "sob", "reason": "funny", "confidence": 0.95}',
                valid_ids,
            )
        )
        # Confidence below threshold is rejected.
        self.assertIsNone(
            jev.parse_jev_response(
                '{"react": true, "message_id": 1001, "hint": "sob", "reason": "maybe", "confidence": 0.5}',
                valid_ids,
                min_confidence=0.8,
            )
        )
        # Invalid JSON is rejected.
        self.assertIsNone(jev.parse_jev_response("not json at all", valid_ids))


class JevHttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_evaluate_batch_with_400_response_format_fallback(self):
        cfg = jev.JevConfig(
            enabled=True,
            base_url="https://api.typesafe.example/v1",
            api_key="sk-test",
            model="fast-mini",
        )
        msgs = [_msg(42, "just shipped the whole rewrite in one night")]

        class FakeResp:
            def __init__(self, status: int, body: dict | str):
                self.status = status
                self._body = body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, content_type=None):
                return self._body

            async def text(self):
                return self._body if isinstance(self._body, str) else json.dumps(self._body)

        calls = []

        class FakeSession:
            def post(self, url, headers=None, json=None, timeout=None):
                calls.append((url, json))
                if len(calls) == 1:
                    return FakeResp(400, "response_format unsupported")
                return FakeResp(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": '{"react": true, "message_id": "42", "hint": "checkmark", "reason": "big ship", "confidence": 0.91}'
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 24},
                    },
                )

        res = await jev.evaluate_batch(cfg, msgs, session=FakeSession())
        self.assertIsNone(res.error)
        self.assertEqual(len(calls), 2)
        self.assertIn("response_format", calls[0][1])
        self.assertNotIn("response_format", calls[1][1])
        self.assertEqual(res.prompt_tokens, 120)
        self.assertEqual(res.completion_tokens, 24)
        self.assertIsNotNone(res.candidate)
        self.assertEqual(res.candidate.message_id, 42)
        self.assertEqual(res.candidate.hint, "checkmark")


class JevCogIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "atelier.sqlite")
        self.store.set_opt(101, "in")
        self.store.upsert_profile(101, "Juni", "juniper")
        self.store.set_setting("provider", "opencode-go")
        self.store.set_setting("model", "deepseek-v4.1-flash")
        self.store.set_setting("api_key", "sk-nib")
        self.store.set_setting("jev_base_url", "https://api.typesafe.example/v1")
        self.store.set_setting("jev_model", "jev-mini")
        self.store.set_setting("jev_api_key", "sk-jev")
        self.store.set_setting("jev_enabled", "true")
        self.store.set_setting("jev_shadow_mode", "false")

        self._orig_store = cog.store
        self._orig_runtime = cog.runtime
        self._orig_bot = cog._bot
        self._orig_guild = cog._guild_id

        cog.store = self.store
        cog._guild_id = 1
        cog._bot = SimpleNamespace(user=SimpleNamespace(id=999))
        cog.runtime = MagicMock()
        cog.runtime.is_primary_busy = MagicMock(return_value=False)

        cog._jev_buffers.clear()
        cog._jev_tasks.clear()
        cog._reaction_cooldowns.clear()
        cog._reaction_engaged.clear()
        cog._channel_locks.clear()
        cog._channel_overflow_sems.clear()

    def tearDown(self):
        cog.store = self._orig_store
        cog.runtime = self._orig_runtime
        cog._bot = self._orig_bot
        cog._guild_id = self._orig_guild
        cog._jev_buffers.clear()
        cog._jev_tasks.clear()
        cog._reaction_cooldowns.clear()
        cog._reaction_engaged.clear()
        self._tmp.cleanup()

    def _make_channel(self, channel_id: int = 500, public: bool = True):
        role = SimpleNamespace(id=1)
        perms = SimpleNamespace(view_channel=public, read_message_history=public)
        guild = SimpleNamespace(id=1, default_role=role, emojis=[])
        return SimpleNamespace(
            id=channel_id,
            name="general",
            guild=guild,
            permissions_for=lambda _role: perms,
            fetch_message=AsyncMock(),
        )

    def _make_discord_msg(self, mid: int, channel, author_id: int = 101):
        msg = MagicMock()
        msg.id = mid
        msg.channel = channel
        msg.guild = channel.guild
        msg.author = SimpleNamespace(id=author_id, name="juniper", display_name="Juni", bot=False)
        msg.add_reaction = AsyncMock()
        return msg

    async def test_shadow_mode_logs_without_waking_nib(self):
        self.store.set_setting("jev_shadow_mode", "true")
        channel = self._make_channel()
        m = _msg(2001, "that was crazy")
        self.store.add_message(m)
        cog._jev_buffers[channel.id] = [m]

        fake_result = jev.JevResult(
            candidate=jev.JevCandidate(2001, "sob", "hilarious line", 0.9),
            prompt_tokens=80,
            completion_tokens=18,
        )
        with patch.object(cog, "jev_evaluate_batch", AsyncMock(return_value=fake_result)):
            await cog._flush_jev_channel(channel)

        cog.runtime.ask_overflow.assert_not_called()
        stats = self.store.jev_daily_stats()
        self.assertEqual(stats["calls"], 1)
        self.assertEqual(stats["candidates"], 1)
        self.assertEqual(stats["shadow"], 1)
        self.assertEqual(stats["reacted"], 0)
        self.assertEqual(stats["vetoed"], 0)

    async def test_live_mode_nib_reacts_and_records_outcome(self):
        channel = self._make_channel()
        m = _msg(2002, "wait you actually shipped it")
        self.store.add_message(m)
        discord_msg = self._make_discord_msg(2002, channel)
        channel.fetch_message = AsyncMock(return_value=discord_msg)
        cog._jev_buffers[channel.id] = [m]

        captured_turns: list[str] = []

        async def fake_overflow(cid, cfg, turn, images, *, turn_slot="", timeout=None, channel_public=True):
            captured_turns.append(turn)
            with self.store._lock, self.store._db:
                self.store._db.execute(
                    "INSERT INTO pending_reactions(guild_id, channel_id, target_message_id, emoji, created_at, turn_slot)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (1, cid, 2002, "✅", int(time.time()), turn_slot),
                )
            return prompt.NO_REPLY_TOKEN

        cog.runtime.ask_overflow = AsyncMock(side_effect=fake_overflow)
        fake_result = jev.JevResult(
            candidate=jev.JevCandidate(2002, "checkmark", "shipped milestone", 0.93),
            prompt_tokens=90,
            completion_tokens=20,
        )
        with patch.object(cog, "jev_evaluate_batch", AsyncMock(return_value=fake_result)):
            await cog._flush_jev_channel(channel)

        discord_msg.add_reaction.assert_awaited_once_with("✅")
        self.assertEqual(len(captured_turns), 1)
        self.assertIn(prompt.AUTONOMOUS_REACTION_REMINDER, captured_turns[0])
        self.assertIn("shipped milestone", captured_turns[0])
        stats = self.store.jev_daily_stats()
        self.assertEqual(stats["reacted"], 1)
        self.assertEqual(stats["vetoed"], 0)
        self.assertIn(2002, cog._reaction_engaged)

    async def test_live_mode_nib_vetoes_false_alarm(self):
        channel = self._make_channel()
        m = _msg(2003, "ok maybe")
        self.store.add_message(m)
        discord_msg = self._make_discord_msg(2003, channel)
        channel.fetch_message = AsyncMock(return_value=discord_msg)
        cog._jev_buffers[channel.id] = [m]

        cog.runtime.ask_overflow = AsyncMock(return_value=prompt.NO_REPLY_TOKEN)
        fake_result = jev.JevResult(
            candidate=jev.JevCandidate(2003, "sob", "false alarm", 0.85),
            prompt_tokens=70,
            completion_tokens=15,
        )
        with patch.object(cog, "jev_evaluate_batch", AsyncMock(return_value=fake_result)):
            await cog._flush_jev_channel(channel)

        discord_msg.add_reaction.assert_not_called()
        stats = self.store.jev_daily_stats()
        self.assertEqual(stats["reacted"], 0)
        self.assertEqual(stats["vetoed"], 1)

    async def test_private_channel_cooldown_and_daily_budget_guards(self):
        # Private channel is never evaluated.
        priv = self._make_channel(channel_id=501, public=False)
        cog._jev_buffers[priv.id] = [_msg(3001, "secret", channel_id=501)]
        eval_mock = AsyncMock()
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(priv)
        eval_mock.assert_not_called()

        # Cooldown blocks evaluation.
        pub = self._make_channel(channel_id=502, public=True)
        cog._reaction_cooldowns[pub.id] = time.time()
        cog._jev_buffers[pub.id] = [_msg(3002, "hello", channel_id=502)]
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(pub)
        eval_mock.assert_not_called()

        # Daily call limit blocks evaluation.
        cog._reaction_cooldowns.clear()
        self.store.set_setting("jev_daily_limit", "1")
        self.store.record_jev_check(1, pub.id, 3, outcome="skip")
        cog._jev_buffers[pub.id] = [_msg(3003, "over budget", channel_id=502)]
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(pub)
        eval_mock.assert_not_called()

        # Purging channel also removes jev_log rows for that channel.
        self.store.purge_channels([pub.id])
        self.assertEqual(self.store.jev_daily_stats()["calls"], 0)


if __name__ == "__main__":
    unittest.main()
