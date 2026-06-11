from __future__ import annotations

from pathlib import PurePosixPath

IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".tif",
    ".tiff",
}

# Minimal valid 1x1 images (empty/transparent where applicable).
PNG_1X1 = bytes(
    [
        0x89,
        0x50,
        0x4E,
        0x47,
        0x0D,
        0x0A,
        0x1A,
        0x0A,
        0x00,
        0x00,
        0x00,
        0x0D,
        0x49,
        0x48,
        0x44,
        0x52,
        0x00,
        0x00,
        0x00,
        0x01,
        0x00,
        0x00,
        0x00,
        0x01,
        0x08,
        0x06,
        0x00,
        0x00,
        0x00,
        0x1F,
        0x15,
        0xC4,
        0x89,
        0x00,
        0x00,
        0x00,
        0x0A,
        0x49,
        0x44,
        0x41,
        0x54,
        0x78,
        0x9C,
        0x63,
        0x00,
        0x01,
        0x00,
        0x00,
        0x05,
        0x00,
        0x01,
        0x0D,
        0x0A,
        0x2D,
        0xB4,
        0x00,
        0x00,
        0x00,
        0x00,
        0x49,
        0x45,
        0x4E,
        0x44,
        0xAE,
        0x42,
        0x60,
        0x82,
    ]
)

JPEG_1X1 = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
    b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
    b"\x1c $.\' \",#\x1c\x1c(7),01444\x1f\'9=82<.342\xff\xc0\x00\x0b\x08"
    b"\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x14\x00\x01\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x08\xff\xc4\x00\x14"
    b"\x10\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\xff\xda\x00\x08\x01\x01\x00\x00?\x00\x7f\xff\xd9"
)

GIF_1X1 = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!\xf9\x04"
    b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D"
    b"\x01\x00;"
)

WEBP_1X1 = bytes.fromhex(
    "524946463a00000057454250565038204c0000002f001000010001"
    "002e01002d01003e010000fe021000"
)

BMP_1X1 = (
    b"BM\x3a\x00\x00\x00\x00\x00\x00\x00\x36\x00\x00\x00\x28\x00\x00\x00"
    b"\x01\x00\x00\x00\x01\x00\x00\x00\x01\x00\x18\x00\x00\x00\x00\x00"
    b"\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\xff\xff\xff\x00"
)

_PLACEHOLDERS = {
    ".png": PNG_1X1,
    ".jpg": JPEG_1X1,
    ".jpeg": JPEG_1X1,
    ".gif": GIF_1X1,
    ".webp": WEBP_1X1,
    ".bmp": BMP_1X1,
    ".ico": PNG_1X1,
    ".tif": PNG_1X1,
    ".tiff": PNG_1X1,
}


def is_image_path(path: str) -> bool:
    return PurePosixPath(path.replace("\\", "/")).suffix.lower() in IMAGE_EXTENSIONS


def placeholder_image_bytes(path: str) -> bytes:
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()
    return _PLACEHOLDERS.get(suffix, PNG_1X1)


def replace_image_bytes(path: str, data: bytes) -> bytes:
    if not is_image_path(path):
        return data
    return placeholder_image_bytes(path)


def replace_staged_images(repo) -> int:
    from repo_convert.git import list_staged_files, stage_files

    replaced_paths: list[str] = []
    for rel_path in list_staged_files(repo):
        if not is_image_path(rel_path):
            continue
        file_path = repo / rel_path
        if not file_path.is_file():
            continue
        placeholder = placeholder_image_bytes(rel_path)
        if file_path.read_bytes() == placeholder:
            continue
        file_path.write_bytes(placeholder)
        replaced_paths.append(rel_path)

    if replaced_paths:
        stage_files(repo, replaced_paths)
    return len(replaced_paths)


def stage_placeholder_image(repo, rel_path: str) -> None:
    from repo_convert.git import stage_files

    file_path = repo / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(placeholder_image_bytes(rel_path))
    stage_files(repo, [rel_path])


def apply_image_patch_ops(repo, ops: list[tuple[str, str]]) -> int:
    from repo_convert.git import run_git

    merged: dict[str, str] = {}
    for rel_path, op in ops:
        merged[rel_path] = op

    applied = 0
    for rel_path, op in merged.items():
        if op == "delete":
            run_git(repo, ["rm", "-f", "--ignore-unmatch", rel_path])
            applied += 1
        else:
            stage_placeholder_image(repo, rel_path)
            applied += 1
    return applied
