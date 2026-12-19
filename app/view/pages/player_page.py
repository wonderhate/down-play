from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QSettings, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout,
    QListWidgetItem, QMenu, QPushButton, QSizePolicy, QStackedLayout, QToolTip,
    QVBoxLayout, QWidget,
)

from app.config.paths import APP_DATA_DIR
from app.platform.desktop import revealInFolder
from app.player.clock import PlaybackClock
from app.player.comments import DM_EXTENSIONS, Rule, bounded, number
from app.player.controls import ClickSlider, DISPLAY_KEYS, Panel, clock, settings_from_data
from app.player.layout import Settings
from app.player.media import (
    DANMAKU_FILTER, VIDEO_FILTER, commentKey, isVideo, loadComments, mediaKey, readJson,
)
from app.player.mpv import Mpv, MpvError, startMpvWork
from app.player.overlay import Overlay
from app.player.queue_view import QueueView
from app.player.surface import VideoSurface
from app.player.theme import BASE_STYLE, ElidedLabel, checkbox, icon_button, label, make_icon, primary

RATES = (.25, .5, .75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3)
PROGRESS_MAX = 100_000
QUEUE_TAB = 0
DISPLAY_TAB = 1
IDLE_TICK_MS = 25
OPEN_TIMEOUT = 15


