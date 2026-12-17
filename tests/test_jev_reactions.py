import json
import os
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


class JevSystemOnePayloadAndDecisionTests(unittest.TestCase):
    def test_truncate_and_build_systemone_request(self):
        long_text = "hello   world\n\n" + ("a" * 300)
        truncated = jev.truncate_message(long_text, max_chars=40)
        self.assertLessEqual(len(truncated), 40)
        self.assertTrue(truncated.endswith("…"))
        self.assertNotIn("\n", truncated)

        msgs = [_msg(i, f"message {i} " + ("x" * 100), author_id=101) for i in range(1, 15)]
        payload, key_to_id = jev.build_systemone_request(
            msgs,
            model="jev-latest",
            channel_name="general",
            profiles={101: ("Juni", "juniper")},
            max_chars=50,
            max_messages=5,
        )
        self.assertIsNotNone(payload)
        self.assertEqual(payload["model"], "jev-latest")
        self.assertEqual(payload["state"]["channel"], "#general")
        self.assertEqual(list(key_to_id.values()), [10, 11, 12, 13, 14])
        self.assertEqual(payload["state"]["messages"]["m5"]["author"], "Juni")
        self.assertLessEqual(len(payload["state"]["messages"]["m5"]["text"]), 50)
        self.assertIn("has_standout", payload["questions"])
        self.assertIn("sob", payload["questions"])
        self.assertIn("checkmark", payload["questions"])
        self.assertIn("clock", payload["questions"])
        self.assertIn("pick", payload["questions"])
        self.assertEqual(payload["questions"]["pick"]["type"], "choice")

        # Single-message batch omits the choice question.
        single_payload, single_map = jev.build_systemone_request([_msg(77, "shipped it")])
        self.assertEqual(single_map, {"m1": 77})
        self.assertNotIn("pick", single_payload["questions"])

    def test_decide_from_answers_truth_table(self):
        key_to_id = {"m1": 1001, "m2": 1002}

        # Null-case guard: low has_standout rejects even if a category is high.
        self.assertIsNone(
            jev.decide_from_answers(
                {
                    "has_standout": {"type": "noul", "noul": 0.4},
                    "sob": {"type": "noul", "noul": 0.95},
                    "checkmark": {"type": "noul", "noul": 0.1},
                    "clock": {"type": "noul", "noul": 0.1},
                    "pick": {"type": "choice", "choice": "m2", "confidence": 0.9},
                },
                key_to_id,
            )
        )

        # Standout alone (>= 0.70) passes to Nib with generic "react" hint even if sob/checkmark/clock are low.
        generic_cand = jev.decide_from_answers(
            {
                "has_standout": {"type": "noul", "noul": 0.78},
                "sob": {"type": "noul", "noul": 0.2},
                "checkmark": {"type": "noul", "noul": 0.1},
                "clock": {"type": "noul", "noul": 0.1},
                "pick": {"type": "choice", "choice": "m2", "confidence": 0.9},
            },
            key_to_id,
        )
        self.assertIsNotNone(generic_cand)
        self.assertEqual(generic_cand.message_id, 1002)
        self.assertEqual(generic_cand.hint, "react")
        self.assertAlmostEqual(generic_cand.confidence, 0.78)

        # Clock hint requires the extra-high clock_threshold (0.80); below that it falls back to generic react.
        sub_clock = jev.decide_from_answers(
            {
                "has_standout": {"type": "noul", "noul": 0.9},
                "sob": {"type": "noul", "noul": 0.5},
                "checkmark": {"type": "noul", "noul": 0.1},
                "clock": {"type": "noul", "noul": 0.75},
                "pick": {"type": "choice", "choice": "m2", "confidence": 0.9},
            },
            key_to_id,
        )
        self.assertIsNotNone(sub_clock)
        self.assertEqual(sub_clock.hint, "react")

        # Clear clock hit picks m2.
        cand = jev.decide_from_answers(
            {
                "has_standout": {"type": "noul", "noul": 0.94},
                "sob": {"type": "noul", "noul": 0.82},
                "checkmark": {"type": "noul", "noul": 0.05},
                "clock": {"type": "noul", "noul": 0.93},
                "pick": {"type": "choice", "choice": "m2", "confidence": 0.91},
            },
            key_to_id,
        )
        self.assertIsNotNone(cand)
        self.assertEqual(cand.message_id, 1002)
        self.assertEqual(cand.hint, "clock")
        self.assertAlmostEqual(cand.confidence, 0.93)

        # Low pick confidence rejects multi-message batch.
        self.assertIsNone(
            jev.decide_from_answers(
                {
                    "has_standout": {"type": "noul", "noul": 0.92},
                    "sob": {"type": "noul", "noul": 0.91},
                    "checkmark": {"type": "noul", "noul": 0.1},
                    "clock": {"type": "noul", "noul": 0.1},
                    "pick": {"type": "choice", "choice": "m1", "confidence": 0.45},
                },
                key_to_id,
            )
        )


class JevHttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_evaluate_batch_calls_typesafe_systemone(self):
        cfg = jev.JevConfig(
            enabled=True,
            base_url="https://api.typesafe.ai",
            api_key="ts-test-key",
            model="jev-latest",
        )
        msgs = [
            _msg(41, "working on the rewrite"),
            _msg(42, "just shipped the whole rewrite in one night"),
        ]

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
                calls.append((url, headers, json))
                return FakeResp(
                    200,
                    {
                        "model": "jev-1.16.0",
                        "answers": {
                            "has_standout": {"type": "noul", "noul": 0.92},
                            "sob": {"type": "noul", "noul": 0.15},
                            "checkmark": {"type": "noul", "noul": 0.94},
                            "clock": {"type": "noul", "noul": 0.12},
                            "pick": {
                                "type": "choice",
                                "choice": "m2",
                                "confidence": 0.96,
                                "probabilities": {"m1": 0.04, "m2": 0.96},
                            },
                        },
                        "usage": {"input_tokens": 240, "output_tokens": 38},
                    },
                )

        res = await jev.evaluate_batch(cfg, msgs, session=FakeSession())
        self.assertIsNone(res.error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "https://api.typesafe.ai/v1/systemone")
        self.assertEqual(calls[0][1]["Authorization"], "Bearer ts-test-key")
        self.assertEqual(calls[0][2]["model"], "jev-latest")
        self.assertEqual(res.prompt_tokens, 240)
        self.assertEqual(res.completion_tokens, 38)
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
        self.store.set_setting("jev_api_key", "ts-jev")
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

    def test_typesafe_api_key_env_defaults_work_out_of_the_box(self):
        self.store.set_setting("jev_api_key", None)
        self.store.set_setting("jev_enabled", None)
        with patch.dict(os.environ, {"TYPESAFE_API_KEY": "ts-env-key"}, clear=False):
            cfg = cog._jev_config()
        self.assertTrue(cfg.configured)
        self.assertEqual(cfg.base_url, "https://api.typesafe.ai")
        self.assertEqual(cfg.model, "jev-latest")
        self.assertEqual(cfg.api_key, "ts-env-key")

    async def test_shadow_mode_logs_without_waking_nib(self):
        self.store.set_setting("jev_shadow_mode", "true")
        channel = self._make_channel()
        m = _msg(2001, "that was crazy")
        self.store.add_message(m)
        cog._jev_buffers[channel.id] = [m]

        fake_result = jev.JevResult(
            candidate=jev.JevCandidate(2001, "sob", "sob=0.90, standout=0.91", 0.9),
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
            candidate=jev.JevCandidate(2002, "checkmark", "checkmark=0.93, standout=0.94", 0.93),
            prompt_tokens=90,
            completion_tokens=20,
        )
        with patch.object(cog, "jev_evaluate_batch", AsyncMock(return_value=fake_result)):
            await cog._flush_jev_channel(channel)

        discord_msg.add_reaction.assert_awaited_once_with("✅")
        self.assertEqual(len(captured_turns), 1)
        self.assertIn(prompt.AUTONOMOUS_REACTION_REMINDER, captured_turns[0])
        self.assertIn("checkmark=0.93", captured_turns[0])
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
            candidate=jev.JevCandidate(2003, "sob", "sob=0.85, standout=0.86", 0.85),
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
        priv = self._make_channel(channel_id=501, public=False)
        cog._jev_buffers[priv.id] = [_msg(3001, "secret", channel_id=501)]
        eval_mock = AsyncMock()
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(priv)
        eval_mock.assert_not_called()

        pub = self._make_channel(channel_id=502, public=True)
        cog._reaction_cooldowns[pub.id] = time.time()
        cog._jev_buffers[pub.id] = [_msg(3002, "hello", channel_id=502)]
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(pub)
        eval_mock.assert_not_called()

        cog._reaction_cooldowns.clear()
        self.store.set_setting("jev_daily_limit", "1")
        self.store.record_jev_check(1, pub.id, 3, outcome="skip")
        cog._jev_buffers[pub.id] = [_msg(3003, "over budget", channel_id=502)]
        with patch.object(cog, "jev_evaluate_batch", eval_mock):
            await cog._flush_jev_channel(pub)
        eval_mock.assert_not_called()

        self.store.purge_channels([pub.id])
        self.assertEqual(self.store.jev_daily_stats()["calls"], 0)


if __name__ == "__main__":
    unittest.main()
