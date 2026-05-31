from __future__ import annotations

from pathlib import PurePosixPath


C_STYLE_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".cxx",
    ".go",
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
    if mode == "c":
        stripped = _strip_c_style_lines(lines)
    elif mode == "hash":
        stripped = _strip_hash_style_lines(lines)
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


def _strip_c_style_lines(lines: list[str]) -> list[str]:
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


def _strip_hash_style_lines(lines: list[str]) -> list[str]:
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

        if stripped.startswith("#!"):
            result.append(line)
            continue

        if stripped.startswith("#"):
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
