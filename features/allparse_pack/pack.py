from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger
from PySide6.QtWidgets import QApplication

from app.i18n import N
from app.models.pack import FeaturePack, TaskParser
from app.models.task import Task, TaskOptions

from .allparse_client import ParsedMediaAsset, build_signed_media_url, extract_url
from .allparse_sidecar import AllParseSidecarManager
from .config import allparseConfig
from .task import AllParseAssetStep, AllParseTask, bindRuntimeCallbacks, buildAllParseTask
from .url_router import is_allparse_supported_url, is_excluded_url, parse_excluded_domains

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from app.models.pack import PackServices
    from app.view.cards.draft_cards import DraftCard
    from app.view.cards.task_cards import TaskCard
    from app.view.components.option_cards import OptionCard


class AllParseParser(TaskParser):
    priority = 65

    def match(self, options: TaskOptions) -> bool:
        if allparseConfig.mode.value == "disabled":
            return False
        cleaned = extract_url(options.url) or options.url.strip()
        if not cleaned:
            return False
        excluded = parse_excluded_domains(allparseConfig.excludedDomains.value)
        if is_excluded_url(cleaned, excluded):
            return False
        dynamic_hosts = self.pack.sidecar.platform_hosts if isinstance(self.pack, AllParsePack) else ()
        return is_allparse_supported_url(cleaned, dynamic_hosts)

    async def parse(self, options: TaskOptions) -> Task:
        assert isinstance(self.pack, AllParsePack)
        return await self.pack.parseWithAllParse(options)


class AllParsePack(FeaturePack):
    packId = "allparse"
    capturedLinks = N("AllParsePack", "短视频与图文链接（抖音、小红书、快手、微博、X、Instagram、TikTok）")
    parsers = [AllParseParser]

    def __init__(self, services: PackServices) -> None:
        super().__init__(services)
        self.sidecar = AllParseSidecarManager()
        self.config = allparseConfig
        allparseConfig._sidecar = self.sidecar
        allparseConfig._onConfigChanged = self._scheduleConfigure
        allparseConfig._onRestart = self._scheduleRestart
        bindRuntimeCallbacks(self._refreshAsset, self._signProxyUrl)

    def _scheduleConfigure(self) -> None:
        self.submit(
            self.sidecar.configure(
                allparseConfig.mode.value,
                allparseConfig.remoteUrl.value,
                allparseConfig.apiKey.value,
            )
        )

    def _scheduleRestart(self) -> None:
        self.submit(self.sidecar.restart())

    def _signProxyUrl(self, raw_url: str, title: str = "") -> str:
        if self.sidecar.mode != "sidecar" or not self.sidecar.is_running():
            return ""
        return build_signed_media_url(raw_url, self.sidecar.base_url, self.sidecar.proxy_secret, title=title)

    async def _refreshAsset(self, source_url: str, asset_index: int) -> ParsedMediaAsset | None:
        try:
            client = await self.sidecar.ensure_ready()
            result = await client.parse(source_url)
            if 0 <= asset_index < len(result.assets):
                return result.assets[asset_index]
            return result.assets[0] if result.assets else None
        except Exception as e:
            logger.warning("ALLParse 刷新直链失败 {}: {}", source_url, e)
            return None

    async def parseWithAllParse(self, options: TaskOptions) -> AllParseTask:
        client = await self.sidecar.ensure_ready()
        result = await client.parse(options.url)
        return buildAllParseTask(result, options)

    def taskCardClass(self, task: Task) -> type[TaskCard] | None:
        from .cards import AllParseTaskCard
        return AllParseTaskCard

    def draftCardClass(self, task: Task) -> type[DraftCard] | None:
        from .cards import AllParseDraftCard
        return AllParseDraftCard

    def optionCards(self, task: Task, parent: QWidget | None = None) -> list[OptionCard]:
        from app.view.components.option_cards import (
            HeadersEditCard, OutputFolderCard, SubworkerCountCard,
        )
        step = task.steps[0] if task.steps else None
        cards: list[OptionCard] = [OutputFolderCard(parent, initial=task.outputFolder)]
        if isinstance(step, AllParseAssetStep):
            cards.append(HeadersEditCard(parent, initial=step.headers))
            cards.append(SubworkerCountCard(parent, initial=step.subworkerCount))
        return cards

    async def activate(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.sidecar.stop)
        await self.sidecar.configure(
            allparseConfig.mode.value,
            allparseConfig.remoteUrl.value,
            allparseConfig.apiKey.value,
        )

    async def deactivate(self) -> None:
        self.sidecar.stop()
