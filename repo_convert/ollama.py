from __future__ import annotations

import json
import re
import http.client
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


DEFAULT_SYSTEM_PROMPT = """You write git commit subject lines for an open-source repository.

Rules:
- Output exactly one commit subject line. No other text.
- Write like a real developer commit: feat:, fix:, refactor:, chore:, etc. when appropriate.
- Preserve the meaning and scope of the original message when it describes code changes.
- Never explain your work. Never mention rewriting, rules, instructions, or the original message.
- Never start with phrases like "Here is", "Here are", "Sure", "Rewritten:", or "Commit message:".
- Do not use quotes, markdown, bullet lists, or multiple lines.
- Do not mention README, markdown files, documentation, changelog, LICENSE, examples/, or .github/ paths.
- Remove PR/issue numbers like (#1234) when they appear in the original.
- Use clear, professional English."""


class RewriteError(RuntimeError):
    pass


OllamaError = RewriteError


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
            cached = self._cache[message]
            if _is_acceptable_commit_message(cached):
                self.stats["cached"] += 1
                return cached
            del self._cache[message]

        try:
            rewritten = self._call_ollama(message)
        except Exception:
            if not self.settings.fallback_on_error:
                raise
            self.stats["fallback"] += 1
            return message

        if not _is_acceptable_commit_message(rewritten):
            if not self.settings.fallback_on_error:
                raise OllamaError(
                    f"Ollama returned an unusable commit message for input: {message!r}"
                )
            self.stats["fallback"] += 1
            return message

        self._cache[message] = rewritten
        self.stats["rewritten"] += 1
        self._cache_dirty = True
        return rewritten

    def _call_ollama(self, message: str) -> str:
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

    candidates: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        line = re.sub(r'^[\'"]|[\'"]$', "", line)
        line = re.sub(
            r"^(?:rewritten(?: commit)? message|commit message|output)\s*:\s*",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        line = _extract_message_after_meta_prefix(line)
        if not line:
            continue

        if _is_meta_only_line(line):
            continue

        candidates.append(line)

    if not candidates:
        return ""

    for line in candidates:
        if _looks_like_commit_message(line):
            return line

    return candidates[-1]


_META_LINE_RE = re.compile(
    r"^(?:"
    r"here (?:is|are)\b"
    r"|(?:sure|certainly|of course|okay|ok)[,!.]?\s*(?:here\b)?"
    r"|(?:the )?(?:rewritten|improved|updated|revised|polished|new|final) "
    r"(?:git )?commit (?:message|subject)s?"
    r"|(?:rewritten|improved|updated|revised|output|result|answer)\s*:"
    r"|commit (?:message|subject)\s*:"
    r")",
    re.IGNORECASE,
)

_META_WORDS_RE = re.compile(
    r"\b(?:rewritten|rewrite|re-write|following the (?:specified )?rules|"
    r"as requested|as an ai|language model)\b",
    re.IGNORECASE,
)


def _extract_message_after_meta_prefix(line: str) -> str:
    stripped = line.strip()
    if not stripped:
        return ""

    if _META_LINE_RE.match(stripped):
        after_colon = stripped.split(":", 1)
        if len(after_colon) == 2 and after_colon[1].strip():
            return after_colon[1].strip()
        return ""

    stripped = re.sub(
        r"^(?:rewritten|improved|updated|revised|output|result)\s*:\s*",
        "",
        stripped,
        flags=re.IGNORECASE,
    ).strip()
    return stripped


def _is_acceptable_commit_message(line: str) -> bool:
    cleaned = line.strip()
    if not cleaned:
        return False
    if _is_meta_only_line(cleaned):
        return False
    if _META_LINE_RE.match(cleaned):
        return False
    if _META_WORDS_RE.search(cleaned):
        return False
    if re.match(r"^here (?:is|are)\b", cleaned, flags=re.IGNORECASE):
        return False
    return True


def _is_meta_only_line(line: str) -> bool:
    normalized = line.strip().rstrip(":").lower()
    meta_patterns = (
        "here is a rewritten version of the git commit message",
        "here is a rewritten version of the commit message",
        "here is the rewritten git commit message",
        "here are the rewritten git commit messages",
        "here is the rewritten commit message",
        "here is a rewritten version of the git commit message following the specified rules",
        "here is a rewritten version of the commit message following the specified rules",
    )
    if normalized in meta_patterns:
        return True
    return bool(
        re.match(
            r"^here (?:is|are) (?:a |the )?(?:rewritten )?(?:git )?"
            r"commit (?:message|subject)s?(?: following the specified rules)?$",
            normalized,
            flags=re.IGNORECASE,
        )
    )


def _looks_like_commit_message(line: str) -> bool:
    if re.match(
        r"^(feat|fix|refactor|chore|docs|style|test|perf|build|ci|revert|bugfix|feature|tweak|major)(\([^)]+\))?\s*:",
        line,
        flags=re.IGNORECASE,
    ):
        return True
    if line.startswith(("v", "V")) and re.match(r"^v?\d+\.\d+", line):
        return True
    return len(line) >= 12 and not _is_meta_only_line(line)
