from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from loguru import logger
from wreq import Client
from wreq.redirect import Policy

from app.client import buildClient
from app.models.task import TaskError
from app.platform.filesystem import toSafeFilename

URL_EXTRACT_RE = re.compile(
    r"https?://[^\s\u4e00-\u9fff<>\"'，。！？、）)】」』》〉〕]+",
    re.IGNORECASE,
)
TRAILING_PUNCT_RE = re.compile(r"[.,;:!?)\]}，。！？、）】」』》〉〕]+$")

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# 与 ALLParse src/services/media-proxy.ts 中 UPSTREAM_HEADERS 实测矩阵保持一致
REFERER_RULES: tuple[tuple[str, str | None], ...] = (
    ("douyinvod.com", "https://www.douyin.com/"),
    ("douyin.com", "https://www.douyin.com/"),
    ("douyinpic.com", "https://www.douyin.com/"),
    ("snssdk.com", "https://www.douyin.com/"),
    ("zjcdn.com", "https://www.douyin.com/"),
    ("bilivideo.com", "https://www.bilibili.com"),
    ("bilivideo.cn", "https://www.bilibili.com"),
    ("hdslb.com", "https://www.bilibili.com"),
    ("weibocdn.com", "https://weibo.com/"),
    ("sinaimg.cn", "https://weibo.com/"),
    ("xhscdn.com", None),
    ("xiaohongshu.com", None),
    ("kuaishou.com", None),
    ("kwimgs.com", None),
    ("chenzhongtech.com", None),
    ("gifshow.com", None),
    ("twimg.com", None),
    ("googlevideo.com", None),
    ("ytimg.com", None),
    ("fbcdn.net", None),
    ("cdninstagram.com", None),
    ("tiktokcdn.com", None),
    ("tiktokcdn-us.com", None),
    ("tiktokcdn-eu.com", None),
    ("tiktok.com", None),
    ("tikwm.com", None),
)

ERROR_CODE_HINTS: dict[str, str] = {
    "INVALID_URL": "链接格式无效，请检查后重试",
    "API_KEY_REQUIRED": "远程 ALLParse 服务需要 API Key，请在设置中填写",
    "API_KEY_INVALID": "API Key 无效或已吊销，请检查设置",
    "API_KEY_FORBIDDEN": "当前 API Key 缺少解析权限",
    "UNSUPPORTED_PLATFORM": "ALLParse 暂不支持该平台",
    "UNSUPPORTED_CONTENT": "暂不支持该内容类型",
    "CONTENT_NOT_FOUND": "作品不存在或已被删除",
    "CONTENT_RESTRICTED": "作品受限（私密、地区限制或不可访问）",
    "AUTH_REQUIRED": "该平台需要登录 Cookie，请点击设置中的\"打开配置目录\"配置 .env 后重启服务",
    "RISK_CONTROL": "触发平台风控校验，请稍后重试或在配置目录中补充 Cookie / 代理",
    "UPSTREAM_CHANGED": "上游平台接口已变更，请更新 ALLParse 引擎",
    "UPSTREAM_TIMEOUT": "上游平台请求超时，请检查网络或代理设置",
    "UPSTREAM_ERROR": "上游平台返回异常，请稍后重试",
    "RATE_LIMITED": "请求过于频繁，请稍后再试",
    "MEDIA_PROXY_DISABLED": "ALLParse /media 代理未启用",
    "MEDIA_LINK_EXPIRED": "直链已过期，请重新解析",
    "CONFIG_MISSING": "ALLParse 缺少必要配置，请在配置目录中完善 .env",
    "SERVICE_UNAVAILABLE": "ALLParse 服务未就绪，请检查设置或重启服务",
    "INTERNAL": "ALLParse 内部错误",
}


def extract_url(raw_text: str) -> str | None:
    if not raw_text:
        return None
    match = URL_EXTRACT_RE.search(raw_text)
    if not match:
        return None
    cleaned = TRAILING_PUNCT_RE.sub("", match.group(0)).strip()
    return cleaned or None


