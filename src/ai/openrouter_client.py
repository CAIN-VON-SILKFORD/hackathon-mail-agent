"""OpenRouter client using the official OpenAI SDK pointed at https://openrouter.ai/api/v1."""

from __future__ import annotations

import json
import os
from typing import Any

from openai import APIConnectionError, APIStatusError, AuthenticationError, OpenAI, RateLimitError

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterConfigError(RuntimeError):
    """Raised when OPENROUTER_API_KEY is missing."""


class OpenRouterClient:
    """Thin wrapper over OpenAI SDK configured for OpenRouter."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        site_url: str = "https://github.com/hackathon-mail-agent",
        app_name: str = "Hackathon Mail Agent",
    ) -> None:
        self.api_key = (api_key or os.getenv("OPENROUTER_API_KEY", "")).strip()
        if not self.api_key:
            raise OpenRouterConfigError(
                "OPENROUTER_API_KEY is not set. Create a key at https://openrouter.ai/keys and add it to your environment."
            )
        self.model = (model or os.getenv("OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free")).strip()
        self.extra_headers = {
            "HTTP-Referer": site_url,
            "X-Title": app_name,
        }
        self._client = OpenAI(base_url=OPENROUTER_BASE_URL, api_key=self.api_key)

    def chat(self, system_prompt: str, user_prompt: str, temperature: float = 0.2) -> str:
        """Send a chat completion request to OpenRouter with explicit error handling."""
        try:
            return self._send_messages(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temperature,
            )
        except APIStatusError as exc:
            # Some Gemma providers reject the system role; fold instructions into user message and retry.
            if exc.status_code == 400 and ("system" in str(exc.message).lower() or "developer" in str(exc.message).lower()):
                return self._send_messages(
                    [{"role": "user", "content": f"Instructions:\n{system_prompt}\n\nTask:\n{user_prompt}"}],
                    temperature=temperature,
                )
            raise RuntimeError(f"OpenRouter API error ({exc.status_code}): {exc.message}") from exc
        except AuthenticationError as exc:
            raise RuntimeError(
                "OpenRouter authentication failed. Verify OPENROUTER_API_KEY at https://openrouter.ai/keys."
            ) from exc
        except RateLimitError as exc:
            raise RuntimeError(
                f"OpenRouter rate limit reached for model '{self.model}'. Try again shortly or pick another slug from https://openrouter.ai/models."
            ) from exc
        except APIConnectionError as exc:
            raise RuntimeError(f"Could not connect to OpenRouter at {OPENROUTER_BASE_URL}: {exc}") from exc

    def _send_messages(self, messages: list[dict[str, str]], temperature: float) -> str:
        response = self._client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature,
            extra_headers=self.extra_headers,
        )
        content = response.choices[0].message.content
        if not content:
            raise RuntimeError("OpenRouter returned an empty response.")
        return content.strip()

    def chat_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        """Request JSON output and strip markdown code fences if present."""
        raw = self.chat(system_prompt, user_prompt, temperature=0.1)
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if len(lines) >= 3:
                cleaned = "\n".join(lines[1:-1]).strip()
        return json.loads(cleaned)


def run_smoke_test() -> None:
    """End-to-end smoke test verifying OPENROUTER_API_KEY works against OpenRouter."""
    from dotenv import load_dotenv

    load_dotenv()
    client = OpenRouterClient()
    reply = client.chat(
        system_prompt="You are a concise assistant.",
        user_prompt="Reply with exactly: OPENROUTER_OK",
    )
    print(f"Model: {client.model}")
    print(f"Response: {reply}")


if __name__ == "__main__":
    try:
        run_smoke_test()
    except Exception as err:
        print(f"OpenRouter test failed: {err}")
        raise SystemExit(1)
