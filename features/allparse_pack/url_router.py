from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from loguru import logger

from app.models.task import TaskError, TaskOptions, toHost, toScheme

from .allparse_client import extract_url, host_matches

if TYPE_CHECKING:
    from app.models.pack import TaskParser
    from app.models.task import Task
    from .pack import AllParsePack

ENGINE_AUTO = "auto"
ENGINE_NATIVE = "native"
ENGINE_ALLPARSE = "allparse"

DEFAULT_ALLPARSE_HOSTS: frozenset[str] = frozenset({
    "douyin.com", "iesdouyin.com", "v.douyin.com",
    "xiaohongshu.com", "xhslink.com", "xhslink.cn",
    "kuaishou.com", "chenzhongtech.com", "gifshow.com", "v.kuaishou.com",
    "bilibili.com", "b23.tv",
    "weibo.com", "weibo.cn", "weibo.com.cn", "t.cn",
    "x.com", "twitter.com", "t.co",
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "instagram.com", "instagr.am",
    "tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
})

DIRECT_FILE_EXTENSIONS: frozenset[str] = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".ts", ".m2ts",
    ".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".wma", ".opus",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst",
    ".exe", ".msi", ".dmg", ".deb", ".rpm", ".appimage", ".pkg",
    ".iso", ".img", ".pdf", ".epub", ".apk", ".ipa", ".torrent", ".m3u8", ".mpd",
})

NATIVE_ONLY_SCHEMES: frozenset[str] = frozenset({
    "magnet", "ed2k", "ftp", "ftps", "thunder", "flashget", "qqdl", "file",
})


def parse_excluded_domains(raw: str) -> set[str]:
    result: set[str] = set()
    for part in raw.replace(";", ",").replace("\n", ",").split(","):
        cleaned = part.strip().lower().lstrip(".")
        if cleaned:
            result.add(cleaned)
    return result


def is_excluded_url(url: str, excluded_domains: Iterable[str]) -> bool:
    host = toHost(url).lower()
    if not host:
        return False
    return any(host_matches(host, domain) for domain in excluded_domains)


def is_allparse_supported_url(url: str, dynamic_hosts: Iterable[str] = ()) -> bool:
    scheme = toScheme(url)
    if scheme not in {"http", "https"}:
        return False
    host = toHost(url).lower()
    if not host:
        return False
    all_hosts = set(DEFAULT_ALLPARSE_HOSTS)
    all_hosts.update(h.lower() for h in dynamic_hosts if h)
    return any(host_matches(host, domain) for domain in all_hosts)


def is_direct_file_url(url: str) -> bool:
    scheme = toScheme(url)
    if scheme in NATIVE_ONLY_SCHEMES:
        return True
    if scheme not in {"http", "https"}:
        return False
    try:
        path = urlparse(url).path.lower()
    except ValueError:
        return False
    return any(path.endswith(ext) for ext in DIRECT_FILE_EXTENSIONS)


def _match_parser(parser: TaskParser, options: TaskOptions) -> bool:
    try:
        return parser.match(options)
    except ValueError:
        return False


async def _run_native_parsers(parsers: list[TaskParser], options: TaskOptions) -> Task:
    if not parsers:
        raise TaskError("不支持该链接")
    if not options.isProbed:
        return await parsers[0].parse(options)
    for parser in parsers[:-1]:
        try:
            return await parser.parse(options)
        except Exception as e:
            logger.opt(exception=e).warning("无法按内容解析，按普通文件下载 {}", options.url)
    return await parsers[-1].parse(options)


async def route_parse(
    options: TaskOptions,
    parsers: list[TaskParser],
    allparse_pack: AllParsePack | None,
) -> Task:
    """URL 路由与防冲突调度器：原生优先 + 失败自动兜底 + 手动强制切换。"""
    cleaned_url = extract_url(options.url)
    if cleaned_url and cleaned_url != options.url:
        options = replace(options, url=cleaned_url)

    engine = getattr(options, "parseEngine", ENGINE_AUTO) or ENGINE_AUTO
    allparse_enabled = (
        allparse_pack is not None
        and allparse_pack.config is not None
        and allparse_pack.config.mode.value != "disabled"
    )

    # 1. 手动强制：ALLParse
    if engine == ENGINE_ALLPARSE:
        if allparse_pack is None:
            raise TaskError("ALLParse 功能包未加载")
        return await allparse_pack.parseWithAllParse(options)

    native_parsers = [
        p for p in parsers
        if (p.pack is None or p.pack.packId != "allparse") and _match_parser(p, options)
    ]

    # 2. 手动强制：仅原生引擎
    if engine == ENGINE_NATIVE:
        return await _run_native_parsers(native_parsers, options)

    # 3. 自动模式（默认）：原生优先，冲突规避
    if not allparse_enabled or options.isProbed:
        return await _run_native_parsers(native_parsers, options)

    excluded = parse_excluded_domains(allparse_pack.config.excludedDomains.value)
    fallback_enabled = bool(allparse_pack.config.fallbackOnNativeError.value)
    dynamic_hosts = allparse_pack.sidecar.platform_hosts

    specialized_native = [
        p for p in native_parsers
        if p.pack is None or p.pack.packId != "http"
    ]
    is_native_priority = (
        bool(specialized_native)
        or is_direct_file_url(options.url)
        or is_excluded_url(options.url, excluded)
    )

    if is_native_priority:
        try:
            return await _run_native_parsers(native_parsers, options)
        except Exception as native_error:
            if fallback_enabled and toScheme(options.url) in {"http", "https"}:
                logger.warning(
                    "原生解析失败，尝试使用 ALLParse 自动兜底 {}: {}",
                    options.url, native_error,
                )
                try:
                    return await allparse_pack.parseWithAllParse(options)
                except Exception as fallback_error:
                    logger.warning("ALLParse 自动兜底也失败 {}: {}", options.url, fallback_error)
                    raise native_error from fallback_error
            raise

    # 未命中原生专用平台/排除域名：命中 ALLParse 平台则交由 ALLParse
    if is_allparse_supported_url(options.url, dynamic_hosts):
        return await allparse_pack.parseWithAllParse(options)

    # 兜底走原生 HTTP 解析
    try:
        return await _run_native_parsers(native_parsers, options)
    except Exception as native_error:
        if fallback_enabled and is_allparse_supported_url(options.url, dynamic_hosts):
            return await allparse_pack.parseWithAllParse(options)
        raise