def sanitize_title(title: str, fallback: str = "media") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(title or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return toSafeFilename(cleaned, fallback=fallback, maxLength=120)


def host_matches(host: str, domain: str) -> bool:
    h = host.lower().strip(".")
    d = domain.lower().strip(".")
    return bool(h and d) and (h == d or h.endswith(f".{d}"))


def headers_for_media_url(raw_url: str) -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": BROWSER_UA}
    try:
        host = (urlparse(raw_url).hostname or "").lower()
    except ValueError:
        return headers
    for domain, referer in REFERER_RULES:
        if host_matches(host, domain):
            if referer:
                headers["Referer"] = referer
            break
    return headers


def build_signed_media_url(
    raw_url: str,
    base_url: str,
    proxy_secret: str,
    title: str = "",
    ttl_seconds: int = 600,
) -> str:
    if not raw_url or not base_url or not proxy_secret:
        return ""
    if raw_url.startswith(f"{base_url.rstrip('/')}/media?"):
        return raw_url
    normalized = f"https://{raw_url[7:]}" if raw_url.startswith("http://") else raw_url
    exp = int(time.time()) + ttl_seconds
    sig = hmac.new(
        proxy_secret.encode("utf-8"),
        f"{normalized}\n{exp}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    encoded_url = base64.urlsafe_b64encode(normalized.encode("utf-8")).decode("ascii").rstrip("=")
    params: dict[str, str] = {"u": encoded_url, "exp": str(exp), "sig": sig}
    if title:
        params["title"] = title[:80]
    return f"{base_url.rstrip('/')}/media?{urlencode(params)}"


def guess_asset_extension(url: str, media_type: str) -> str:
    try:
        path = urlparse(url).path
        suffix = Path(path).suffix.lower()
        if suffix in {".mp4", ".webm", ".mov", ".mkv", ".flv", ".m4a", ".mp3", ".aac", ".ogg",
                      ".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".avif"}:
            return suffix
    except ValueError:
        pass
    if media_type == "image":
        return ".jpg"
    if media_type == "audio":
        return ".m4a"
    return ".mp4"


class AllParseError(TaskError):
    def __init__(self, code: str, message: str = "", detail: dict[str, Any] | None = None):
        self.code = code or "INTERNAL"
        self.detail = detail or {}
        hint = ERROR_CODE_HINTS.get(self.code, "")
        final_message = message.strip() if message and message.strip() else hint or "ALLParse 解析失败"
        if hint and message and hint not in final_message and self.code in {
            "AUTH_REQUIRED", "RISK_CONTROL", "API_KEY_REQUIRED", "API_KEY_INVALID", "CONFIG_MISSING",
        }:
            final_message = f"{final_message}（{hint}）"
        super().__init__(final_message)


@dataclass
class ParsedMediaAsset:
    url: str
    proxy_url: str
    media_type: str  # "video" | "image" | "audio"
    filename: str
    headers: dict[str, str] = field(default_factory=dict)
    quality: str = ""
    size: int = 0
    width: int = 0
    height: int = 0
    duration_ms: int = 0
    cover_url: str = ""
    audio_url: str = ""
    variants: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ParsedMediaResult:
    source_url: str
    platform: str
    title: str
    author: str = ""
    item_id: str = ""
    kind: str = "video"
    assets: list[ParsedMediaAsset] = field(default_factory=list)
    via: str = ""

    @property
    def primary_video(self) -> ParsedMediaAsset | None:
        return next((a for a in self.assets if a.media_type == "video"), None)


def _is_loopback(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


class AllParseClient:
    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        proxy_secret: str = "",
        timeout: int = 25,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.proxy_secret = proxy_secret.strip()
        self.timeout = timeout

    def _build_http_client(self, timeout: int | None = None) -> Client:
        effective_timeout = timeout or self.timeout
        if _is_loopback(self.base_url):
            return Client(
                no_proxy=True,
                tls_verify=False,
                redirect=Policy.limited(5),
                timeout=timedelta(seconds=effective_timeout),
            )
        return buildClient(emulation=None, timeout=effective_timeout)

    def _request_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
            headers["X-API-Key"] = self.api_key
        return headers

    async def health_check(self, timeout: int = 3) -> bool:
        if not self.base_url:
            return False
        client = self._build_http_client(timeout=timeout)
        try:
            response = await client.get(f"{self.base_url}/health", headers=self._request_headers())
            try:
                if response.status.as_int() != 200:
                    return False
                data = await response.json()
                return isinstance(data, dict) and data.get("status") == "ok"
            finally:
                response.close()
        except Exception:
            return False
        finally:
            client.close()

    async def get_platforms(self, timeout: int = 5) -> list[dict[str, Any]]:
        if not self.base_url:
            return []
        client = self._build_http_client(timeout=timeout)
        try:
            response = await client.get(f"{self.base_url}/platforms", headers=self._request_headers())
            try:
                if response.status.as_int() != 200:
                    return []
                payload = await response.json()
                if isinstance(payload, dict) and payload.get("success") and isinstance(payload.get("data"), list):
                    return [item for item in payload["data"] if isinstance(item, dict)]
                return []
            finally:
                response.close()
        except Exception as e:
            logger.debug("ALLParse /platforms 请求失败: {}", e)
            return []
        finally:
            client.close()

    async def parse(self, url: str) -> ParsedMediaResult:
        cleaned = extract_url(url) or url.strip()
        if not cleaned:
            raise AllParseError("INVALID_URL", "请输入有效的链接")
        if not self.base_url:
            raise AllParseError("SERVICE_UNAVAILABLE", "ALLParse 服务地址未配置或未启动")

        client = self._build_http_client(timeout=self.timeout)
        try:
            headers = {**self._request_headers(), "Content-Type": "application/json"}
            response = await client.post(
                f"{self.base_url}/parse",
                headers=headers,
                json={"url": cleaned},
            )
            try:
                status = response.status.as_int()
                try:
                    payload = await response.json()
                except Exception:
                    text = await response.text()
                    raise AllParseError("UPSTREAM_ERROR", f"ALLParse 返回非 JSON 响应（HTTP {status}）: {text[:160]}")
            finally:
                response.close()
        except AllParseError:
            raise
        except Exception as e:
            raise AllParseError("SERVICE_UNAVAILABLE", f"无法连接到 ALLParse 服务：{e}") from e
        finally:
            client.close()

        if not isinstance(payload, dict):
            raise AllParseError("INTERNAL", "ALLParse 响应格式异常")

        if not payload.get("success"):
            err = payload.get("error") or {}
            if isinstance(err, dict):
                raise AllParseError(
                    str(err.get("code") or "INTERNAL"),
                    str(err.get("message") or ""),
                    err.get("detail") if isinstance(err.get("detail"), dict) else None,
                )
            raise AllParseError("INTERNAL", str(err or "ALLParse 解析失败"))

        data = payload.get("data")
        if not isinstance(data, dict):
            raise AllParseError("INTERNAL", "ALLParse 未返回有效解析结果")

        return self._to_result(cleaned, data)

    def _to_result(self, source_url: str, data: dict[str, Any]) -> ParsedMediaResult:
        platform = str(data.get("platform") or "unknown")
        item_id = str(data.get("id") or "")
        kind = str(data.get("kind") or "video")
        raw_title = str(data.get("title") or "").strip() or f"{platform}_{item_id or int(time.time())}"
        title = sanitize_title(raw_title, fallback=f"{platform}_{item_id or 'media'}")

        author_obj = data.get("author")
        author = str(author_obj.get("name") or "").strip() if isinstance(author_obj, dict) else ""

        raw_assets = data.get("assets") or []
        valid_assets = [a for a in raw_assets if isinstance(a, dict) and a.get("url") and a.get("type") != "cover"]
        if not valid_assets:
            raise AllParseError("UNSUPPORTED_CONTENT", "未解析到可下载的媒体资源")

        multi = len(valid_assets) > 1
        assets: list[ParsedMediaAsset] = []
        for idx, item in enumerate(valid_assets, start=1):
            media_type = str(item.get("type") or "video")
            if media_type not in {"video", "image", "audio"}:
                media_type = "video"
            raw_url = str(item.get("url") or "").strip()
            ext = guess_asset_extension(raw_url, media_type)

            part_title = str(item.get("partTitle") or "").strip()
            if multi:
                base_name = sanitize_title(part_title, fallback=f"{idx:02d}") if part_title else f"{idx:02d}_{title[:40]}"
                filename = f"{base_name}{ext}"
            else:
                filename = f"{title}{ext}"

            variants = [v for v in (item.get("variants") or []) if isinstance(v, dict) and v.get("url")]
            quality = ""
            if variants:
                quality = str(variants[0].get("ratio") or "")
            elif item.get("height"):
                quality = f"{int(item['height'])}p"

            proxy_url = build_signed_media_url(
                raw_url,
                self.base_url,
                self.proxy_secret,
                title=f"{title}-{idx}" if multi else title,
            )
            if not proxy_url and "/media?" in raw_url:
                proxy_url = raw_url

            assets.append(ParsedMediaAsset(
                url=raw_url,
                proxy_url=proxy_url,
                media_type=media_type,
                filename=toSafeFilename(filename, fallback=f"media_{idx}{ext}"),
                headers=headers_for_media_url(raw_url),
                quality=quality,
                size=int(item.get("size") or 0),
                width=int(item.get("width") or 0),
                height=int(item.get("height") or 0),
                duration_ms=int(item.get("durationMs") or 0),
                cover_url=str(item.get("coverUrl") or ""),
                audio_url=str(item.get("audioUrl") or ""),
                variants=variants,
            ))

        return ParsedMediaResult(
            source_url=source_url,
            platform=platform,
            title=title,
            author=author,
            item_id=item_id,
            kind=kind,
            assets=assets,
            via=str(data.get("via") or ""),
        )
