from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from app.platform.arch import BUILD_ARCH

from .comments import Comment, discover_sidecars, read_comments

PLAYBACK_AVAILABLE = sys.platform == "win32" and BUILD_ARCH == "x86_64"
VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi", ".ts", ".m2ts",
    ".wmv", ".mpg", ".mpeg", ".vob", ".rm", ".rmvb", ".3gp", ".ogv", ".mxf", ".asf",
})
VIDEO_FILTER = "视频文件 (" + " ".join("*" + extension for extension in sorted(VIDEO_EXTENSIONS)) + ")"
DANMAKU_FILTER = "弹幕文件 (*.xml *.ass *.ssa *.json *.bin *.pb)"


def isVideo(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def readJson(store, key, fallback):
    try:
        return json.loads(store.value(key, "", type=str))
    except (TypeError, ValueError, RecursionError):
        return fallback


def mediaKey(path: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()


def commentKey(comment: Comment) -> str:
    record = comment.id or f"{comment.kind}\0{comment.time:.3f}\0{comment.text}"
    return hashlib.sha256(record.encode("utf-8")).hexdigest()


@dataclass
class LoadedComments:
    comments: list[Comment]
    files: list[Path]
    skipped: int
    errors: list[str]


def loadComments(video: Path, files: tuple[Path, ...]) -> LoadedComments:
    result = LoadedComments([], [], 0, [])
    try:
        candidates = files or tuple(discover_sidecars(video)[0])
    except OSError as error:
        result.errors.append(str(error))
        return result

    seen = set()
    for path in dict.fromkeys(candidates):
        try:
            parsed = read_comments(path)
        except (ValueError, OSError, SyntaxError, RecursionError) as error:
            result.errors.append(f"{path.name} · {error}")
            continue
        if not parsed.comments:
            result.errors.append(f"{path.name} · 没有可识别的弹幕")
            continue
        result.files.append(path)
        result.skipped += parsed.skipped
        for comment in parsed.comments:
            if comment.id and comment.id != "0":
                if comment.id in seen:
                    continue
                seen.add(comment.id)
            result.comments.append(comment)
        if not files:
            break
    result.comments.sort(key=lambda item: item.time)
    return result
