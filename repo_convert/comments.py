from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath


C_STYLE_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".cxx",
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".kts",
    ".m",
    ".mm",
    ".php",
    ".proto",
    ".rs",
    ".scala",
    ".swift",
    ".ts",
    ".tsx",
}

JS_TS_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mts", ".cts"}
RUST_EXTENSIONS = {".rs"}
KOTLIN_EXTENSIONS = {".kt", ".kts"}
SWIFT_EXTENSIONS = {".swift"}
SCALA_EXTENSIONS = {".scala"}
CS_EXTENSIONS = {".cs"}
CPP_EXTENSIONS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}

HASH_STYLE_EXTENSIONS = {
    ".bash",
    ".pl",
    ".py",
    ".pyi",
    ".pyw",
    ".r",
    ".rb",
    ".sh",
    ".toml",
    ".zsh",
}

HTML_STYLE_EXTENSIONS = {
    ".htm",
    ".html",
    ".mdx",
    ".svg",
    ".vue",
    ".xml",
}

SQL_EXTENSIONS = {".sql"}
LUA_EXTENSIONS = {".lua"}

HASH_STYLE_NAMES = {
    "dockerfile",
    "makefile",
    "rakefile",
    "gemfile",
}


def strip_comments_from_file(content: str, filepath: str) -> str:
    mode = _comment_mode_for_path(filepath)
    if mode is None:
        return content

    lines = content.splitlines(keepends=True)
    if mode == "go":
        stripped = _strip_go_lines(lines)
    elif mode == "c":
        stripped = _strip_c_style_lines(
            lines,
            preserve_line=lambda stripped: _preserve_c_style_line(filepath, stripped),
        )
    elif mode == "hash":
        stripped = _strip_hash_style_lines(
            lines,
            preserve_line=lambda stripped: _preserve_hash_line(filepath, stripped),
        )
    elif mode == "html":
        stripped = _strip_html_style_lines(lines)
    elif mode == "sql":
        stripped = _strip_sql_lines(lines)
    elif mode == "lua":
        stripped = _strip_lua_lines(lines)
    else:
        return content

    stripped = _trim_leading_empty_lines(stripped)
    return _restore_trailing_newline("".join(stripped), content)


def _comment_mode_for_path(filepath: str) -> str | None:
    path = PurePosixPath(filepath.replace("\\", "/"))
    suffix = path.suffix.lower()
    name = path.name.lower()

    if suffix == ".go":
        return "go"
    if suffix in C_STYLE_EXTENSIONS:
        return "c"
    if suffix in HASH_STYLE_EXTENSIONS or name in HASH_STYLE_NAMES:
        return "hash"
    if suffix in HTML_STYLE_EXTENSIONS:
        return "html"
    if suffix in SQL_EXTENSIONS:
        return "sql"
    if suffix in LUA_EXTENSIONS:
        return "lua"
    return None


def _preserve_c_style_line(filepath: str, stripped: str) -> bool:
    suffix = PurePosixPath(filepath.replace("\\", "/")).suffix.lower()
    if suffix in JS_TS_EXTENSIONS:
        return _is_js_ts_directive_line(stripped)
    if suffix in RUST_EXTENSIONS:
        return _is_rust_directive_line(stripped)
    if suffix in KOTLIN_EXTENSIONS:
        return _is_kotlin_directive_line(stripped)
    if suffix in SWIFT_EXTENSIONS:
        return _is_swift_directive_line(stripped)
    if suffix in SCALA_EXTENSIONS:
        return _is_scala_directive_line(stripped)
    if suffix in CS_EXTENSIONS:
        return _is_csharp_directive_line(stripped)
    if suffix in CPP_EXTENSIONS:
        return _is_cpp_directive_line(stripped)
    return False


def _preserve_hash_line(filepath: str, stripped: str) -> bool:
    if stripped.startswith("#!"):
        return True

    path = PurePosixPath(filepath.replace("\\", "/"))
    suffix = path.suffix.lower()
    name = path.name.lower()
    lower = stripped.lower()

    common = (
        "# region",
        "# endregion",
        "# fmt:",
        "# isort:",
    )
    if lower.startswith(common):
        return True

    if suffix in {".py", ".pyi", ".pyw"}:
        return lower.startswith(
            (
                "# type:",
                "# type ",
                "# noqa",
                "# pragma:",
                "# pylint:",
                "# pyright:",
                "# mypy:",
                "# coding:",
                "# -*- coding:",
            )
        )

    if suffix in {".sh", ".bash", ".zsh"} or name == "dockerfile":
        return lower.startswith("# shellcheck")

    if suffix == ".rb":
        return lower.startswith(
            (
                "# frozen_string_literal:",
                "# encoding:",
                "# warn_indent:",
            )
        )

    if suffix == ".r":
        return lower.startswith("# nocov")

    if suffix == ".pl":
        return lower.startswith("# pragma")

    return False


def _is_go_directive_line(stripped: str) -> bool:
    if stripped.startswith("//go:"):
        return True
    if stripped.startswith("// +build"):
        return True
    if stripped.startswith("//line "):
        return True
    return False


def _is_js_ts_directive_line(stripped: str) -> bool:
    if stripped.startswith("/// <reference"):
        return True
    if stripped.startswith("//@ts-"):
        return True
    if stripped.startswith("// @ts-"):
        return True
    if stripped.startswith("// eslint-") or stripped.startswith("// eslint "):
        return True
    if stripped.startswith("// #region") or stripped.startswith("// #endregion"):
        return True
    return False


