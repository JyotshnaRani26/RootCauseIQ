"""Gemini SDK wrapper, rate limiter, daily quota tracker, and fake LLM for tests."""

from collections import deque
from dataclasses import dataclass, field
from datetime import date
import json
from pathlib import Path
import time
from typing import Any, Callable


class RateLimitError(RuntimeError):
    """Raised when API rate limits cannot be satisfied after retries."""


class DailyQuotaExceededError(RuntimeError):
    """Raised when the daily API call budget (default 500/day) is reached."""


@dataclass
class FunctionCallRecord:
    """Normalized function call returned by an LLM."""

    name: str
    args: dict[str, Any]
    thought_signature: bytes | str | None = None


@dataclass
class LLMResponse:
    """Normalized response from either GeminiClient or FakeLLMClient."""

    text: str = ""
    function_calls: list[FunctionCallRecord] = field(default_factory=list)
    raw_content: Any = None


class QuotaTracker:
    """Persist daily API call counts so runs stop cleanly at the daily limit."""

    def __init__(
        self,
        daily_limit: int = 500,
        state_path: Path | str | None = None,
    ) -> None:
        self.daily_limit = daily_limit
        self.state_path = Path(state_path) if state_path else None
        self._today = date.today().isoformat()
        self._count = self._load_count()

    def _load_count(self) -> int:
        if self.state_path is None or not self.state_path.exists():
            return 0
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if data.get("date") != self._today:
            return 0
        return int(data.get("count", 0))

    def _save_count(self) -> None:
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"date": self._today, "count": self._count}
        self.state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @property
    def count(self) -> int:
        current_day = date.today().isoformat()
        if current_day != self._today:
            self._today = current_day
            self._count = 0
        return self._count

    def check_and_increment(self) -> int:
        if self.count >= self.daily_limit:
            raise DailyQuotaExceededError(
                f"Daily API limit of {self.daily_limit} requests reached for {self._today}."
            )
        self._count += 1
        self._save_count()
        return self._count


class SlidingWindowRateLimiter:
    """Keep requests strictly under max_per_minute (default 14 to stay under 15 RPM)."""

    def __init__(
        self,
        max_per_minute: int = 14,
        window_seconds: float = 60.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_per_minute = max_per_minute
        self.window_seconds = window_seconds
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._timestamps: deque[float] = deque()

    def wait_if_needed(self) -> None:
        now = self._clock()
        while self._timestamps and (now - self._timestamps[0]) >= self.window_seconds:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_per_minute:
            wait_for = self.window_seconds - (now - self._timestamps[0])
            if wait_for > 0:
                self._sleep(wait_for)
            now = self._clock()
            while self._timestamps and (now - self._timestamps[0]) >= self.window_seconds:
                self._timestamps.popleft()
        self._timestamps.append(self._clock())


class GeminiClient:
    """Thin wrapper around the official google-genai SDK."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        thinking_level: str = "MEDIUM",
        max_rpm: int = 14,
        daily_limit: int = 500,
        quota_state_path: Path | str | None = None,
        max_retries: int = 4,
    ) -> None:
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.thinking_level = thinking_level
        self.rate_limiter = SlidingWindowRateLimiter(max_per_minute=max_rpm)
        self.quota_tracker = QuotaTracker(
            daily_limit=daily_limit,
            state_path=quota_state_path,
        )
        self.max_retries = max_retries
        self.api_calls = 0

    def generate(
        self,
        contents: list[Any],
        *,
        system_instruction: str | None = None,
        tool_declarations: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> LLMResponse:
        from google.genai import types

        tools = None
        if tool_declarations:
            decls = [
                types.FunctionDeclaration(
                    name=d["name"],
                    description=d["description"],
                    parameters=d["parameters"],
                )
                for d in tool_declarations
            ]
            tools = [types.Tool(function_declarations=decls)]

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            response_mime_type=response_mime_type,
            thinking_config=types.ThinkingConfig(
                thinking_level=self.thinking_level,
            ),
        )

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            self.rate_limiter.wait_if_needed()
            self.quota_tracker.check_and_increment()
            self.api_calls += 1
            try:
                resp = self.client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
                return self._parse_response(resp)
            except DailyQuotaExceededError:
                raise
            except Exception as exc:
                last_err = exc
                msg = str(exc).lower()
                if "daily" in msg or "per day" in msg or "quota" in msg and "minute" not in msg:
                    raise DailyQuotaExceededError(str(exc)) from exc
                is_rate_limit = "429" in msg or "resource_exhausted" in msg or "rate" in msg
                if is_rate_limit and attempt + 1 < self.max_retries:
                    time.sleep(min(60.0, 2.0 ** (attempt + 2)))
                    continue
                if attempt + 1 < self.max_retries and ("503" in msg or "500" in msg or "timeout" in msg):
                    time.sleep(2.0 ** (attempt + 1))
                    continue
                raise RateLimitError(str(exc)) from exc

        raise RateLimitError(f"Gemini API call failed after retries: {last_err}")

    @staticmethod
    def _parse_response(resp: Any) -> LLMResponse:
        candidates = getattr(resp, "candidates", None) or []
        content = candidates[0].content if candidates else None
        parts = getattr(content, "parts", None) or []

        fn_calls: list[FunctionCallRecord] = []
        text_chunks: list[str] = []
        for part in parts:
            fc = getattr(part, "function_call", None)
            if fc is not None:
                args = dict(fc.args) if getattr(fc, "args", None) else {}
                fn_calls.append(
                    FunctionCallRecord(
                        name=fc.name,
                        args=args,
                        thought_signature=getattr(part, "thought_signature", None),
                    )
                )
            part_text = getattr(part, "text", None)
            if part_text and not getattr(part, "thought", False):
                text_chunks.append(part_text)

        text = "".join(text_chunks).strip()
        if not text and getattr(resp, "text", None):
            text = str(resp.text).strip()

        return LLMResponse(
            text=text,
            function_calls=fn_calls,
            raw_content=content,
        )

    @staticmethod
    def build_user_text_content(text: str) -> Any:
        from google.genai import types

        return types.Content(
            role="user",
            parts=[types.Part.from_text(text=text)],
        )

    @staticmethod
    def build_tool_response_content(
        tool_responses: list[tuple[str, dict[str, Any]]],
    ) -> Any:
        from google.genai import types

        parts = [
            types.Part.from_function_response(name=name, response=payload)
            for name, payload in tool_responses
        ]
        return types.Content(role="user", parts=parts)


class FakeLLMClient:
    """Deterministic fake LLM for offline tests (no API key required)."""

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.api_calls = 0

    def generate(
        self,
        contents: list[Any],
        *,
        system_instruction: str | None = None,
        tool_declarations: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> LLMResponse:
        self.api_calls += 1
        self.calls.append(
            {
                "contents": list(contents),
                "system_instruction": system_instruction,
                "tool_declarations": tool_declarations,
                "response_mime_type": response_mime_type,
            }
        )
        if not self._responses:
            raise RuntimeError("FakeLLMClient ran out of scripted responses")
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    @staticmethod
    def build_user_text_content(text: str) -> dict[str, Any]:
        return {"role": "user", "parts": [{"text": text}]}

    @staticmethod
    def build_tool_response_content(
        tool_responses: list[tuple[str, dict[str, Any]]],
    ) -> dict[str, Any]:
        return {
            "role": "user",
            "parts": [
                {"function_response": {"name": name, "response": payload}}
                for name, payload in tool_responses
            ],
        }