class PlayerPage(QWidget):
    fullscreenRequested = Signal(bool)
    returnRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._store = QSettings(str(APP_DATA_DIR / "Player.ini"), QSettings.Format.IniFormat)
        self.settings = settings_from_data(readJson(self._store, "display", {}))
        self._commentsPool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="danmaku")
        self._commentsJob = None
        self._mediaPrefs = {}
        self._mediaPath: Path | None = None
        self._mediaUrl: str = ""
        self._mediaTitle: str = ""
        self._mediaHeaders: dict[str, str] = {}
        self._entryId = None
        self._startedEntryId = None
        self._loadRequest = 0
        self._openDeadline = 0.0
        self._restorePosition = False
        self._openJob = None
        self._shutdownJob = None
        self._ready = False
        self._isAtEnd = False
        self._isSeeking = False
        self._isActive = True
        self._userPaused = False
        self._isFullscreen = False
        self._isSideOpen = self._store.value("sideOpen", True, type=bool)
        self._cursorPosition = QPoint()
        self._customFiles: tuple[Path, ...] = ()
        self._comments = []
        storedQueue = readJson(self._store, "queue", [])
        self._paths = [Path(record) for record in storedQueue if isinstance(record, str)][:500]
        self._duration = 0.0
        self._position = 0.0
        self._lastUpdate = 0.0
        self._lastListTime = -1.0
        self._lastMaskStatus = ""
        self._paused = True
        self._rate = 1.0
        self._muted = False
        self._mpv: Mpv | None = None
        self._overlay: Overlay | None = None
        self._clock = PlaybackClock()
        self._tickTimer = QTimer(self, interval=IDLE_TICK_MS, timerType=Qt.TimerType.PreciseTimer)
        self._pointerTimer = QTimer(self, interval=50)
        self._idleTimer = QTimer(self, interval=3000, singleShot=True)
        self._idleTimer.setTimerType(Qt.TimerType.PreciseTimer)
        self._volumeTimer = QTimer(self, interval=300, singleShot=True)
        self._initWidget()
        self._initLayout()
        self._bind()
        self._refreshQueue()
        self._refreshTransport()
        self._refreshSide()

    def _initWidget(self):
        self.setObjectName("PlayerPage")
        self.setStyleSheet(BASE_STYLE)
        self.setAcceptDrops(True)

        self.titleStart = QWidget(self)
        self.titleEnd = QWidget(self)
        self.backButton = QPushButton(self.tr("返回下载"))
        self.backButton.setIcon(make_icon("back", 16))
        self.backButton.setToolTip(self.tr("返回下载任务"))
        self.previousButton = icon_button("chevron-left", self.tr("上一个视频"))
        self.nextButton = icon_button("chevron-right", self.tr("下一个视频"))
        self.openButton = QPushButton(self.tr("打开视频"))
        self.openButton.setIcon(make_icon("folder", 16))
        self.openButton.setToolTip(self.tr("打开本地视频（Ctrl+O）"))
        self.openButton.setProperty("plain", True)
        self.sideButton = icon_button("panel", self.tr("切换右侧栏"), checkable=True)
        self.moreButton = icon_button("more", self.tr("播放菜单"))

        self.stage = QWidget()
        self.stage.setObjectName("playerStage")
        self.stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.surface = VideoSurface(self.stage)
        self.blank = QWidget(self.stage)
        self.blank.setObjectName("blank")
        self.blankIcon = label()
        self.blankIcon.setPixmap(make_icon("screen", 38, "muted").pixmap(38, 38))
        self.blankTitle = label(self.tr("播放本地视频"), "emptyTitle")
        self.blankText = label(self.tr("将视频拖到这里，或从已完成的下载打开。"), "muted")
        self.blankText.setWordWrap(True)
        self.blankText.setMaximumWidth(385)
        self.blankText.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.blankText.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.blankOpenButton = primary(self.tr("打开视频"))
        self.blankOpenButton.setAccessibleName(self.tr("打开本地视频文件"))
        self.sideGrip = icon_button("chevron-right", self.tr("切换右侧栏"))
        self.sideGrip.setObjectName("sideGrip")
        self.sideGrip.setParent(self.stage)
        self.sideGrip.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.sideGrip.setFixedSize(23, 49)
        self.sideGrip.setIconSize(QSize(16, 16))

        self.side = QWidget()
        self.side.setFixedWidth(312)
        self.panel = Panel(self.settings, self.side)
        self.panel.proxy.favorite_key = commentKey
        self.panel.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.queuePage = QWidget()
        self.queuePage.setObjectName("panelPage")
        self.panel.tabs.insertTab(QUEUE_TAB, self.queuePage, self.tr("播放队列"))
        self.panel.tabs.setCurrentIndex(QUEUE_TAB)
        self.queueHeader = QWidget()
        self.mediaTitle = ElidedLabel("title", wrap=True)
        self.mediaDetails = label("", "muted")
        self.sourceStatus = ElidedLabel("muted")
        self.importButton = QPushButton(self.tr("导入弹幕"))
        self.importButton.setIcon(make_icon("import", 15))
        self.importButton.setProperty("plain", True)
        self.revealButton = QPushButton(self.tr("文件位置"))
        self.revealButton.setIcon(make_icon("folder", 15))
        self.revealButton.setProperty("plain", True)
        self.queue = QueueView()
        self.queue.setAccessibleName(self.tr("播放队列"))
        self.queue.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queueEmpty = label(self.tr("还没有视频"), "muted")
        self.queueEmpty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.queueCount = label("", "muted")
        self.autoNext = checkbox(self.tr("自动播放下一项"))
        self.autoNext.setChecked(self._store.value("autoNext", True, type=bool))

        self.transport = QFrame()
        self.transport.setObjectName("transport")
        self.transport.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.progress = ClickSlider(Qt.Orientation.Horizontal, timeline=True)
        self.progress.setAccessibleName(self.tr("播放进度"))
        self.progress.setToolTip(self.tr("播放进度，上方曲线表示弹幕密度"))
        self.progress.setFixedHeight(24)
        self.progress.setRange(0, PROGRESS_MAX)
        self.playButton = icon_button("play", self.tr("播放 / 暂停（空格）"))
        self.playTime = label("00:00 / —:—", "time")
        self.danmakuButton = icon_button("danmaku", self.tr("弹幕开关（D）"), checkable=True)
        self.panelButton = icon_button("adjust", self.tr("弹幕设置"), checkable=True)
        self.queueButton = icon_button("queue", self.tr("播放队列"))
        self.queueButton.hide()
        self.rateButton = QPushButton(self.tr("倍速"))
        self.rateButton.setToolTip(self.tr("播放速度"))
        self.rateButton.setAccessibleName(self.tr("播放速度"))
        self.rateButton.setProperty("plain", True)
        self.rateButton.setFixedSize(46, 34)
        self.volumeButton = icon_button("sound", self.tr("静音（M）"))
        self.volumeFlyout = QFrame(self.stage)
        self.volumeFlyout.setObjectName("volumeFlyout")
        self.volumeFlyout.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.volumeFlyout.setFixedSize(148, 38)
        self.volumeFlyout.hide()
        self.volume = ClickSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName(self.tr("音量"))
        self.volume.setRange(0, 100)
        self.volume.setValue(self._store.value("volume", 75, type=int))
        self.volumeReading = label("", "time")
        self.volumeReading.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.volumeReading.setFixedWidth(34)
        self.fullButton = icon_button("full", self.tr("全屏（F）"))

    def _initLayout(self):
        titleStartLayout = QHBoxLayout(self.titleStart)
        titleStartLayout.setContentsMargins(11, 0, 0, 0)
        titleStartLayout.setSpacing(2)
        titleStartLayout.addWidget(self.backButton)
        titleStartLayout.addSpacing(5)
        titleStartLayout.addWidget(self.previousButton)
        titleStartLayout.addWidget(self.nextButton)
        titleEndLayout = QHBoxLayout(self.titleEnd)
        titleEndLayout.setContentsMargins(0, 0, 9, 0)
        titleEndLayout.setSpacing(2)
        titleEndLayout.addWidget(self.openButton)
        titleEndLayout.addWidget(self.sideButton)
        titleEndLayout.addWidget(self.moreButton)

        blankLayout = QVBoxLayout(self.blank)
        blankLayout.setContentsMargins(24, 24, 24, 24)
        blankLayout.setSpacing(0)
        blankLayout.addStretch()
        blankLayout.addWidget(self.blankIcon, alignment=Qt.AlignmentFlag.AlignHCenter)
        blankLayout.addSpacing(15)
        blankLayout.addWidget(self.blankTitle, alignment=Qt.AlignmentFlag.AlignHCenter)
        blankLayout.addSpacing(7)
        blankLine = QHBoxLayout()
        blankLine.addStretch(1)
        blankLine.addWidget(self.blankText, 3)
        blankLine.addStretch(1)
        blankLayout.addLayout(blankLine)
        blankLayout.addSpacing(19)
        blankLayout.addWidget(self.blankOpenButton, alignment=Qt.AlignmentFlag.AlignHCenter)
        blankLayout.addStretch()
        self.stageLayout = QStackedLayout(self.stage)
        self.stageLayout.setContentsMargins(0, 0, 0, 0)
        self.stageLayout.addWidget(self.blank)
        self.stageLayout.addWidget(self.surface)

        headerLayout = QVBoxLayout(self.queueHeader)
        headerLayout.setContentsMargins(6, 5, 6, 7)
        headerLayout.setSpacing(5)
        headerLayout.addWidget(self.mediaTitle)
        headerLayout.addWidget(self.mediaDetails)
        headerLayout.addWidget(self.sourceStatus)
        headerActions = QHBoxLayout()
        headerActions.setSpacing(8)
        headerActions.addWidget(self.importButton)
        headerActions.addWidget(self.revealButton)
        headerActions.addStretch()
        headerLayout.addLayout(headerActions)
        self.queueHeader.hide()
        self.queueDivider = QFrame()
        self.queueDivider.setProperty("role", "divider")
        self.queueDivider.setFixedHeight(1)
        self.queueDivider.hide()
        queueLayout = QVBoxLayout(self.queuePage)
        queueLayout.setContentsMargins(9, 11, 9, 9)
        queueLayout.setSpacing(8)
        queueLayout.addWidget(self.queueHeader)
        queueLayout.addWidget(self.queueDivider)
        queueLayout.addWidget(self.queue, 1)
        queueLayout.addWidget(self.queueEmpty, 1)
        footerLine = QFrame()
        footerLine.setProperty("role", "divider")
        footerLine.setFixedHeight(1)
        queueLayout.addWidget(footerLine)
        footer = QHBoxLayout()
        footer.setContentsMargins(5, 0, 5, 0)
        footer.addWidget(self.queueCount, 1)
        footer.addWidget(self.autoNext)
        queueLayout.addLayout(footer)
        self.sideLayout = QVBoxLayout(self.side)
        self.sideLayout.setContentsMargins(0, 0, 0, 0)
        self.sideLayout.addWidget(self.panel)

        transportLayout = QVBoxLayout(self.transport)
        transportLayout.setContentsMargins(9, 0, 9, 4)
        transportLayout.setSpacing(0)
        transportLayout.addWidget(self.progress)
        row = QHBoxLayout()
        row.setSpacing(2)
        row.addWidget(self.playButton)
        row.addSpacing(4)
        row.addWidget(self.playTime)
        row.addStretch(1)
        row.addWidget(self.danmakuButton)
        row.addWidget(self.panelButton)
        row.addStretch(1)
        for control in (self.queueButton, self.rateButton, self.volumeButton, self.fullButton):
            row.addWidget(control)
        transportLayout.addLayout(row)

        volumeLayout = QHBoxLayout(self.volumeFlyout)
        volumeLayout.setContentsMargins(5, 4, 10, 4)
        volumeLayout.setSpacing(1)
        volumeLayout.addWidget(self.volume, 1)
        volumeLayout.addWidget(self.volumeReading)

        self.leftLayout = QVBoxLayout()
        self.leftLayout.setSpacing(0)
        self.leftLayout.addWidget(self.stage, 1)
        self.leftLayout.addWidget(self.transport)
        self.rootLayout = QHBoxLayout(self)
        self.rootLayout.setContentsMargins(0, 0, 0, 0)
        self.rootLayout.setSpacing(0)
        self.rootLayout.addLayout(self.leftLayout, 1)
        self.rootLayout.addWidget(self.side)

    def _bind(self):
        self.backButton.clicked.connect(self.returnRequested)
        self.openButton.clicked.connect(self._openDialog)
        self.blankOpenButton.clicked.connect(self._openDialog)
        self.sideButton.clicked.connect(self._toggleSide)
        self.sideGrip.clicked.connect(self._toggleSide)
        self.moreButton.clicked.connect(self._openPlayerMenu)
        self.importButton.clicked.connect(self._importDialog)
        self.revealButton.clicked.connect(self._revealMedia)
        self.queue.itemActivated.connect(self._playItem)
        self.queue.itemClicked.connect(self._playItem)
        self.queue.customContextMenuRequested.connect(self._openQueueMenu)
        self.autoNext.toggled.connect(lambda enabled: self._store.setValue("autoNext", enabled))
        self.panel.changed.connect(self._setSetting)
        self.panel.seek.connect(lambda timestamp: self.seek(timestamp + self.settings.offset))
        self.panel.comment_menu.connect(self._openCommentMenu)
        self.panel.date_box.currentIndexChanged.connect(self._refreshOverlay)
        self.panel.tabs.currentChanged.connect(self._refreshPanelButton)
        self.surface.clicked.connect(self.togglePause)
        self.surface.doubleClicked.connect(self.toggleFullscreen)
        self.surface.menuRequested.connect(self._openSurfaceMenu)
        self.surface.wheelMoved.connect(lambda steps: self.volume.setValue(self.volume.value() + steps * 5))
        self.surface.visibilityChanged.connect(self._placeOverlays)
        self.playButton.clicked.connect(self.togglePause)
        self.previousButton.clicked.connect(lambda: self._playAdjacent(-1))
        self.nextButton.clicked.connect(lambda: self._playAdjacent(1))
        self.danmakuButton.toggled.connect(lambda enabled: self._setSetting("enabled", enabled))
        self.panelButton.clicked.connect(lambda: self._showPanel(DISPLAY_TAB))
        self.queueButton.clicked.connect(lambda: self._showPanel(QUEUE_TAB))
        self.rateButton.clicked.connect(self._openRateMenu)
        self.volume.valueChanged.connect(self._setVolume)
        self.volume.sliderReleased.connect(self._scheduleVolumeHide)
        self.volumeButton.clicked.connect(self._toggleMute)
        self.volumeButton.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.volumeButton.customContextMenuRequested.connect(self._focusVolume)
        for widget in (self.stage, self.volumeButton, self.volumeFlyout, self.volume):
            widget.installEventFilter(self)
        self.fullButton.clicked.connect(self.toggleFullscreen)
        self.progress.sliderPressed.connect(self._startSeek)
        self.progress.sliderReleased.connect(self._finishSeek)
        self.progress.valueChanged.connect(self._previewSeek)
        self._tickTimer.timeout.connect(self._tick)
        self._pointerTimer.timeout.connect(self._pollPointer)
        self._idleTimer.timeout.connect(self._hideFullscreenControls)
        self._volumeTimer.timeout.connect(self._hideVolume)
        focusOrder = (
            self.backButton, self.previousButton, self.nextButton, self.openButton, self.sideButton,
            self.moreButton, self.blankOpenButton, self.surface, self.progress, self.playButton,
            self.danmakuButton, self.panelButton, self.queueButton, self.rateButton,
            self.volumeButton, self.fullButton, self.panel.tabs.tabBar(),
            self.importButton, self.revealButton, self.queue, self.autoNext,
        )
        for before, after in zip(focusOrder, focusOrder[1:]):
            QWidget.setTabOrder(before, after)
        app = QApplication.instance()
        app.aboutToQuit.connect(self.shutdown)
        shortcut = QShortcut(QKeySequence("Ctrl+O"), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self._openDialog)
        escape = QShortcut(QKeySequence("Escape"), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self._onEscape)
        for key, action in (
            ("Space", self.togglePause), ("F", self.toggleFullscreen), ("M", self._toggleMute),
            ("D", self.danmakuButton.click), ("Left", lambda: self.seek(self._position - 5)),
            ("Right", lambda: self.seek(self._position + 5)),
            ("Up", lambda: self.volume.setValue(self.volume.value() + 5)),
            ("Down", lambda: self.volume.setValue(self.volume.value() - 5)),
            ("V", self._focusVolume),
        ):
            shortcut = QShortcut(QKeySequence(key), self.surface)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(action)

    def _openDialog(self):
        folder = str(self._mediaPath.parent) if self._mediaPath else ""
        files, _ = QFileDialog.getOpenFileNames(self, self.tr("打开视频"), folder, VIDEO_FILTER)
        if files:
            self.openPaths(files)

    def _importDialog(self):
        if self._mediaPath is None:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self, self.tr("导入弹幕"), str(self._mediaPath.parent), DANMAKU_FILTER,
        )
        if files:
            self.attachComments(tuple(Path(path) for path in files))

    def openPaths(self, paths, comments=()):
        paths = list(dict.fromkeys(Path(path).resolve() for path in paths))
        paths = [path for path in paths if isVideo(path) and path.is_file()]
        if not paths:
            self._showFileStatus(self.tr("找不到可播放的视频文件。"))
            return
        self._paths = list(dict.fromkeys([*self._paths, *paths]))[-500:]
        self._saveQueue()
        self._play(paths[0])
        if comments:
            self.attachComments(tuple(comments))

    def openUrl(self, url: str, title: str = "", headers: dict[str, str] | None = None):
        url = (url or "").strip()
        if not url:
            self._showFileStatus(self.tr("无效的视频流地址。"))
            return
        self._saveMedia()
        self._mediaPath = None
        self._mediaUrl = url
        self._mediaTitle = (title or "").strip() or url
        self._mediaHeaders = dict(headers or {})
        self._mediaPrefs = {}
        self._customFiles = ()
        self._comments = []
        self.panel.set_comments([])
        self._ready = self._isAtEnd = self._isSeeking = False
        self._loadRequest = 0
        self._entryId = None
        self._openDeadline = monotonic() + max(OPEN_TIMEOUT, 20.0)
        self._restorePosition = False
        self._userPaused = False
        self._paused = True
        self._duration = self._position = 0.0
        self.progress.setActivity(())
        self._setStatus(self.tr("在线视频直链播放"))
        self.blankTitle.setText(self.tr("正在打开在线视频"))
        self.blankText.setText(self._mediaTitle)
        self.blankText.setToolTip(url)
        self.stageLayout.setCurrentWidget(self.blank)
        self._refreshTitle()
        self._refreshQueueSelection()
        self._refreshTransport()
        self._clock.reset()
        self._tickTimer.start(IDLE_TICK_MS)

        if self._mpv is not None:
            self._requestLoad()
        elif self._openJob is None:
            self._openJob = startMpvWork(
                Mpv, int(self.surface.winId()), software=os.environ.get("DOWN_PLAY_SOFTWARE") == "1",
            )

    def _play(self, path: Path):
        if not path.is_file():
            self._showFileStatus(self.tr("视频文件已移动或删除。"))
            return
        self._mediaUrl = ""
        self._mediaTitle = ""
        self._mediaHeaders = {}
        if self._mediaPath == path and self._ready:
            if self._isAtEnd:
                self.seek(0)
            self._userPaused = False
            self._mpv.setAsync("pause", not self._isActive)
            return

        self.queue.invalidatePreview(path)

        self._saveMedia()
        self._mediaPath = path
        self._mediaPrefs = readJson(self._store, "media/" + mediaKey(path), {})
        self.settings.offset = bounded(number(self._mediaPrefs.get("offset")), -120, 120)
        self.panel.favorites = set(self._mediaPrefs.get("favorites", []))
        self.panel.refresh(self.settings)
        self._customFiles = tuple(
            candidate for name in self._mediaPrefs.get("files", [])
            if (candidate := Path(name)).is_file()
        )
        self._comments = []
        self.panel.set_comments([])
        self._ready = self._isAtEnd = self._isSeeking = False
        self._loadRequest = 0
        self._entryId = None
        self._openDeadline = monotonic() + OPEN_TIMEOUT
        self._restorePosition = False
        self._userPaused = False
        self._paused = True
        self._duration = self._position = 0.0
        self.progress.setActivity(())
        self._setStatus(self.tr("正在查找同名弹幕…"))
        self.blankTitle.setText(self.tr("正在打开视频"))
        self.blankText.setText(path.name)
        self.blankText.setToolTip("")
        self.stageLayout.setCurrentWidget(self.blank)
        self._refreshTitle()
        self._refreshQueueSelection()
        self._refreshTransport()
        self._startCommentsLoad()
        self._clock.reset()
        self._tickTimer.start(IDLE_TICK_MS)

        if self._mpv is not None:
            self._requestLoad()
        elif self._openJob is None:
            self._openJob = startMpvWork(
                Mpv, int(self.surface.winId()), software=os.environ.get("DOWN_PLAY_SOFTWARE") == "1",
            )

    def _finishPlayerOpen(self):
        if self._openJob is None or not self._openJob.done():
            return
        job, self._openJob = self._openJob, None
        try:
            self._mpv = job.result()
            self._overlay = Overlay(self._mpv, int(self.surface.winId()))
            self._mpv.setAsync("volume", self.volume.value())
            self._mpv.setAsync("mute", self._muted)
            if self._openDeadline:
                self._requestLoad()
        except (MpvError, OSError) as error:
            self._showError(str(error))

    def _requestLoad(self):
        try:
            self._overlay.clear()
            self._overlay.portrait.reset()
            self._refreshOverlay()
            self._mpv.last_log = ""
            if self._mediaUrl:
                ua = ""
                referer = ""
                extra: list[str] = []
                for k, v in self._mediaHeaders.items():
                    lk = k.lower()
                    if lk == "user-agent":
                        ua = v
                    elif lk == "referer":
                        referer = v
                    elif v:
                        extra.append(f"{k}: {v}")
                self._mpv.set("user-agent", ua, required=False)
                self._mpv.set("referrer", referer, required=False)
                self._mpv.set("http-header-fields", ",".join(extra), required=False)
                target = self._mediaUrl
            else:
                self._mpv.set("user-agent", "", required=False)
                self._mpv.set("referrer", "", required=False)
                self._mpv.set("http-header-fields", "", required=False)
                target = str(self._mediaPath)
            self._loadRequest = self._mpv.loadAsync(target)
            self._mpv.setAsync("pause", not self._isActive)
        except MpvError as error:
            self._showError(str(error))

    def _showError(self, detail):
        self._ready = False
        self._loadRequest = 0
        self._openDeadline = 0.0
        self._paused = True
        self._isSeeking = False
        if self._overlay is not None:
            self._overlay.clear()
        self.blankTitle.setText(self.tr("视频无法播放"))
        self.blankText.setText(detail)
        self.blankText.setToolTip(detail)
        self.stageLayout.setCurrentWidget(self.blank)
        self._refreshTransport()

    def _showFileStatus(self, text):
        if self.stageLayout.currentWidget() is self.blank:
            self.blankText.setText(text)
        else:
            QToolTip.showText(self.stage.mapToGlobal(QPoint(16, 16)), text, self.stage)

    def _saveMedia(self):
        if self._mediaPath is None:
            return
        self._mediaPrefs.update(
            position=0.0 if self._isAtEnd else (self._position if self._ready else self._mediaPrefs.get("position", 0)),
            offset=self.settings.offset, favorites=sorted(self.panel.favorites),
            files=[str(path) for path in self._customFiles],
        )
        self._store.setValue("media/" + mediaKey(self._mediaPath), json.dumps(self._mediaPrefs, ensure_ascii=False))

    def attachComments(self, paths):
        if self._mediaPath is None:
            return
        self._customFiles = tuple(dict.fromkeys(Path(path).resolve() for path in paths))
        self._saveMedia()
        self._setStatus(self.tr("正在导入弹幕…"))
        self._startCommentsLoad()

    def _startCommentsLoad(self):
        if self._commentsJob is not None:
            self._commentsJob.cancel()
        self._commentsJob = self._commentsPool.submit(loadComments, self._mediaPath, self._customFiles)

    def _finishCommentsLoad(self):
        if self._commentsJob is None or not self._commentsJob.done():
            return
        result = self._commentsJob.result()
        self._commentsJob = None
        self._comments = result.comments
        self.panel.set_comments(result.comments)
        self._refreshOverlay()
        self._refreshActivity()
        if result.files:
            status = self.tr("{count:,} 条弹幕").format(count=len(result.comments))
            status += " · " + "、".join(path.name for path in result.files)
            if result.skipped:
                status += self.tr(" · 跳过 {count} 条").format(count=result.skipped)
        elif result.errors:
            status = result.errors[0]
        else:
            status = self.tr("未找到同名弹幕，可手动导入。")
        self._setStatus(status, "\n".join(result.errors))

    def _setStatus(self, text, detail=""):
        self.sourceStatus.setCaption(text, detail)

    def _refreshOverlay(self):
        if self._overlay is None:
            return
        date = self.panel.date_box.currentData()
        if date:
            comments = [comment for comment, day in zip(self._comments, self.panel.model.dates) if date == day]
        else:
            comments = self._comments
        self._overlay.replace(comments)

    def _refreshActivity(self):
        if not self._duration or not self._comments:
            self.progress.setActivity(())
            return
        counts = [0] * 60
        for comment in self._comments:
            if 0 <= comment.time < self._duration:
                index = min(len(counts) - 1, int(comment.time / self._duration * len(counts)))
                counts[index] += 1
        peak = max(counts)
        self.progress.setActivity(tuple(count / peak for count in counts) if peak else ())

    def _tick(self):
        self._finishCommentsLoad()
        self._finishPlayerOpen()
        if self._openDeadline and monotonic() > self._openDeadline:
            if self._mpv is not None:
                self._mpv.commandAsync("stop", required=False)
            self._showError(self.tr("打开视频超时。可重试或选择其他视频。"))
        if self._mpv is None:
            return
        for event, payload in self._mpv.events():
            if event == 5 and payload[0] == self._loadRequest:
                _, status, result = payload
                if status < 0:
                    self._showError(self._mpv.errorText(status))
                else:
                    self._entryId = result["playlist_entry_id"]
            elif event == 6:
                self._startedEntryId = payload
            elif event == 8 and self._openDeadline and self._entryId is not None and self._startedEntryId == self._entryId:
                self._ready = True
                self._openDeadline = 0.0
                self._restorePosition = True
                self.stageLayout.setCurrentWidget(self.surface)
                if self._isActive:
                    self.surface.setFocus(Qt.FocusReason.OtherFocusReason)
                self._refreshTransport()
            elif event == 7 and payload[0] == 4 and self._loadRequest and payload[2] == self._entryId:
                self._showError(self._mpv.last_log or payload[1])
            elif event in (17, 21):
                self._overlay.invalidate()
            elif event == 20:
                self._clock.reset()
                self._overlay.portrait.reset()
                self._overlay.clear()

        if not self._ready:
            return
        properties = self._mpv.properties
        duration = max(0, number(properties.get("duration"), self._duration))
        if duration != self._duration:
            self._duration = duration
            self._refreshMediaDetails()
            self._refreshActivity()
            self.progress.setEnabled(duration > 0)
        if self._restorePosition and duration > 0:
            self._restorePosition = False
            position = number(self._mediaPrefs.get("position"))
            if 0.5 < position < duration - 1:
                self.seek(position)
        self._position = max(0, number(properties.get("time-pos"), self._position))
        self._rate = number(properties.get("speed"), 1)
        ended = bool(properties.get("eof-reached"))
        if ended and not self._isAtEnd:
            self._isAtEnd = True
            self._saveMedia()
            if self._isActive and self.autoNext.isChecked() and self._playAdjacent(1):
                return
        self._isAtEnd = ended
        paused = bool(properties.get("pause")) or ended
        if self._paused != paused:
            self._paused = paused
            self.playButton.setIcon(make_icon("play" if paused else "pause"))

        now = monotonic()
        seeking = bool(properties.get("seeking"))
        visible = self._isActive and self.isVisible() and not self.window().isMinimized()
        playing = visible and not (paused or seeking or properties.get("paused-for-cache"))
        fps = max(number(properties.get("estimated-vf-fps")), number(properties.get("container-fps")))
        interval = IDLE_TICK_MS if visible else 100
        if playing and self.settings.enabled and self.settings.opacity and self._overlay.timeline.comments:
            refresh = self.surface.screen().refreshRate()
            target = min(refresh if refresh > 1 else 60, max(60, 2 * fps * self._rate))
            interval = max(1, int(1000 / target))
        if interval != self._tickTimer.interval():
            self._tickTimer.setInterval(interval)
        time = self._clock.sample(self._position, now, self._rate, fps, playing)
        if visible and not seeking and self._mediaPath is not None:
            self._overlay.render(self._mediaPath, time, self._rate, not playing, self.settings,
                                 self.surface.devicePixelRatioF())
        else:
            self._overlay.portrait.suspend()

        if now - self._lastUpdate >= .1:
            self._lastUpdate = now
            speed = self.tr("倍速") if self._rate == 1 else f"{self._rate:g}×"
            if self.rateButton.text() != speed:
                self.rateButton.setText(speed)
            if not self._isSeeking:
                self._refreshProgress()
            if abs(self._position - self._lastListTime) >= .4:
                self._lastListTime = self._position
                self.panel.follow_playback(self._position - self.settings.offset)
            self._refreshPortraitStatus()

    def _refreshPortraitStatus(self):
        text = ""
        if self.settings.portrait:
            portrait = self._overlay.portrait
            if portrait.error:
                text = self.tr("人像识别失败") + " · " + portrait.error
            elif portrait.ready:
                text = self.tr("人像防挡已启用")
            elif self._comments:
                text = self.tr("正在识别画面中的人像…")
            else:
                text = self.tr("载入弹幕后开始识别人像。")
        if text != self._lastMaskStatus:
            self._lastMaskStatus = text
            self.panel.portrait_status.setText(text)
            self.panel.portrait_status.setVisible(bool(text))

    def _setSetting(self, key, value):
        if key == "reset_display":
            defaults = Settings()
            for name in DISPLAY_KEYS:
                setattr(self.settings, name, getattr(defaults, name))
            self.panel.refresh(self.settings)
        else:
            setattr(self.settings, "rules" if key == "rules_enabled" else key, value)
        if key == "rules":
            self.panel.refresh_rules()
        if key in {"rules", "rules_enabled", "quality", "hidden_types"}:
            self.panel.filter_list()
        if key == "subtitle_safe":
            self.panel.controls["safe_percent"].setEnabled(value)
        if key in {"enabled", "reset_display"}:
            self._refreshDanmakuButton()
        if key == "offset":
            self._saveMedia()
        else:
            record = asdict(self.settings)
            record.pop("offset")
            self._store.setValue("display", json.dumps(record, ensure_ascii=False))
        if self._overlay is not None:
            if key in {"portrait", "reset_display"}:
                self._overlay.portrait.reset()
            self._overlay.invalidate()

    def seek(self, seconds):
        if self._ready and self._duration > 0:
            timestamp = bounded(seconds, 0, self._duration)
            self._mpv.commandAsync("seek", f"{timestamp:.3f}", "absolute+exact", required=False)
            self._isAtEnd = False
            self._lastListTime = -1
            self._overlay.invalidate()

    def _startSeek(self):
        self._isSeeking = True

    def _finishSeek(self):
        self._isSeeking = False
        self.seek(self.progress.value() / PROGRESS_MAX * self._duration)
        if self._isFullscreen:
            self._showFullscreenControls()

    def _previewSeek(self, value):
        seconds = value / PROGRESS_MAX * self._duration
        self.playTime.setText(f"{clock(seconds)} / {clock(self._duration or None)}")
        if not self._isSeeking:
            self.seek(seconds)

    def togglePause(self):
        if not self._ready:
            return
        if self._isAtEnd:
            self.seek(0)
            self._userPaused = False
        else:
            self._userPaused = not self._userPaused
        self._mpv.setAsync("pause", self._userPaused)

    def _setVolume(self, volume):
        self._store.setValue("volume", volume)
        self._muted = False
        if self._mpv is not None:
            self._mpv.setAsync("volume", volume)
            self._mpv.setAsync("mute", False)
        self._refreshVolume()

    def _toggleMute(self):
        self._muted = not self._muted
        if self._mpv is not None:
            self._mpv.setAsync("mute", self._muted)
        self._refreshVolume()

    def _refreshVolume(self):
        self.volumeReading.setText(f"{self.volume.value()}%")
        self.volume.setToolTip(self.tr("音量 {volume}%").format(volume=self.volume.value()))
        description = self.tr("取消静音") if self._muted else self.tr("静音")
        self.volumeButton.setAccessibleName(description)
        self.volumeButton.setToolTip(self.tr("{action}（M），右键调整音量").format(action=description))
        self.volumeButton.setIcon(make_icon("mute" if self._muted or self.volume.value() == 0 else "sound"))

    def _openVolume(self):
        if self._isFullscreen and not self.transport.isVisible():
            self._showFullscreenControls()
        if self._isFullscreen:
            self._idleTimer.start()
        self._placeVolume()
        self._volumeTimer.stop()
        self.volumeFlyout.show()
        self.volumeFlyout.raise_()

    def _focusVolume(self):
        self._openVolume()
        self.volume.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _placeVolume(self):
        bottom = self.transport.mapToGlobal(QPoint(self.volumeButton.geometry().center().x(), 0))
        anchor = self.stage.mapFromGlobal(bottom)
        width = self.volumeFlyout.width()
        self.volumeFlyout.move(
            bounded(anchor.x() - width // 2, 4, max(4, self.stage.width() - width - 4)),
            max(4, anchor.y() - self.volumeFlyout.height()),
        )

    def _hideVolume(self):
        if not self.volume.isSliderDown() and not self.volume.hasFocus():
            self.volumeFlyout.hide()

    def _scheduleVolumeHide(self):
        if not self.volumeFlyout.underMouse():
            self._volumeTimer.start()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.stage and kind == QEvent.Type.Resize:
            QTimer.singleShot(0, self._placeOverlays)
        elif watched is self.volumeButton and kind == QEvent.Type.Enter:
            self._openVolume()
        elif watched is self.volumeFlyout and kind == QEvent.Type.Enter:
            self._volumeTimer.stop()
        elif watched in (self.volumeButton, self.volumeFlyout) and kind == QEvent.Type.Leave:
            self._volumeTimer.start()
        elif watched is self.volume and kind == QEvent.Type.FocusOut:
            self._volumeTimer.start()
        return super().eventFilter(watched, event)

    def _openRateMenu(self):
        menu = QMenu(self)
        for rate in RATES:
            action = menu.addAction(f"{rate:g}×")
            action.setCheckable(True)
            action.setChecked(self._rate == rate)
            action.triggered.connect(lambda checked=False, rate=rate: self._mpv.setAsync("speed", rate))
        menu.ensurePolished()
        menu.exec(self.rateButton.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def _refreshTransport(self):
        self.playButton.setEnabled(self._ready)
        self.rateButton.setEnabled(self._ready)
        self.fullButton.setEnabled(self._ready or self._isFullscreen)
        self.progress.setEnabled(self._ready and self._duration > 0)
        self.importButton.setEnabled(self._mediaPath is not None)
        self.revealButton.setEnabled(self._mediaPath is not None and self._mediaPath.is_file())
        self.playButton.setIcon(make_icon("play" if self._paused else "pause"))
        self._refreshDanmakuButton()
        self._refreshVolume()
        self._refreshProgress()

    def _refreshProgress(self):
        self.progress.duration = self._duration
        with QSignalBlocker(self.progress):
            self.progress.setValue(round(PROGRESS_MAX * self._position / self._duration) if self._duration else 0)
        self.playTime.setText(f"{clock(self._position)} / {clock(self._duration or None)}")

    def _refreshDanmakuButton(self):
        with QSignalBlocker(self.danmakuButton):
            self.danmakuButton.setChecked(self.settings.enabled)
        self.danmakuButton.setIcon(make_icon(
            "danmaku" if self.settings.enabled else "danmaku-off",
            color="accent" if self.settings.enabled else "text",
        ))

    def _refreshTitle(self):
        hasMedia = self._mediaPath is not None or bool(self._mediaUrl)
        self.queueHeader.setVisible(hasMedia)
        self.queueDivider.setVisible(hasMedia)
        if self._mediaPath is not None:
            self.mediaTitle.setCaption(self._mediaPath.name, str(self._mediaPath))
            self._refreshMediaDetails()
        elif self._mediaUrl:
            self.mediaTitle.setCaption(self._mediaTitle or self._mediaUrl, self._mediaUrl)
            self._refreshMediaDetails()

    def _refreshMediaDetails(self):
        if self._mediaPath is not None:
            parts = [self._mediaPath.suffix.lstrip(".").upper()]
        else:
            parts = ["STREAM"]
        if self._duration:
            parts.append(clock(self._duration))
        self.mediaDetails.setText("    ".join(parts))

    def _revealMedia(self):
        if self._mediaPath is not None and self._mediaPath.is_file():
            revealInFolder(self._mediaPath)

    def _refreshQueue(self):
        self.queue.clear()
        for path in self._paths:
            item = QListWidgetItem(path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            self.queue.addItem(item)
        hasQueue = bool(self._paths)
        self.queue.setVisible(hasQueue)
        self.queueEmpty.setVisible(not hasQueue)
        self.queueCount.setText(self.tr("{count} 个视频").format(count=len(self._paths)))
        self._refreshQueueSelection()
        self.queue.refreshPreviews()

    def _refreshQueueSelection(self):
        index = self._paths.index(self._mediaPath) if self._mediaPath in self._paths else -1
        self.queue.setPlaying(self._mediaPath)
        self.queue.setCurrentRow(index)
        self.previousButton.setEnabled(index > 0)
        self.nextButton.setEnabled(0 <= index < len(self._paths) - 1)

    def _saveQueue(self):
        self._store.setValue("queue", json.dumps([str(path) for path in self._paths], ensure_ascii=False))
        self._refreshQueue()

    def _playItem(self, item):
        self._play(Path(item.data(Qt.ItemDataRole.UserRole)))

    def _playAdjacent(self, step):
        if self._mediaPath not in self._paths:
            return False
        index = self._paths.index(self._mediaPath) + step
        while 0 <= index < len(self._paths):
            if self._paths[index].is_file():
                self._play(self._paths[index])
                return True
            index += step
        return False

    def _openQueueMenu(self, position):
        item = self.queue.itemAt(position)
        if item is None:
            return
        path = Path(item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self)
        menu.addAction(self.tr("播放"), lambda: self._play(path))
        reveal = menu.addAction(self.tr("文件位置"), lambda: revealInFolder(path))
        reveal.setEnabled(path.is_file())
        remove = menu.addAction(self.tr("从播放队列移除"))
        if menu.exec(self.queue.viewport().mapToGlobal(position)) is remove:
            self._paths.remove(path)
            self._saveQueue()

    def _openPlayerMenu(self):
        menu = QMenu(self)
        menu.addAction(self.tr("打开视频…"), self._openDialog)
        importAction = menu.addAction(self.tr("导入弹幕…"), self._importDialog)
        importAction.setEnabled(self._mediaPath is not None)
        menu.addSeparator()
        menu.addAction(self.tr("弹幕设置"), lambda: self._showPanel(DISPLAY_TAB))
        menu.addAction(self.tr("收起右侧栏") if self._isSideOpen else self.tr("展开右侧栏"), self._toggleSide)
        menu.exec(self.moreButton.mapToGlobal(self.moreButton.rect().bottomLeft()))

    def _openSurfaceMenu(self, position, globalPosition):
        comment = self._overlay.hit(position, self.surface) if self._overlay is not None else None
        if comment is not None:
            self._openCommentMenu(comment, globalPosition)
            return
        menu = QMenu(self)
        menu.addAction(self.tr("播放 / 暂停"), self.togglePause)
        menu.addAction(self.tr("导入弹幕"), self._importDialog)
        menu.addAction(self.tr("弹幕设置"), lambda: self._showPanel(DISPLAY_TAB))
        menu.addAction(self.tr("退出全屏") if self._isFullscreen else self.tr("全屏"), self.toggleFullscreen)
        menu.exec(globalPosition)

    def _openCommentMenu(self, comment, position):
        menu = QMenu(self)
        menu.addAction(self.tr("跳到这条弹幕"), lambda: self.seek(comment.time + self.settings.offset))
        menu.addAction(self.tr("复制弹幕"), lambda: QApplication.clipboard().setText(comment.text))
        key = commentKey(comment)
        caption = self.tr("取消收藏") if key in self.panel.favorites else self.tr("收藏弹幕")
        menu.addAction(caption, lambda: self._toggleFavorite(key))
        menu.addAction(self.tr("屏蔽这条内容"), lambda: self._blockComment("exact", comment.text))
        if comment.sender:
            menu.addAction(self.tr("屏蔽该发送者"), lambda: self._blockComment("sender", comment.sender))
        menu.exec(position)

    def _toggleFavorite(self, key):
        self.panel.favorites.symmetric_difference_update({key})
        self.panel.filter_list()
        self._saveMedia()

    def _blockComment(self, kind, value):
        rule = Rule(kind, value.strip()[:256])
        if rule not in self.settings.rules:
            self._setSetting("rules", [*self.settings.rules, rule])

    def _refreshPanelButton(self):
        isOpen = self.panel.isVisible() and self.panel.tabs.currentIndex() == DISPLAY_TAB
        self.panelButton.setChecked(isOpen)
        self.panelButton.setIcon(make_icon("adjust", color="accent" if isOpen else "text"))

    def _toggleSide(self):
        self._isSideOpen = not self._isSideOpen
        self._store.setValue("sideOpen", self._isSideOpen)
        self._refreshSide()

    def _refreshSide(self):
        self.side.setVisible(self._isSideOpen and not self._isFullscreen)
        self.sideGrip.setVisible(not self._isFullscreen)
        self.sideButton.setChecked(self._isSideOpen)
        self.sideButton.setIcon(make_icon("panel", color="accent" if self._isSideOpen else "text"))
        description = self.tr("收起右侧栏") if self._isSideOpen else self.tr("展开右侧栏")
        self.sideButton.setToolTip(description)
        self.sideButton.setAccessibleName(description)
        self.sideGrip.setIcon(make_icon("chevron-right" if self._isSideOpen else "chevron-left", 16))
        self.sideGrip.setAccessibleName(description + self.tr("（视频区）"))
        self.sideGrip.setToolTip(description)
        self._refreshPanelButton()
        self._placeOverlays()

    def _showPanel(self, tab):
        wasOpen = self.panel.isVisible() and self.panel.tabs.currentIndex() == tab
        self.panel.tabs.setCurrentIndex(tab)
        if self._isFullscreen:
            self._showFullscreenControls()
            self.panel.setVisible(not wasOpen)
            self._placeOverlays()
        elif not self._isSideOpen:
            self._toggleSide()
        self._refreshPanelButton()

    def toggleFullscreen(self):
        if self._ready or self._isFullscreen:
            self.fullscreenRequested.emit(not self._isFullscreen)

    def setFullscreen(self, enabled):
        if enabled == self._isFullscreen:
            return
        self._isFullscreen = enabled
        self.volumeFlyout.hide()
        self.fullButton.setIcon(make_icon("restore" if enabled else "full"))
        self.fullButton.setToolTip(self.tr("退出全屏（Esc）") if enabled else self.tr("全屏（F）"))
        self.fullButton.setAccessibleName(self.fullButton.toolTip())
        self.queueButton.setVisible(enabled)
        self.panel.setProperty("flyout", enabled)
        self.panel.style().unpolish(self.panel)
        self.panel.style().polish(self.panel)
        if enabled:
            self.sideLayout.removeWidget(self.panel)
            self.panel.setParent(self.stage)
            self.panel.hide()
            self.leftLayout.removeWidget(self.transport)
            self.transport.setParent(self.stage)
            self._cursorPosition = QCursor.pos()
            self._pointerTimer.start()
            self._showFullscreenControls()
        else:
            self._idleTimer.stop()
            self._pointerTimer.stop()
            self.stage.unsetCursor()
            self.surface.unsetCursor()
            self.leftLayout.addWidget(self.transport)
            self.sideLayout.addWidget(self.panel)
            self.panel.show()
            self.transport.show()
        self._refreshSide()
        QTimer.singleShot(0, self._placeOverlays)
        if self._ready:
            self.surface.setFocus(Qt.FocusReason.OtherFocusReason)

    def _placeOverlays(self):
        width = self.stage.width()
        height = self.stage.height()
        if self._isFullscreen:
            toolbarHeight = self.transport.sizeHint().height()
            self.transport.setGeometry(0, height - toolbarHeight, width, toolbarHeight)
            self.transport.raise_()
            if self.panel.isVisible():
                panelWidth = min(360, width - 32)
                panelHeight = min(560, height - toolbarHeight - 24)
                self.panel.setGeometry(width - panelWidth - 12, height - panelHeight - toolbarHeight - 10,
                                       panelWidth, panelHeight)
                self.panel.raise_()
        else:
            self.sideGrip.move(width - self.sideGrip.width(), (height - self.sideGrip.height()) // 2)
            self.sideGrip.raise_()
        if self.volumeFlyout.isVisible():
            self._placeVolume()
            self.volumeFlyout.raise_()

    def _showFullscreenControls(self):
        self.stage.unsetCursor()
        self.surface.unsetCursor()
        self.transport.show()
        self._placeOverlays()
        self._idleTimer.start()

    def _hideFullscreenControls(self):
        if (self._isSeeking or self.volume.isSliderDown() or QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            self._idleTimer.start()
            return
        self.panel.hide()
        self.volumeFlyout.hide()
        self.transport.hide()
        self._refreshPanelButton()
        self.stage.setCursor(Qt.CursorShape.BlankCursor)
        self.surface.setCursor(Qt.CursorShape.BlankCursor)
        if self._ready:
            self.surface.setFocus(Qt.FocusReason.OtherFocusReason)

    def _pollPointer(self):
        position = QCursor.pos()
        if position != self._cursorPosition:
            self._cursorPosition = position
            self._showFullscreenControls()

    def _onEscape(self):
        if self.volumeFlyout.isVisible() and self.volume.hasFocus():
            self.volumeFlyout.hide()
            self.volumeButton.setFocus(Qt.FocusReason.ShortcutFocusReason)
        elif self._isFullscreen:
            self.toggleFullscreen()

    def setActive(self, active):
        if self._isActive == active:
            return
        self._isActive = active
        if active:
            QTimer.singleShot(0, self._refreshPanelButton)
        else:
            self.volumeFlyout.hide()
        if self._mpv is not None:
            self._mpv.setAsync("pause", not active or self._userPaused or self._isAtEnd)
            if not active:
                self._saveMedia()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._isFullscreen:
            self.side.setFixedWidth(bounded(round(self.width() * .225), 300, 380))

    def _dropPaths(self, event):
        return [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]

    def dragEnterEvent(self, event):
        paths = self._dropPaths(event)
        if any(isVideo(path) for path in paths) or (
            self._mediaPath is not None and any(path.suffix.lower() in DM_EXTENSIONS for path in paths)
        ):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = self._dropPaths(event)
        videos = [path for path in paths if isVideo(path)]
        comments = [path for path in paths if path.suffix.lower() in DM_EXTENSIONS]
        if videos:
            self.openPaths(videos, comments)
        elif comments and self._mediaPath is not None:
            self.attachComments(comments)
        else:
            event.ignore()
            return
        event.acceptProposedAction()

    def shutdown(self):
        if self._shutdownJob is not None:
            return self._shutdownJob
        self._tickTimer.stop()
        self._pointerTimer.stop()
        self._idleTimer.stop()
        self._volumeTimer.stop()
        self.queue.shutdown()
        self._saveMedia()
        self._store.sync()
        self._commentsPool.shutdown(wait=False, cancel_futures=True)
        if self._overlay is not None:
            self._overlay.detach()
        if self._mpv is not None or self._openJob is not None:
            self._shutdownJob = startMpvWork(closePlayback, self._mpv, self._openJob, self._overlay)
            self._mpv = self._openJob = self._overlay = None
        return self._shutdownJob


def closePlayback(mpv, openJob, overlay):
    try:
        if openJob is not None and not openJob.cancel():
            mpv = openJob.result()
        if mpv is not None:
            mpv.close()
    finally:
        if overlay is not None:
            overlay.close()
