import dataclasses
import json
import re
from collections.abc import Sequence

import aiohttp

from .store import StoredMessage

DEFAULT_MAX_CHARS_PER_MESSAGE = 180
DEFAULT_MAX_BATCH_MESSAGES = 10
DEFAULT_BATCH_WAIT_SECONDS = 20.0
DEFAULT_MIN_CONFIDENCE = 0.8
DEFAULT_DAILY_CALL_LIMIT = 400
DEFAULT_TIMEOUT_SECONDS = 15.0

JEV_SYSTEM_PROMPT = """You are Jev, a strict, low-false-positive reaction spotter for Nib in the Atelier friend-group Discord server.
Your ONLY job is to scan a short batch of recent chat messages and decide if ONE message genuinely stands out enough that Nib might want to leave a Discord reaction on it.

Default to skipping. 90%+ of batches should return {"react": false}.
Do NOT trigger on routine chatter, greetings, normal questions, status updates, links without punchlines, or mid-thought fragments.

Only trigger when a message clearly fits one of these:
- sob (😭): genuinely hilarious, absurd, unhinged, or devastating punchline
- checkmark (✅): a real win, shipped work, confirmed milestone, or satisfying resolution
- clock (⏰): truly top-tier funny, cunty, or someone getting "clocked" (extra-high bar; Atelier's starboard)
- other: a standout moment where a single reaction clearly adds to the moment

Nib will review your pick with full context and can turn down false alarms, so only nominate the single strongest message if it truly clears the bar.

Reply with ONLY a single JSON object and no other text:
- If nothing clearly clears the bar: {"react": false}
- If one message clearly clears the bar: {"react": true, "message_id": "<exact id from batch>", "hint": "<sob|checkmark|clock|short emoji hint>", "reason": "<under 12 words>", "confidence": 0.0-1.0}
Never invent a message_id that is not in the batch."""


@dataclasses.dataclass(frozen=True)
class JevConfig:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    shadow_mode: bool = False
    max_chars_per_message: int = DEFAULT_MAX_CHARS_PER_MESSAGE
    max_batch_messages: int = DEFAULT_MAX_BATCH_MESSAGES
    batch_wait_seconds: float = DEFAULT_BATCH_WAIT_SECONDS
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    daily_call_limit: int = DEFAULT_DAILY_CALL_LIMIT
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.base_url and self.api_key and self.model)


@dataclasses.dataclass(frozen=True)
class JevCandidate:
    message_id: int
    hint: str
    reason: str
    confidence: float


@dataclasses.dataclass(frozen=True)
class JevResult:
    candidate: JevCandidate | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str | None = None


def truncate_message(content: str, max_chars: int = DEFAULT_MAX_CHARS_PER_MESSAGE) -> str:
    collapsed = " ".join((content or "").split())
    if max_chars <= 0:
        return ""
    if len(collapsed) <= max_chars:
        return collapsed
    if max_chars == 1:
        return "…"
    return collapsed[: max_chars - 1].rstrip() + "…"


def format_batch(
    messages: Sequence[StoredMessage],
    *,
    channel_name: str = "general",
    profiles: dict[int, tuple[str, str]] | None = None,
    max_chars: int = DEFAULT_MAX_CHARS_PER_MESSAGE,
    max_messages: int = DEFAULT_MAX_BATCH_MESSAGES,
) -> tuple[str, set[int]]:
    window = list(messages)[-max_messages:] if max_messages > 0 else []
    lines: list[str] = []
    valid_ids: set[int] = set()
    for msg in window:
        text = truncate_message(msg.content, max_chars)
        if not text:
            continue
        speaker = msg.author_name
        if profiles and msg.author_id in profiles:
            speaker = profiles[msg.author_id][0] or speaker
        lines.append(f"[msg:{msg.id}] {speaker}: {text}")
        valid_ids.add(msg.id)
    if not lines:
        return "", set()
    header = f"Channel: #{channel_name}\nRecent messages:"
    return header + "\n" + "\n".join(lines), valid_ids


def _extract_json_object(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def parse_jev_response(
    raw: str,
    valid_message_ids: set[int],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> JevCandidate | None:
    data = _extract_json_object(raw)
    if not data or not data.get("react"):
        return None
    raw_id = data.get("message_id")
    if isinstance(raw_id, bool) or raw_id is None:
        return None
    if isinstance(raw_id, str):
        cleaned_id = raw_id.strip().removeprefix("msg:").strip()
        if not cleaned_id.isdigit():
            return None
        message_id = int(cleaned_id)
    elif isinstance(raw_id, int):
        message_id = raw_id
    else:
        return None
    if message_id not in valid_message_ids:
        return None
    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        return None
    if confidence < min_confidence or confidence > 1.0:
        return None
    hint = " ".join(str(data.get("hint") or "").split())[:40]
    reason = " ".join(str(data.get("reason") or "").split())[:120]
    return JevCandidate(
        message_id=message_id,
        hint=hint,
        reason=reason,
        confidence=confidence,
    )


def _completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


async def evaluate_batch(
    config: JevConfig,
    messages: Sequence[StoredMessage],
    *,
    channel_name: str = "general",
    profiles: dict[int, tuple[str, str]] | None = None,
    session: aiohttp.ClientSession | None = None,
) -> JevResult:
    if not config.configured:
        return JevResult()
    user_prompt, valid_ids = format_batch(
        messages,
        channel_name=channel_name,
        profiles=profiles,
        max_chars=config.max_chars_per_message,
        max_messages=config.max_batch_messages,
    )
    if not user_prompt or not valid_ids:
        return JevResult()

    url = _completions_url(config.base_url)
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    base_payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": JEV_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 120,
        "temperature": 0.2,
    }

    timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
    owns_session = session is None
    client = session or aiohttp.ClientSession(timeout=timeout)
    try:
        payload = {**base_payload, "response_format": {"type": "json_object"}}
        async with client.post(url, headers=headers, json=payload, timeout=timeout) as resp:
            if resp.status == 400:
                async with client.post(
                    url, headers=headers, json=base_payload, timeout=timeout
                ) as retry_resp:
                    if retry_resp.status >= 400:
                        body = (await retry_resp.text())[:200]
                        return JevResult(error=f"http {retry_resp.status}: {body}")
                    body_json = await retry_resp.json(content_type=None)
            elif resp.status >= 400:
                body = (await resp.text())[:200]
                return JevResult(error=f"http {resp.status}: {body}")
            else:
                body_json = await resp.json(content_type=None)
    except Exception as exc:
        return JevResult(error=f"{type(exc).__name__}: {exc}"[:200])
    finally:
        if owns_session:
            await client.close()

    if not isinstance(body_json, dict):
        return JevResult(error="unexpected non-object response")

    usage = body_json.get("usage") if isinstance(body_json.get("usage"), dict) else {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)

    choices = body_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return JevResult(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            error="missing choices",
        )
    first = choices[0] if isinstance(choices[0], dict) else {}
    message_obj = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message_obj.get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str):
        return JevResult(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            error="missing message content",
        )

    candidate = parse_jev_response(
        content, valid_ids, min_confidence=config.min_confidence
    )
    return JevResult(
        candidate=candidate,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
