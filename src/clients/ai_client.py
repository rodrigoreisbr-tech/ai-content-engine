import json
import os
import re

from openai import OpenAI, RateLimitError, APIError, AuthenticationError

from src.utils.logger import get_logger

logger = get_logger(__name__)


class QuotaExceededError(Exception):
    """Raised when the OpenAI quota is exhausted (insufficient_quota)."""


class AIClient:
    """Wrapper around the OpenAI API."""

    def __init__(self, model: str | None = None, config: dict | None = None):
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise ValueError(
                "OPENAI_API_KEY environment variable is not set. "
                "Copy .env.example to .env and add your API key."
            )

        self.client = OpenAI(api_key=api_key)

        # Resolve model: explicit arg > env var > config > hardcoded default
        if model:
            self.model = model
        elif os.environ.get("AI_MODEL"):
            self.model = os.environ["AI_MODEL"]
        elif config and config.get("ai", {}).get("model"):
            self.model = config["ai"]["model"]
        else:
            self.model = "gpt-4o"

        logger.debug("AIClient initialized with model: %s", self.model)

    def call(
        self,
        prompt: str,
        temperature: float = 0.5,
        max_tokens: int = 4096,
    ) -> str:
        """Make a single-turn API call and return the text response."""
        try:
            request = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
            }
            if self.model.startswith("gpt-5"):
                request["max_completion_tokens"] = max_tokens
            else:
                request["max_tokens"] = max_tokens
                request["temperature"] = temperature

            response = self.client.chat.completions.create(**request)
            return response.choices[0].message.content
        except RateLimitError as exc:
            # Detect insufficient_quota (different from regular rate limit)
            err_body = getattr(exc, "body", {}) or {}
            err_code = (err_body.get("error", {}) or {}).get("code", "")
            if err_code == "insufficient_quota":
                raise QuotaExceededError(
                    "OpenAI quota exhausted. Add credits or check your billing at "
                    "https://platform.openai.com/account/billing"
                ) from exc
            raise
        except AuthenticationError as exc:
            raise QuotaExceededError(
                f"OpenAI authentication failed: {exc}. Check OPENAI_API_KEY in .env"
            ) from exc

    def call_json(
        self,
        prompt: str,
        temperature: float = 0.5,
        max_tokens: int = 4096,
    ) -> dict:
        """
        Make an API call and parse the response as JSON.

        Handles responses wrapped in markdown code fences.
        Falls back to regex extraction if direct parse fails.
        """
        raw = self.call(prompt, temperature=temperature, max_tokens=max_tokens)
        text = raw.strip()

        # Strip markdown code fences if present
        if text.startswith("```"):
            match = re.search(r"```(?:json)?\s*\n?([\s\S]*?)\n?```", text)
            if match:
                text = match.group(1).strip()
            else:
                lines = text.split("\n")
                text = "\n".join(lines[1:-1]).strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Try to extract a JSON object with regex
        obj_match = re.search(r"\{[\s\S]*\}", text)
        if obj_match:
            try:
                return json.loads(obj_match.group(0))
            except json.JSONDecodeError:
                pass

        raise ValueError(
            f"Could not parse JSON from API response. "
            f"First 200 chars: {raw[:200]!r}"
        )
