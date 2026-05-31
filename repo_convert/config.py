from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from repo_convert.ollama import DEFAULT_SYSTEM_PROMPT, OllamaSettings


@dataclass
class Author:
    name: str
    email: str


@dataclass
class Config:
    source_repo: Path
    target_repo: Path
    author: Author
    replacements: list[tuple[str, str]] = field(default_factory=list)
    exclude_globs: list[str] = field(default_factory=lambda: ["*.md"])
    preserve_commit_dates: bool = True
    skip_empty_commits: bool = True
    skip_merge_commits: bool = True
    remove_comments: bool = False
    ollama: OllamaSettings | None = None

    @classmethod
    def from_json(cls, path: Path) -> Config:
        data = json.loads(path.read_text(encoding="utf-8"))
        root = path.parent.resolve()

        source = Path(data["source_repo"])
        target = Path(data["target_repo"])
        if not source.is_absolute():
            source = (root / source).resolve()
        if not target.is_absolute():
            target = (root / target).resolve()

        author_data = data["author"]
        replacements = [
            (item["old"], item["new"])
            for item in data.get("replacements", [])
        ]
        replacements.sort(key=lambda pair: len(pair[0]), reverse=True)

        ollama_settings = None
        ollama_data = data.get("ollama")
        if ollama_data:
            cache_file = ollama_data.get("cache_file")
            cache_path = None
            if cache_file:
                cache_path = Path(cache_file)
                if not cache_path.is_absolute():
                    cache_path = (root / cache_path).resolve()

            ollama_settings = OllamaSettings(
                enabled=ollama_data.get("enabled", False),
                base_url=ollama_data.get("base_url", "http://localhost:11434"),
                model=ollama_data.get("model", "llama3.2"),
                timeout_seconds=ollama_data.get("timeout_seconds", 120),
                cache_file=cache_path,
                system_prompt=ollama_data.get("system_prompt", DEFAULT_SYSTEM_PROMPT),
                rewrite_in_dry_run=ollama_data.get("rewrite_in_dry_run", False),
                fallback_on_error=ollama_data.get("fallback_on_error", True),
            )

        return cls(
            source_repo=source,
            target_repo=target,
            author=Author(
                name=author_data["name"],
                email=author_data["email"],
            ),
            replacements=replacements,
            exclude_globs=data.get("exclude_globs", ["*.md"]),
            preserve_commit_dates=data.get("preserve_commit_dates", True),
            skip_empty_commits=data.get("skip_empty_commits", True),
            skip_merge_commits=data.get("skip_merge_commits", True),
            remove_comments=data.get("remove_comments", False),
            ollama=ollama_settings,
        )