def _is_rust_directive_line(stripped: str) -> bool:
    lower = stripped.lower()
    if lower.startswith("// @generated"):
        return True
    if lower.startswith("// this file is @generated"):
        return True
    if lower.startswith("// rustfmt"):
        return True
    if lower.startswith("// clippy::"):
        return True
    return False


def _is_kotlin_directive_line(stripped: str) -> bool:
    lower = stripped.lower()
    if lower.startswith("// @file:"):
        return True
    if lower.startswith("//region") or lower.startswith("//endregion"):
        return True
    return False


def _is_swift_directive_line(stripped: str) -> bool:
    return stripped.lower().startswith("// swiftlint:")


def _is_scala_directive_line(stripped: str) -> bool:
    lower = stripped.lower()
    return lower.startswith("// scalastyle:") or lower.startswith("// scalafix:")


def _is_csharp_directive_line(stripped: str) -> bool:
    lower = stripped.lower()
    return lower.startswith("// #region") or lower.startswith("// #endregion")


def _is_cpp_directive_line(stripped: str) -> bool:
    if "NOLINT" in stripped:
        return True
    if stripped.startswith("// clang-format"):
        return True
    return False


def _is_lua_directive_line(stripped: str) -> bool:
    return stripped.lower().startswith("-- luacheck:")


def _strip_go_lines(lines: list[str]) -> list[str]:
    return _strip_c_style_lines(
        lines,
        preserve_line=_is_go_directive_line,
    )


def _strip_c_style_lines(
    lines: list[str],
    *,
    preserve_line: Callable[[str], bool] | None = None,
) -> list[str]:
    result: list[str] = []
    in_block = False

    for line in lines:
        if in_block:
            if "*/" in line:
                in_block = False
                tail = line.split("*/", 1)[1]
                if tail.strip():
                    result.append(tail)
            continue

        stripped = line.lstrip()
        if not stripped:
            result.append(line)
            continue

        if stripped.startswith("//"):
            if preserve_line and preserve_line(stripped):
                result.append(line)
            continue

        if stripped.startswith("/*"):
            if "*/" in stripped:
                prefix = line[: line.index("/*")]
                suffix = stripped.split("*/", 1)[1]
                if prefix.strip() or suffix.strip():
                    result.append(line)
                continue
            in_block = True
            continue

        result.append(line)

    return result


def _strip_hash_style_lines(
    lines: list[str],
    *,
    preserve_line: Callable[[str], bool] | None = None,
) -> list[str]:
    result: list[str] = []
    docstring_quote: str | None = None

    for line in lines:
        if docstring_quote is not None:
            if docstring_quote in line:
                docstring_quote = None
            continue

        stripped = line.lstrip()
        if not stripped:
            result.append(line)
            continue

        if stripped.startswith("#"):
            if preserve_line and preserve_line(stripped):
                result.append(line)
            continue

        for quote in ('"""', "'''"):
            if stripped.startswith(quote):
                if stripped.count(quote) >= 2 and len(stripped) > len(quote) * 2:
                    break
                docstring_quote = quote
                break
        else:
            result.append(line)
            continue

    return result


def _strip_html_style_lines(lines: list[str]) -> list[str]:
    result: list[str] = []
    in_block = False

    for line in lines:
        if in_block:
            if "-->" in line:
                in_block = False
                tail = line.split("-->", 1)[1]
                if tail.strip():
                    result.append(tail)
            continue

        stripped = line.lstrip()
        if not stripped:
            result.append(line)
            continue

        if stripped.startswith("<!--"):
            if "-->" in stripped:
                prefix = line[: line.index("<!--")]
                suffix = stripped.split("-->", 1)[1]
                if prefix.strip() or suffix.strip():
                    result.append(line)
                continue
            in_block = True
            continue

        result.append(line)

    return result


def _strip_sql_lines(lines: list[str]) -> list[str]:
    result: list[str] = []
    in_block = False

    for line in lines:
        if in_block:
            if "*/" in line:
                in_block = False
                tail = line.split("*/", 1)[1]
                if tail.strip():
                    result.append(tail)
            continue

        stripped = line.lstrip()
        if not stripped:
            result.append(line)
            continue

        if stripped.startswith("--"):
            continue

        if stripped.startswith("/*"):
            if "*/" in stripped:
                prefix = line[: line.index("/*")]
                suffix = stripped.split("*/", 1)[1]
                if prefix.strip() or suffix.strip():
                    result.append(line)
                continue
            in_block = True
            continue

        result.append(line)

    return result


def _strip_lua_lines(lines: list[str]) -> list[str]:
    result: list[str] = []
    in_block = False

    for line in lines:
        if in_block:
            if "*/" in line:
                in_block = False
            continue

        stripped = line.lstrip()
        if not stripped:
            result.append(line)
            continue

        if stripped.startswith("--") and not stripped.startswith("---"):
            if _is_lua_directive_line(stripped):
                result.append(line)
            continue

        if stripped.startswith("/*"):
            if "*/" in stripped:
                prefix = line[: line.index("/*")]
                suffix = stripped.split("*/", 1)[1]
                if prefix.strip() or suffix.strip():
                    result.append(line)
                continue
            in_block = True
            continue

        result.append(line)

    return result


def _trim_leading_empty_lines(lines: list[str]) -> list[str]:
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    return lines[index:]


def _restore_trailing_newline(text: str, original: str) -> str:
    if not text:
        return text
    if original.endswith("\n") and not text.endswith("\n"):
        return text + "\n"
    if not original.endswith("\n") and text.endswith("\n"):
        return text.rstrip("\n")
    return text
