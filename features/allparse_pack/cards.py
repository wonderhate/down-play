from __future__ import annotations

from PySide6.QtCore import Signal
from qfluentwidgets import FluentIcon, ToolTipFilter, TransparentToolButton

from app.format import toReadableSize
from app.view.cards.draft_cards import MultiFileDraftCard
from app.view.cards.task_cards import MultiFileTaskCard
from app.view.dialogs.file_select import FileSelectDialog

from .task import AllParseTask

PLATFORM_LABELS = {
    "douyin": "抖音",
    "xhs": "小红书",
    "kuaishou": "快手",
    "weibo": "微博",
    "twitter": "X / Twitter",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "bilibili": "Bilibili",
    "youtube": "YouTube",
}


class AllParseDraftCard(MultiFileDraftCard):
    fileSelectDialog = FileSelectDialog
    playRequested = Signal(str, str, dict)

    def _initWidget(self) -> None:
        super()._initWidget()
        self._playButton = None
        if isinstance(self._task, AllParseTask) and self._task.isPlayableVideo:
            self._playButton = TransparentToolButton(FluentIcon.PLAY, self)
            self._playButton.setFixedSize(28, 28)
            self._playButton.setToolTip(self.tr("立即播放 (mpv)"))
            self._playButton.installEventFilter(ToolTipFilter(self._playButton))
        self._refreshSummary()

    def _initLayout(self) -> None:
        super()._initLayout()
        if self._playButton is not None:
            self.layout().addWidget(self._playButton)

    def _bind(self) -> None:
        super()._bind()
        if self._playButton is not None:
            self._playButton.clicked.connect(self._onPlayClicked)

    def _onPlayClicked(self) -> None:
        if not isinstance(self._task, AllParseTask):
            return
        url, headers = self._task.bestPlayTarget()
        if url:
            self.playRequested.emit(url, self._task.name, headers)

    def _refreshSummary(self) -> None:
        if not isinstance(self._task, AllParseTask):
            super()._refreshSummary()
            return

        platform_name = PLATFORM_LABELS.get(self._task.platform, self._task.platform or "ALLParse")
        if self._task.files and len(self._task.files) > 1:
            selected = sum(1 for f in self._task.files if f.selected)
            parts = [platform_name, f"{selected}/{len(self._task.files)} 项"]
            if self._task.fileSize > 0:
                parts.append(toReadableSize(self._task.fileSize))
            self.sizeLabel.setText(" · ".join(parts))
            return

        kind_label = {"video": "视频", "image": "图片", "audio": "音频"}.get(self._task.mediaKind, "媒体")
        parts = [platform_name, kind_label]
        if self._task.fileSize > 0:
            parts.append(toReadableSize(self._task.fileSize))
        self.sizeLabel.setText(" · ".join(parts))


class AllParseTaskCard(MultiFileTaskCard):
    pass
