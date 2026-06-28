from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from repo_convert.ollama import DEFAULT_SYSTEM_PROMPT, OllamaSettings
from repo_convert.openrouter import OpenRouterSettings


@dataclass
class Author:
    name: str
    email: str
    weight: int = 1


class WeightedAuthorPicker:
    def __init__(self, authors: list[Author]) -> None:
        if not authors:
            raise ValueError("authors must not be empty")
        self.authors = authors
        self.total_weight = sum(author.weight for author in authors)
        if self.total_weight <= 0:
            raise ValueError("author weights must sum to a positive value")
        self._counts = [0] * len(authors)

    def pick(self) -> Author:
        total_commits = sum(self._counts) + 1
        best_index = 0
        best_deficit = float("-inf")
        for index, author in enumerate(self.authors):
            expected = author.weight * total_commits / self.total_weight
            deficit = expected - self._counts[index]
            if deficit > best_deficit:
                best_deficit = deficit
                best_index = index
        self._counts[best_index] += 1
        return self.authors[best_index]


@dataclass
class Config:
    source_repo: Path
    target_repo: Path
    authors: list[Author]
    replacements: list[tuple[str, str]] = field(default_factory=list)
    exclude_globs: list[str] = field(default_factory=lambda: ["*.md"])
    preserve_commit_dates: bool = True
    skip_empty_commits: bool = True
    skip_merge_commits: bool = True
    remove_comments: bool = False
    combine_commits_below_lines: int = 100
    rename_paths: bool = True
    placeholder_images: bool = False
    keep_only_files: dict[str, list[str]] = field(default_factory=dict)
    keep: list[str] = field(default_factory=list)
    tail_commits: int | None = None
    convert_from: str | None = None
    ollama: OllamaSettings | None = None
    openrouter: OpenRouterSettings | None = None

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

        authors = _parse_authors(data)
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

        openrouter_settings = None
        openrouter_data = data.get("openrouter")
        if openrouter_data:
            cache_file = openrouter_data.get("cache_file")
            cache_path = None
            if cache_file:
                cache_path = Path(cache_file)
                if not cache_path.is_absolute():
                    cache_path = (root / cache_path).resolve()

            openrouter_settings = OpenRouterSettings(
                enabled=openrouter_data.get("enabled", False),
                model=openrouter_data.get("model", "google/gemini-2.5-flash-lite"),
                base_url=openrouter_data.get(
                    "base_url",
                    "https://openrouter.ai/api/v1",
                ),
                api_key=openrouter_data.get("api_key", ""),
                api_key_env=openrouter_data.get("api_key_env", "OPENROUTER_API_KEY"),
                timeout_seconds=openrouter_data.get("timeout_seconds", 120),
                cache_file=cache_path,
                system_prompt=openrouter_data.get("system_prompt", DEFAULT_SYSTEM_PROMPT),
                rewrite_in_dry_run=openrouter_data.get("rewrite_in_dry_run", False),
                fallback_on_error=openrouter_data.get("fallback_on_error", True),
                site_url=openrouter_data.get("site_url", ""),
                site_name=openrouter_data.get("site_name", "repo-convert"),
            )

        return cls(
            source_repo=source,
            target_repo=target,
            authors=authors,
            replacements=replacements,
            exclude_globs=data.get("exclude_globs", ["*.md"]),
            preserve_commit_dates=data.get("preserve_commit_dates", True),
            skip_empty_commits=data.get("skip_empty_commits", True),
            skip_merge_commits=data.get("skip_merge_commits", True),
            remove_comments=data.get("remove_comments", False),
            combine_commits_below_lines=data.get("combine_commits_below_lines", 100),
            rename_paths=data.get("rename_paths", True),
            placeholder_images=data.get("placeholder_images", False),
            keep_only_files=data.get("keep_only_files", {}),
            keep=_parse_keep_dirs(data.get("keep", [])),
            tail_commits=_parse_optional_positive_int(data.get("tail_commits")),
            convert_from=data.get("convert_from"),
            ollama=ollama_settings,
            openrouter=openrouter_settings,
        )


def _parse_authors(data: dict) -> list[Author]:
    if "authors" in data:
        authors_data = data["authors"]
        if not authors_data:
            raise ValueError("authors must contain at least one entry")
        return [
            Author(
                name=item["name"],
                email=item["email"],
                weight=max(1, int(item.get("weight", 1))),
            )
            for item in authors_data
        ]

    if "author" in data:
        author_data = data["author"]
        return [
            Author(
                name=author_data["name"],
                email=author_data["email"],
                weight=max(1, int(author_data.get("weight", 1))),
            )
        ]

    raise ValueError("Config must include authors (or legacy author)")


def _parse_keep_dirs(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("keep must be a list of directory paths")
    keep_dirs: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("keep entries must be non-empty strings")
        normalized = item.strip().replace("\\", "/")
        if not normalized.endswith("/"):
            normalized += "/"
        keep_dirs.append(normalized)
    return keep_dirs


def _parse_optional_positive_int(value: object) -> int | None:
    if value is None:
        return None
    parsed = int(value)
    if parsed <= 0:
        raise ValueError("tail_commits must be a positive integer")
    return parsed
