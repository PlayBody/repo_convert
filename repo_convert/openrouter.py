from __future__ import annotations

import json
import os
import http.client
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from repo_convert.ollama import (
    DEFAULT_SYSTEM_PROMPT,
    RewriteError,
    _clean_response,
    _is_acceptable_commit_message,
)


DEFAULT_OPENROUTER_MODEL = "google/gemini-2.5-flash-lite"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


@dataclass
class OpenRouterSettings:
    enabled: bool = False
    model: str = DEFAULT_OPENROUTER_MODEL
    base_url: str = DEFAULT_OPENROUTER_BASE_URL
    api_key: str = ""
    api_key_env: str = "OPENROUTER_API_KEY"
    timeout_seconds: int = 120
    cache_file: Path | None = None
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    rewrite_in_dry_run: bool = False
    fallback_on_error: bool = True
    site_url: str = ""
    site_name: str = "repo-convert"

    @property
    def chat_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"

    def resolve_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        return os.environ.get(self.api_key_env, "")


class OpenRouterMessageRewriter:
    def __init__(self, settings: OpenRouterSettings) -> None:
        self.settings = settings
        self._cache: dict[str, str] = {}
        self._cache_dirty = False
        self.stats = {"rewritten": 0, "cached": 0, "fallback": 0}
        if settings.cache_file:
            self._load_cache(settings.cache_file)

    def _load_cache(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            self._cache = {
                str(key): str(value)
                for key, value in data.items()
                if _is_acceptable_commit_message(str(value))
            }

    def _save_cache(self) -> None:
        if not self.settings.cache_file:
            return
        path = self.settings.cache_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self._cache, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self._cache_dirty = False

    def flush_cache(self) -> None:
        if self._cache_dirty:
            self._save_cache()

    def verify_connection(self) -> None:
        api_key = self.settings.resolve_api_key()
        if not api_key:
            raise RewriteError(
                "OpenRouter API key not configured. Set openrouter.api_key in config "
                f"or export {self.settings.api_key_env}."
            )

        request = urllib.request.Request(
            f"{self.settings.base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise RewriteError(
                    "OpenRouter authentication failed. Check your API key."
                ) from exc
            raise RewriteError(
                f"OpenRouter request failed with HTTP {exc.code}: {exc.reason}"
            ) from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            json.JSONDecodeError,
        ) as exc:
            raise RewriteError(
                "Cannot reach OpenRouter at "
                f"{self.settings.base_url}. Check network access and API key."
            ) from exc

    def rewrite(self, message: str) -> str:
        if message in self._cache:
            cached = self._cache[message]
            if _is_acceptable_commit_message(cached):
                self.stats["cached"] += 1
                return cached
            del self._cache[message]

        try:
            rewritten = self._call_openrouter(message)
        except Exception:
            if not self.settings.fallback_on_error:
                raise
            self.stats["fallback"] += 1
            return message

        if not _is_acceptable_commit_message(rewritten):
            if not self.settings.fallback_on_error:
                raise RewriteError(
                    "OpenRouter returned an unusable commit message for input: "
                    f"{message!r}"
                )
            self.stats["fallback"] += 1
            return message

        self._cache[message] = rewritten
        self.stats["rewritten"] += 1
        self._cache_dirty = True
        return rewritten

    def _call_openrouter(self, message: str) -> str:
        api_key = self.settings.resolve_api_key()
        if not api_key:
            raise RewriteError(
                f"OpenRouter API key not configured ({self.settings.api_key_env})."
            )

        payload = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": self.settings.system_prompt},
                {
                    "role": "user",
                    "content": (
                        "Write the git commit subject line for this change. "
                        "Reply with only the subject line:\n\n"
                        f"{message}"
                    ),
                },
            ],
            "temperature": 0.2,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if self.settings.site_url:
            headers["HTTP-Referer"] = self.settings.site_url
        if self.settings.site_name:
            headers["X-Title"] = self.settings.site_name

        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.settings.chat_url,
            data=data,
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.settings.timeout_seconds,
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RewriteError(
                f"OpenRouter request failed for model '{self.settings.model}' "
                f"(HTTP {exc.code}): {detail}"
            ) from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            json.JSONDecodeError,
        ) as exc:
            raise RewriteError(
                f"OpenRouter request failed for model '{self.settings.model}': {exc}"
            ) from exc

        choices = body.get("choices", [])
        if not choices:
            raise RewriteError(
                f"OpenRouter returned no choices for input: {message!r}"
            )

        content = choices[0].get("message", {}).get("content", "")
        cleaned = _clean_response(content)
        if not cleaned:
            raise RewriteError(
                f"OpenRouter returned an empty commit message for input: {message!r}"
            )
        return cleaned
