import dataclasses
from collections.abc import Sequence

import aiohttp

from .store import StoredMessage

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-latest"
DEFAULT_MAX_CHARS_PER_MESSAGE = 180
DEFAULT_MAX_BATCH_MESSAGES = 10
DEFAULT_BATCH_WAIT_SECONDS = 8.0
DEFAULT_MIN_CONFIDENCE = 0.7
DEFAULT_CLOCK_THRESHOLD = 0.8
DEFAULT_PICK_CONFIDENCE = 0.5
DEFAULT_DAILY_CALL_LIMIT = 400
DEFAULT_TIMEOUT_SECONDS = 15.0

# Keep all TypeSafe System One question wording in one place so thresholds and criteria are easy to tune.
STANDOUT_QUESTION = {
    "type": "noul",
    "instructions": (
        "Does at least one message in `messages` clearly stand out enough to deserve an emoji reaction "
        "in a friend-group Discord chat?"
    ),
    "criteria": {
        "true": (
            "A message that is funny, a self-own, absurd, a sharp roast or comeback, a real win or shipped milestone, "
            "or a playful prompt directly inviting people to react."
        ),
        "false": (
            "Routine chatter, greetings, normal questions, status updates, plain links, "
            "mild banter, or short acknowledgements like 'ok' or 'brb'."
        ),
    },
}

CATEGORY_QUESTIONS = {
    "sob": {
        "type": "noul",
        "instructions": "Is a message in `messages` funny, absurd, a relatable self-own, or a good punchline (😭 reaction)?",
        "criteria": {
            "true": "Genuinely funny joke, absurd story, relatable fail/self-own, or sharp punchline.",
            "false": "Normal conversation, dry updates, or mild banter.",
        },
    },
    "checkmark": {
        "type": "noul",
        "instructions": (
            "Does a message in `messages` announce or confirm a real win, shipped project, fix, or milestone?"
        ),
        "criteria": {
            "true": "Shipping work, finishing a tough task, landing a win, or confirming something worked.",
            "false": "Casual plans, work-in-progress chatter, or routine acknowledgements like 'ok' or 'thanks'.",
        },
    },
    "clock": {
        "type": "noul",
        "instructions": (
            "Is a message in `messages` a sharp roast, witty read, cunty delivery, or someone getting 'clocked' "
            "that stands out above regular jokes (⏰ reaction)?"
        ),
        "criteria": {
            "true": "Sharp roast, witty comeback, sassy/cunty read, or brutally accurate callout of someone.",
            "false": "Regular jokes, self-deprecating humor, mild teasing, or routine chat.",
        },
    },
}


@dataclasses.dataclass(frozen=True)
class JevConfig:
    enabled: bool = False
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_MODEL
    shadow_mode: bool = False
    max_chars_per_message: int = DEFAULT_MAX_CHARS_PER_MESSAGE
    max_batch_messages: int = DEFAULT_MAX_BATCH_MESSAGES
    batch_wait_seconds: float = DEFAULT_BATCH_WAIT_SECONDS
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    clock_threshold: float = DEFAULT_CLOCK_THRESHOLD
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


def build_systemone_request(
    messages: Sequence[StoredMessage],
    *,
    model: str = DEFAULT_MODEL,
    channel_name: str = "general",
    profiles: dict[int, tuple[str, str]] | None = None,
    max_chars: int = DEFAULT_MAX_CHARS_PER_MESSAGE,
    max_messages: int = DEFAULT_MAX_BATCH_MESSAGES,
) -> tuple[dict | None, dict[str, int]]:
    """Build a TypeSafe System One request payload and a map of stable message keys (m1..mK) to Discord IDs."""
    window = list(messages)[-max_messages:] if max_messages > 0 else []
    state_messages: dict[str, dict[str, str]] = {}
    key_to_id: dict[str, int] = {}
    pick_criteria: dict[str, str] = {}

    for msg in window:
        text = truncate_message(msg.content, max_chars)
        if not text:
            continue
        key = f"m{len(state_messages) + 1}"
        speaker = msg.author_name
        if profiles and msg.author_id in profiles:
            speaker = profiles[msg.author_id][0] or speaker
        state_messages[key] = {"author": speaker, "text": text}
        key_to_id[key] = msg.id
        pick_criteria[key] = f"{speaker}: {truncate_message(text, 80)}"

    if not state_messages:
        return None, {}

    questions: dict[str, dict] = {
        "has_standout": STANDOUT_QUESTION,
        **CATEGORY_QUESTIONS,
    }
    if len(state_messages) > 1:
        questions["pick"] = {
            "type": "choice",
            "instructions": "Which single message in `messages` stands out the most for a reaction?",
            "criteria": pick_criteria,
        }

    payload = {
        "model": model,
        "state": {
            "channel": f"#{channel_name}",
            "messages": state_messages,
        },
        "questions": questions,
    }
    return payload, key_to_id


