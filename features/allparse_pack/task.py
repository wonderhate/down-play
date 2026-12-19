from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from app.models.task import SpecialFileSize, Task, TaskError, TaskFile, TaskOptions
from http_pack.task import HttpTaskStep

from .allparse_client import ParsedMediaResult, build_signed_media_url

_REFRESH_CALLBACK = None
_PROXY_SIGN_CALLBACK = None


def bindRuntimeCallbacks(refresh_cb, proxy_sign_cb) -> None:
    global _REFRESH_CALLBACK, _PROXY_SIGN_CALLBACK
    _REFRESH_CALLBACK = refresh_cb
    _PROXY_SIGN_CALLBACK = proxy_sign_cb


@dataclass(kw_only=True)
class AllParseAssetStep(HttpTaskStep):
    sourceUrl: str = ""
    proxyUrl: str = ""
    assetIndex: int = 0
    mediaType: str = "video"
    quality: str = ""

    @property
    def outputPath(self) -> str:
        if self.filePath:
            return self.filePath
        if hasattr(self, "_task"):
            return str(self._task.toFilePath(self.fileIndex))
        return ""

    async def run(
        self,
        reportSpeed: Callable[[int], None],
        waitForSpeedLimit: Callable[[], Awaitable[None]],
    ) -> None:
        try:
            await super().run(reportSpeed, waitForSpeedLimit)
            return
        except TaskError as error:
            status = error.params.get("status")
            if status not in {403, 410}:
                raise

            # 1. 403 防盗链拦截：优先回退到 ALLParse /media 代理端点
            if status == 403:
                fallback_proxy = self._resolveProxyUrl()
                if fallback_proxy and fallback_proxy != self.url:
                    logger.warning("直链返回 403，回退至 ALLParse /media 代理下载 {}", self.outputPath)
                    self.url = fallback_proxy
                    self.headers = {}
                    try:
                        await super().run(reportSpeed, waitForSpeedLimit)
                        return
                    except TaskError as proxy_error:
                        if proxy_error.params.get("status") not in {403, 410}:
                            raise

            # 2. 短效直链过期（403/410）：尝试重新调用 ALLParse 刷新直链
            if self.sourceUrl and _REFRESH_CALLBACK is not None:
                logger.warning("直链返回 HTTP {}，尝试重新解析刷新直链 {}", status, self.sourceUrl)
                refreshed = await _REFRESH_CALLBACK(self.sourceUrl, self.assetIndex)
                if refreshed is not None:
                    self.url = refreshed.url
                    self.proxyUrl = refreshed.proxy_url
                    self.headers = dict(refreshed.headers)
                    await super().run(reportSpeed, waitForSpeedLimit)
                    return

            raise

    def _resolveProxyUrl(self) -> str:
        if _PROXY_SIGN_CALLBACK is not None and self.url and "/media?" not in self.url:
            signed = _PROXY_SIGN_CALLBACK(self.url, Path(self.outputPath).stem)
            if signed:
                return signed
        return self.proxyUrl


@dataclass(kw_only=True, eq=False)
class AllParseTask(Task):
    packId: str = "allparse"
    canEdit = True
    platform: str = ""
    mediaKind: str = "video"
    author: str = ""
    sourceUrl: str = ""
    playUrl: str = ""
    playProxyUrl: str = ""
    playHeaders: dict[str, str] = field(default_factory=dict)

    @property
    def isPlayableVideo(self) -> bool:
        return bool(self.playUrl or self.playProxyUrl)

    def bestPlayTarget(self) -> tuple[str, dict[str, str]]:
        """优先返回本地 Sidecar 签名 /media 代理地址以确保 mpv 防盗链兼容，否则返回直链 + 请求头。"""
        if self.playUrl and _PROXY_SIGN_CALLBACK is not None:
            signed = _PROXY_SIGN_CALLBACK(self.playUrl, self.name)
            if signed:
                return signed, {}
        if self.playProxyUrl:
            return self.playProxyUrl, {}
        return self.playUrl, dict(self.playHeaders)


def buildAllParseTask(result: ParsedMediaResult, options: TaskOptions) -> AllParseTask:
    assets = result.assets
    is_multi = len(assets) > 1
    primary_video = result.primary_video

    if is_multi:
        task_name = result.title
        task_files = [
            TaskFile(index=i, relativePath=asset.filename, size=asset.size, selected=True)
            for i, asset in enumerate(assets)
        ]
        total_size = sum(a.size for a in assets if a.size > 0)
    else:
        task_name = assets[0].filename
        task_files = None
        total_size = assets[0].size if assets[0].size > 0 else SpecialFileSize.UNKNOWN

    task = AllParseTask(
        name=task_name,
        url=result.source_url,
        fileSize=total_size,
        outputFolder=options.outputFolder,
        files=task_files,
        platform=result.platform,
        mediaKind="album" if is_multi else assets[0].media_type,
        author=result.author,
        sourceUrl=result.source_url,
        playUrl=primary_video.url if primary_video else "",
        playProxyUrl=primary_video.proxy_url if primary_video else "",
        playHeaders=dict(primary_video.headers) if primary_video else {},
    )

    for idx, asset in enumerate(assets):
        merged_headers = {**options.headers, **asset.headers}
        step = AllParseAssetStep(
            stepIndex=idx + 1,
            fileIndex=idx if is_multi else None,
            url=asset.url,
            sourceUrl=result.source_url,
            proxyUrl=asset.proxy_url,
            assetIndex=idx,
            mediaType=asset.media_type,
            quality=asset.quality,
            fileSize=asset.size if asset.size > 0 else SpecialFileSize.UNKNOWN,
            headers=merged_headers,
            clientProfile=options.clientProfile,
            userAgent=merged_headers.get("User-Agent") or options.userAgent,
            subworkerCount=options.subworkerCount,
            canUseRangeRequests=True,
        )
        task.addStep(step)

    return task
