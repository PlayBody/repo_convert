from __future__ import annotations

import json
import re
import http.client
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


DEFAULT_SYSTEM_PROMPT = """You rewrite git commit messages for a converted open-source repository.

Rules:
- Output exactly one commit message line, nothing else.
- Keep conventional commit format when present (feat:, fix:, refactor:, etc.).
- Preserve the meaning and scope of the original message.
- Do not add explanations, quotes, markdown, or prefixes like "Rewritten:".
- Remove PR/issue numbers like (#1234) when they appear in the original.
- Use clear, professional English."""


class OllamaError(RuntimeError):
    pass


@dataclass
class OllamaSettings:
    enabled: bool = False
    base_url: str = "http://localhost:11434"
    model: str = "llama3.2"
    timeout_seconds: int = 120
    cache_file: Path | None = None
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    rewrite_in_dry_run: bool = False
    fallback_on_error: bool = True

    @property
    def generate_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/api/chat"


class MessageRewriter:
    def __init__(self, settings: OllamaSettings) -> None:
        self.settings = settings
        self._cache: dict[str, str] = {}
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
            self._cache = {str(key): str(value) for key, value in data.items()}

    def _save_cache(self) -> None:
        if not self.settings.cache_file:
            return
        path = self.settings.cache_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self._cache, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def verify_connection(self) -> None:
        url = f"{self.settings.base_url.rstrip('/')}/api/tags"
        request = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise OllamaError(
                "Cannot reach Ollama at "
                f"{self.settings.base_url}. Install from https://ollama.com, "
                f"start the app, then run: ollama pull {self.settings.model}"
            ) from exc

        models = body.get("models", [])
        names = {item.get("name", "") for item in models}
        model_prefix = self.settings.model.split(":")[0]
        if not any(name == self.settings.model or name.startswith(f"{model_prefix}:") for name in names):
            available = ", ".join(sorted(name for name in names if name)) or "(none)"
            raise OllamaError(
                f"Model '{self.settings.model}' is not available in Ollama. "
                f"Run: ollama pull {self.settings.model}. Available: {available}"
            )

    def rewrite(self, message: str) -> str:
        if message in self._cache:
            self.stats["cached"] += 1
            return self._cache[message]

        try:
            rewritten = self._call_ollama(message)
        except Exception:
            if not self.settings.fallback_on_error:
                raise
            self.stats["fallback"] += 1
            return message

        self._cache[message] = rewritten
        self.stats["rewritten"] += 1
        self._save_cache()
        return rewritten

    def _call_ollama(self, message: str) -> str:
        payload = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": self.settings.system_prompt},
                {
                    "role": "user",
                    "content": (
                        "Rewrite this git commit message:\n\n"
                        f"{message}"
                    ),
                },
            ],
            "stream": False,
            "options": {"temperature": 0.2},
        }
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.settings.generate_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.settings.timeout_seconds,
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            json.JSONDecodeError,
        ) as exc:
            raise OllamaError(
                f"Ollama request failed for model '{self.settings.model}': {exc}"
            ) from exc

        content = body.get("message", {}).get("content", "")
        cleaned = _clean_response(content)
        if not cleaned:
            raise OllamaError(f"Ollama returned an empty commit message for input: {message!r}")
        return cleaned


def _clean_response(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:\w+)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    line = cleaned.splitlines()[0].strip()
    line = re.sub(r'^[\'"]|[\'"]$', "", line)
    line = re.sub(
        r"^(?:rewritten(?: commit)? message|commit message|output)\s*:\s*",
        "",
        line,
        flags=re.IGNORECASE,
    )
    return line.strip()