def _noul_value(answers: dict, key: str) -> float:
    item = answers.get(key)
    if not isinstance(item, dict):
        return 0.0
    try:
        val = float(item.get("noul", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return val if 0.0 <= val <= 1.0 else 0.0


def decide_from_answers(
    answers: dict,
    key_to_id: dict[str, int],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    clock_threshold: float = DEFAULT_CLOCK_THRESHOLD,
    pick_confidence: float = DEFAULT_PICK_CONFIDENCE,
) -> JevCandidate | None:
    """Apply our decision truth table to Jev's typed System One answers."""
    if not isinstance(answers, dict) or not key_to_id:
        return None

    standout = _noul_value(answers, "has_standout")
    if standout < min_confidence:
        return None

    sob = _noul_value(answers, "sob")
    checkmark = _noul_value(answers, "checkmark")
    clock = _noul_value(answers, "clock")

    scored: list[tuple[float, str, str]] = []
    if clock >= clock_threshold:
        scored.append((clock, "clock", f"clock={clock:.2f}, standout={standout:.2f}"))
    if sob >= min_confidence:
        scored.append((sob, "sob", f"sob={sob:.2f}, standout={standout:.2f}"))
    if checkmark >= min_confidence:
        scored.append((checkmark, "checkmark", f"checkmark={checkmark:.2f}, standout={standout:.2f}"))

    if scored:
        scored.sort(key=lambda item: item[0], reverse=True)
        top_score, hint, reason = scored[0]
        confidence = round(min(standout, top_score), 4)
    else:
        hint = "react"
        reason = f"standout={standout:.2f}"
        confidence = round(standout, 4)

    if len(key_to_id) == 1:
        target_id = next(iter(key_to_id.values()))
    else:
        pick = answers.get("pick")
        if not isinstance(pick, dict):
            return None
        choice = pick.get("choice")
        if not isinstance(choice, str) or choice not in key_to_id:
            return None
        try:
            p_conf = float(pick.get("confidence", 0.0))
        except (TypeError, ValueError):
            return None
        if p_conf < pick_confidence:
            return None
        target_id = key_to_id[choice]

    return JevCandidate(
        message_id=target_id,
        hint=hint,
        reason=reason,
        confidence=confidence,
    )


def _systemone_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/v1/systemone"):
        return cleaned
    if cleaned.endswith("/v1"):
        return f"{cleaned}/systemone"
    return f"{cleaned}/v1/systemone"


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
    payload, key_to_id = build_systemone_request(
        messages,
        model=config.model,
        channel_name=channel_name,
        profiles=profiles,
        max_chars=config.max_chars_per_message,
        max_messages=config.max_batch_messages,
    )
    if payload is None or not key_to_id:
        return JevResult()

    url = _systemone_url(config.base_url)
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
    owns_session = session is None
    client = session or aiohttp.ClientSession(timeout=timeout)
    try:
        async with client.post(url, headers=headers, json=payload, timeout=timeout) as resp:
            if resp.status >= 400:
                body = (await resp.text())[:200]
                return JevResult(error=f"http {resp.status}: {body}")
            body_json = await resp.json(content_type=None)
    except Exception as exc:
        return JevResult(error=f"{type(exc).__name__}: {exc}"[:200])
    finally:
        if owns_session:
            await client.close()

    if not isinstance(body_json, dict):
        return JevResult(error="unexpected non-object response")

    usage = body_json.get("usage") if isinstance(body_json.get("usage"), dict) else {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)

    answers = body_json.get("answers")
    if not isinstance(answers, dict):
        return JevResult(
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            error="missing answers",
        )

    candidate = decide_from_answers(
        answers,
        key_to_id,
        min_confidence=config.min_confidence,
        clock_threshold=config.clock_threshold,
    )
    return JevResult(
        candidate=candidate,
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
    )
