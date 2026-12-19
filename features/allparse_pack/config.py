from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from qfluentwidgets import (
    ComboBoxSettingCard, FluentIcon, PushButton, SettingCard, SwitchSettingCard,
)

from app.config.cfg import BoolValidator, ConfigItem, OptionsConfigItem, OptionsValidator
from app.models.pack import PackConfig
from app.platform.desktop import openFile
from app.view.components.setting_card_group import CollapsibleSettingCardGroup
from app.view.components.setting_cards import LineEditSettingCard, addCardWidget

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from .allparse_sidecar import AllParseSidecarManager

MODE_OPTIONS = ["sidecar", "remote", "disabled"]


class AllParseStatusCard(SettingCard):
    def __init__(self, sidecar: AllParseSidecarManager, onRestart, parent=None):
        super().__init__(
            FluentIcon.CONNECT,
            "服务状态",
            "正在检测 ALLParse 服务状态...",
            parent,
        )
        self._sidecar = sidecar
        self._onRestart = onRestart

        self.openDirButton = PushButton("打开配置目录", self)
        self.restartButton = PushButton("重启服务", self)
        addCardWidget(self, self.openDirButton, spacing=8)
        addCardWidget(self, self.restartButton, spacing=8)

        self.openDirButton.clicked.connect(lambda: openFile(self._sidecar.config_dir))
        self.restartButton.clicked.connect(self._onRestartClicked)
        self._sidecar.statusChanged.connect(self._scheduleRefresh, owner=self)
        self.refresh()

    def _onRestartClicked(self) -> None:
        self.restartButton.setEnabled(False)
        self.setContent("正在重启 ALLParse 服务...")
        self._onRestart()

    def _scheduleRefresh(self) -> None:
        QTimer.singleShot(0, self, self.refresh)

    def refresh(self) -> None:
        state = self._sidecar.state
        mode = self._sidecar.mode
        count = len(self._sidecar.platforms)
        self.restartButton.setEnabled(mode != "disabled" and state != "starting")

        if mode == "disabled" or state == "disabled":
            self.setContent("已禁用")
        elif state == "starting":
            self.setContent("正在启动 / 连接服务...")
        elif state == "running":
            mode_label = "本地 Sidecar" if mode == "sidecar" else "远程 API"
            self.setContent(f"运行中（{mode_label} · {self._sidecar.base_url} · 已加载 {count} 个平台）")
        elif state == "error":
            self.setContent(f"异常：{self._sidecar.last_error or '服务不可用'}")
        else:
            self.setContent("未启动")


class AllParseConfig(PackConfig):
    _sidecar: AllParseSidecarManager | None = None
    _onConfigChanged = None
    _onRestart = None

    mode = OptionsConfigItem(
        "AllParse", "Mode", "sidecar", OptionsValidator(MODE_OPTIONS),
    )
    remoteUrl = ConfigItem("AllParse", "RemoteUrl", "")
    apiKey = ConfigItem("AllParse", "ApiKey", "")
    fallbackOnNativeError = ConfigItem(
        "AllParse", "FallbackOnNativeError", True, BoolValidator(),
    )
    excludedDomains = ConfigItem(
        "AllParse", "ExcludedDomains", "bilibili.com, b23.tv",
    )

    def settingGroups(self, parent: QWidget) -> list[CollapsibleSettingCardGroup]:
        group = CollapsibleSettingCardGroup(
            self.tr("短视频解析引擎 (ALLParse)"), "allparse", parent,
        )

        modeCard = ComboBoxSettingCard(
            self.mode,
            FluentIcon.APPLICATION,
            self.tr("运行模式"),
            self.tr("内置本地 Sidecar 自动启停，或连接外部 ALLParse 远程服务"),
            texts=[self.tr("内置本地服务"), self.tr("远程 API 服务"), self.tr("禁用")],
            parent=group,
        )
        remoteUrlCard = LineEditSettingCard(
            FluentIcon.GLOBE,
            self.tr("远程服务地址"),
            self.tr("外部 ALLParse API 的 Base URL，例如 http://127.0.0.1:7777"),
            configItem=self.remoteUrl,
            placeholder="http://127.0.0.1:7777",
            parent=group,
        )
        apiKeyCard = LineEditSettingCard(
            FluentIcon.FINGERPRINT,
            self.tr("API Key"),
            self.tr("远程 ALLParse 服务开启鉴权时填写"),
            configItem=self.apiKey,
            placeholder=self.tr("可选"),
            isPassword=True,
            parent=group,
        )
        fallbackCard = SwitchSettingCard(
            FluentIcon.SYNC,
            self.tr("原生解析失败时自动使用 ALLParse 兜底"),
            self.tr("B 站等原生平台解析失败时，自动转发至 ALLParse 重试"),
            self.fallbackOnNativeError,
            parent=group,
        )
        excludedCard = LineEditSettingCard(
            FluentIcon.FILTER,
            self.tr("排除域名"),
            self.tr("逗号分隔；命中的域名在自动模式下优先走原生引擎"),
            configItem=self.excludedDomains,
            placeholder="bilibili.com, b23.tv",
            parent=group,
        )

        cards = [modeCard, remoteUrlCard, apiKeyCard]
        if self._sidecar is not None:
            statusCard = AllParseStatusCard(
                self._sidecar,
                onRestart=self._triggerRestart,
                parent=group,
            )
            cards.append(statusCard)
        cards.extend([fallbackCard, excludedCard])
        group.addSettingCards(cards)

        def refreshRemoteVisibility(_value=None) -> None:
            isRemote = self.mode.value == "remote"
            remoteUrlCard.setVisible(isRemote)
            apiKeyCard.setVisible(isRemote)

        refreshRemoteVisibility()
        self.mode.valueChanged.connect(refreshRemoteVisibility)
        self.mode.valueChanged.connect(self._triggerConfigChanged)
        self.remoteUrl.valueChanged.connect(self._triggerConfigChanged)
        self.apiKey.valueChanged.connect(self._triggerConfigChanged)

        return [group]

    def _triggerConfigChanged(self, _value=None) -> None:
        if self._onConfigChanged is not None:
            self._onConfigChanged()

    def _triggerRestart(self) -> None:
        if self._onRestart is not None:
            self._onRestart()


allparseConfig = AllParseConfig()
