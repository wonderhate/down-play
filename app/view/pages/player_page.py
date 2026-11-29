from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QPoint, QSettings, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QListWidget,
    QListWidgetItem, QMenu, QPushButton, QSizePolicy, QSlider, QStackedLayout,
    QVBoxLayout, QWidget,
)

from app.config.paths import APP_DATA_DIR
from app.player.clock import PlaybackClock
from app.player.comments import DM_EXTENSIONS, Rule, bounded, number
from app.player.controls import ClickSlider, DISPLAY_KEYS, Panel, clock, settings_from_data
from app.player.layout import Settings
from app.player.media import (
    DANMAKU_FILTER, VIDEO_FILTER, commentKey, isVideo, loadComments, mediaKey, readJson,
)
from app.player.mpv import Mpv, MpvError
from app.player.overlay import Overlay
from app.player.surface import VideoSurface
from app.player.theme import BASE_STYLE, COLORS, icon_button, label, make_icon, primary

RATES = (.25, .5, .75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3)
PROGRESS_MAX = 100_000
QUEUE_TAB = 0
DISPLAY_TAB = 1
IDLE_TICK_MS = 25


class PlayerPage(QWidget):
    fullscreenRequested = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._store = QSettings(str(APP_DATA_DIR / "Player.ini"), QSettings.Format.IniFormat)
        self.settings = settings_from_data(readJson(self._store, "display", {}))
        self._commentsPool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="danmaku")
        self._commentsJob = None
        self._mediaPrefs = {}
        self._mediaPath: Path | None = None
        self._entryId = None
        self._ready = False
        self._isAtEnd = False
        self._isSeeking = False
        self._isActive = True
        self._shouldResume = False
        self._isFullscreen = False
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
        self._initWidget()
        self._initLayout()
        self._bind()
        self._refreshQueue()
        self._refreshTransport()

    def _initWidget(self):
        self.setObjectName("PlayerPage")
        self.setStyleSheet(BASE_STYLE % COLORS)
        self.setAcceptDrops(True)
        self.heading = QWidget()
        self.mediaTitle = label(self.tr("播放任务"), "title")
        self.mediaTitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.openButton = QPushButton(self.tr("打开视频"))
        self.openButton.setIcon(make_icon("folder", 16))
        self.openButton.setToolTip(self.tr("打开本地视频（Ctrl+O）"))

        self.stage = QWidget()
        self.stage.setObjectName("playerStage")
        self.stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.surface = VideoSurface(self.stage)
        self.blank = QWidget(self.stage)
        self.blank.setObjectName("blank")
        self.blankIcon = label()
        self.blankIcon.setPixmap(make_icon("screen", 54, "accent").pixmap(54, 54))
        self.blankTitle = label(self.tr("将视频拖到这里"), "emptyTitle")
        self.blankText = label(self.tr("也可以从已完成的下载直接开始播放。"), "muted")
        self.blankText.setWordWrap(True)
        self.blankText.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.side = QWidget()
        self.side.setFixedWidth(340)
        self.panel = Panel(self.settings, self.side)
        self.panel.proxy.favorite_key = commentKey
        self.panel.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.queuePage = QWidget()
        self.queuePage.setObjectName("panelPage")
        self.panel.tabs.insertTab(QUEUE_TAB, self.queuePage, self.tr("播放队列"))
        self.panel.tabs.setCurrentIndex(QUEUE_TAB)
        self.queue = QListWidget()
        self.queue.setObjectName("queue")
        self.queue.setAccessibleName(self.tr("播放队列"))
        self.queue.setAlternatingRowColors(False)
        self.queue.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queueEmpty = label(self.tr("打开视频后，视频会出现在这里。"), "hint")
        self.queueEmpty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.autoNext = QCheckBox(self.tr("自动播放下一项"))
        self.autoNext.setChecked(self._store.value("autoNext", True, type=bool))
        self.importButton = QPushButton(self.tr("导入弹幕"))
        self.sourceStatus = label(self.tr("支持 XML、ASS、JSON 和 Protobuf 弹幕"), "muted")
        self.sourceStatus.setWordWrap(True)

        self.transport = QFrame()
        self.transport.setObjectName("transport")
        self.transport.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.progress = ClickSlider(Qt.Orientation.Horizontal)
        self.progress.setAccessibleName(self.tr("播放进度"))
        self.progress.setToolTip(self.tr("播放进度，上方短柱表示弹幕密度"))
        self.progress.setMinimumHeight(22)
        self.progress.setRange(0, PROGRESS_MAX)
        self.playButton = icon_button("play", self.tr("播放 / 暂停（空格）"))
        self.previousButton = icon_button("previous", self.tr("上一项"))
        self.nextButton = icon_button("next", self.tr("下一项"))
        self.playTime = label("00:00 / —:—", "time")
        self.danmakuButton = icon_button("danmaku", self.tr("弹幕开关（D）"), checkable=True)
        self.panelButton = icon_button("panel", self.tr("弹幕设置"), checkable=True)
        self.queueButton = icon_button("queue", self.tr("播放队列"))
        self.queueButton.hide()
        self.rateButton = QPushButton("1×")
        self.rateButton.setToolTip(self.tr("播放速度"))
        self.rateButton.setAccessibleName(self.tr("播放速度"))
        self.rateButton.setMinimumWidth(49)
        self.volumeButton = icon_button("sound", self.tr("静音（M）"))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setObjectName("volume")
        self.volume.setAccessibleName(self.tr("音量"))
        self.volume.setRange(0, 100)
        self.volume.setValue(self._store.value("volume", 75, type=int))
        self.volume.setFixedWidth(63)
        self.fullButton = icon_button("full", self.tr("全屏（F）"))

    def _initLayout(self):
        headingLayout = QHBoxLayout(self.heading)
        headingLayout.setContentsMargins(0, 0, 0, 0)
        headingLayout.addWidget(self.mediaTitle, 1)
        headingLayout.addWidget(self.openButton)

        blankLayout = QVBoxLayout(self.blank)
        blankLayout.setContentsMargins(24, 24, 24, 24)
        blankLayout.addStretch()
        blankLayout.addWidget(self.blankIcon, alignment=Qt.AlignmentFlag.AlignHCenter)
        blankLayout.addSpacing(5)
        blankLayout.addWidget(self.blankTitle, alignment=Qt.AlignmentFlag.AlignHCenter)
        blankLayout.addWidget(self.blankText)
        blankLayout.addStretch()
        self.stageLayout = QStackedLayout(self.stage)
        self.stageLayout.setContentsMargins(0, 0, 0, 0)
        self.stageLayout.addWidget(self.blank)
        self.stageLayout.addWidget(self.surface)

        queueLayout = QVBoxLayout(self.queuePage)
        queueLayout.setContentsMargins(11, 10, 11, 12)
        queueLayout.setSpacing(8)
        queueLayout.addWidget(self.queue, 1)
        queueLayout.addWidget(self.queueEmpty, 1)
        queueLayout.addWidget(self.autoNext)
        queueLayout.addWidget(self.importButton)
        queueLayout.addWidget(self.sourceStatus)
        self.sideLayout = QVBoxLayout(self.side)
        self.sideLayout.setContentsMargins(0, 0, 0, 0)
        self.sideLayout.addWidget(self.panel)

        transportLayout = QVBoxLayout(self.transport)
        transportLayout.setContentsMargins(8, 3, 8, 4)
        transportLayout.setSpacing(2)
        transportLayout.addWidget(self.progress)
        row = QHBoxLayout()
        row.setSpacing(3)
        for control in (self.playButton, self.previousButton, self.nextButton, self.playTime):
            row.addWidget(control)
        row.addStretch(1)
        for control in (
            self.queueButton, self.danmakuButton, self.panelButton, self.rateButton,
            self.volumeButton, self.volume, self.fullButton,
        ):
            row.addWidget(control)
        transportLayout.addLayout(row)

        self.leftLayout = QVBoxLayout()
        self.leftLayout.setSpacing(8)
        self.leftLayout.addWidget(self.heading)
        self.leftLayout.addWidget(self.stage, 1)
        self.leftLayout.addWidget(self.transport)
        self.rootLayout = QHBoxLayout(self)
        self.rootLayout.setContentsMargins(16, 10, 16, 13)
        self.rootLayout.setSpacing(14)
        self.rootLayout.addLayout(self.leftLayout, 1)
        self.rootLayout.addWidget(self.side)

    def _bind(self):
        self.openButton.clicked.connect(self._openDialog)
        self.importButton.clicked.connect(self._importDialog)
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
        self.playButton.clicked.connect(self.togglePause)
        self.previousButton.clicked.connect(lambda: self._playAdjacent(-1))
        self.nextButton.clicked.connect(lambda: self._playAdjacent(1))
        self.danmakuButton.toggled.connect(lambda enabled: self._setSetting("enabled", enabled))
        self.panelButton.clicked.connect(lambda: self._showPanel(DISPLAY_TAB))
        self.queueButton.clicked.connect(lambda: self._showPanel(QUEUE_TAB))
        self.rateButton.clicked.connect(self._openRateMenu)
        self.volume.valueChanged.connect(self._setVolume)
        self.volumeButton.clicked.connect(self._toggleMute)
        self.fullButton.clicked.connect(self.toggleFullscreen)
        self.progress.sliderPressed.connect(self._startSeek)
        self.progress.sliderReleased.connect(self._finishSeek)
        self.progress.valueChanged.connect(self._previewSeek)
        self._tickTimer.timeout.connect(self._tick)
        self._pointerTimer.timeout.connect(self._pollPointer)
        self._idleTimer.timeout.connect(self._hideFullscreenControls)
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
            self._setStatus(self.tr("找不到可播放的视频文件。"))
            return
        self._paths = list(dict.fromkeys([*self._paths, *paths]))[-500:]
        self._saveQueue()
        self._play(paths[0])
        if comments:
            self.attachComments(tuple(comments))

    def _play(self, path: Path):
        if not path.is_file():
            self._setStatus(self.tr("视频文件已移动或删除。") + "\n" + str(path))
            return
        if self._mediaPath == path and self._ready:
            if self._isAtEnd:
                self.seek(0)
            self._mpv.set("pause", False)
            return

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
        self._paused = True
        self._duration = self._position = 0.0
        self.progress.setActivity(())
        self._setStatus(self.tr("正在查找同名弹幕…"))
        self.blankTitle.setText(self.tr("正在打开视频"))
        self.blankText.setText(path.name)
        self.stageLayout.setCurrentWidget(self.blank)
        self._refreshTitle()
        self._refreshQueueSelection()
        self._refreshTransport()
        self._startCommentsLoad()
        self._clock.reset()
        self._tickTimer.start(IDLE_TICK_MS)

        try:
            if self._mpv is None:
                windowId = int(self.surface.winId())
                self._mpv = Mpv(windowId, software=os.environ.get("DOWN_PLAY_SOFTWARE") == "1")
                self._overlay = Overlay(self._mpv, windowId)
                self._mpv.set("volume", self.volume.value())
                self._mpv.set("mute", self._muted)
            self._overlay.clear()
            self._overlay.portrait.reset()
            self._refreshOverlay()
            self._mpv.last_log = ""
            self._mpv.command("loadfile", str(path), "replace")
            self._entryId = self._mpv.get("playlist/0/id")
            self._mpv.set("pause", not self._isActive)
        except (MpvError, OSError) as error:
            self._showError(str(error))
            self._finishCommentsLoad()

    def _showError(self, detail):
        self._ready = False
        self._paused = True
        self._isSeeking = False
        if self._overlay is not None:
            self._overlay.clear()
        self.blankTitle.setText(self.tr("视频无法播放"))
        self.blankText.setText(detail)
        self.stageLayout.setCurrentWidget(self.blank)
        self._refreshTransport()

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
        self.sourceStatus.setText(text)
        self.sourceStatus.setToolTip(detail or text)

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
        if self._mpv is None:
            return
        for event, payload in self._mpv.events():
            if event == 8 and self._mediaPath is not None:
                current = self._mpv.get("path", "")
                if current and os.path.normcase(current) == os.path.normcase(str(self._mediaPath)):
                    self._ready = True
                    self._duration = max(0, number(self._mpv.get("duration")))
                    self._refreshActivity()
                    self.stageLayout.setCurrentWidget(self.surface)
                    if self._isActive:
                        self.surface.setFocus(Qt.FocusReason.OtherFocusReason)
                    position = number(self._mediaPrefs.get("position"))
                    if 0.5 < position < self._duration - 1:
                        self.seek(position)
                    self._refreshTransport()
            elif event == 7 and payload[0] == 4 and (self._entryId is None or payload[2] == self._entryId):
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
        interval = IDLE_TICK_MS
        if playing and self.settings.enabled and self.settings.opacity and self._overlay.timeline.comments:
            refresh = self.surface.screen().refreshRate()
            target = min(refresh if refresh > 1 else 60, max(60, 2 * fps * self._rate))
            interval = max(1, int(1000 / target))
        if interval != self._tickTimer.interval():
            self._tickTimer.setInterval(interval)
        time = self._clock.sample(self._position, now, self._rate, fps, playing)
        if visible and not seeking:
            self._overlay.render(self._mediaPath, time, self._rate, not playing, self.settings,
                                 self.surface.devicePixelRatioF())
        else:
            self._overlay.portrait.suspend()

        if now - self._lastUpdate >= .1:
            self._lastUpdate = now
            self._duration = max(0, number(properties.get("duration"), self._duration))
            self.rateButton.setText(f"{self._rate:g}×")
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
            self._mpv.command("seek", f"{timestamp:.3f}", "absolute+exact", required=False)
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
        if self._mpv.get("eof-reached", False):
            self.seek(0)
            self._mpv.set("pause", False)
        else:
            self._mpv.command("cycle", "pause")

    def _setVolume(self, volume):
        self._store.setValue("volume", volume)
        self._muted = False
        if self._mpv is not None:
            self._mpv.set("volume", volume)
            self._mpv.set("mute", False)
        self._refreshVolume()

    def _toggleMute(self):
        self._muted = not self._muted
        if self._mpv is not None:
            self._mpv.set("mute", self._muted)
        self._refreshVolume()

    def _refreshVolume(self):
        self.volume.setToolTip(self.tr("音量 {volume}%").format(volume=self.volume.value()))
        self.volumeButton.setIcon(make_icon("mute" if self._muted or self.volume.value() == 0 else "sound"))

    def _openRateMenu(self):
        menu = QMenu(self)
        for rate in RATES:
            action = menu.addAction(f"{rate:g}×")
            action.setCheckable(True)
            action.setChecked(self._rate == rate)
            action.triggered.connect(lambda checked=False, rate=rate: self._mpv.set("speed", rate))
        menu.ensurePolished()
        menu.exec(self.rateButton.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def _refreshTransport(self):
        self.playButton.setEnabled(self._ready)
        self.rateButton.setEnabled(self._ready)
        self.fullButton.setEnabled(self._ready or self._isFullscreen)
        self.progress.setEnabled(self._ready and self._duration > 0)
        self.importButton.setEnabled(self._mediaPath is not None)
        self.playButton.setIcon(make_icon("play" if self._paused else "pause"))
        self._refreshDanmakuButton()
        self._refreshVolume()
        self._refreshProgress()

    def _refreshProgress(self):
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
        title = self._mediaPath.name if self._mediaPath else self.tr("播放任务")
        self.mediaTitle.setToolTip(str(self._mediaPath) if self._mediaPath else "")
        self.mediaTitle.setText(self.mediaTitle.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideMiddle, max(120, self.mediaTitle.width()),
        ))

    def _refreshQueue(self):
        self.queue.clear()
        for path in self._paths:
            item = QListWidgetItem(make_icon("play", 15), path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            self.queue.addItem(item)
        self.queue.setVisible(bool(self._paths))
        self.queueEmpty.setVisible(not self._paths)
        self._refreshQueueSelection()

    def _refreshQueueSelection(self):
        index = self._paths.index(self._mediaPath) if self._mediaPath in self._paths else -1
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
        remove = menu.addAction(self.tr("从播放队列移除"))
        if menu.exec(self.queue.viewport().mapToGlobal(position)) is remove:
            self._paths.remove(path)
            self._saveQueue()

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
        with QSignalBlocker(self.panelButton):
            self.panelButton.setChecked(self.panel.isVisible() and self.panel.tabs.currentIndex() == DISPLAY_TAB)

    def _showPanel(self, tab):
        wasOpen = self.panel.isVisible() and self.panel.tabs.currentIndex() == tab
        self.panel.tabs.setCurrentIndex(tab)
        if self._isFullscreen:
            self._showFullscreenControls()
            self.panel.setVisible(not wasOpen)
            self._placeOverlays()
        self._refreshPanelButton()

    def toggleFullscreen(self):
        if self._ready or self._isFullscreen:
            self.fullscreenRequested.emit(not self._isFullscreen)

    def setFullscreen(self, enabled):
        if enabled == self._isFullscreen:
            return
        self._isFullscreen = enabled
        self.transport.setProperty("fullscreen", enabled)
        self.transport.style().unpolish(self.transport)
        self.transport.style().polish(self.transport)
        self.fullButton.setIcon(make_icon("restore" if enabled else "full"))
        self.fullButton.setToolTip(self.tr("退出全屏（Esc）") if enabled else self.tr("全屏（F）"))
        self.fullButton.setAccessibleName(self.fullButton.toolTip())
        self.queueButton.setVisible(enabled)
        self.heading.setVisible(not enabled)
        self.side.setVisible(not enabled)
        if enabled:
            self.sideLayout.removeWidget(self.panel)
            self.panel.setParent(self.stage)
            self.panel.hide()
            self.leftLayout.removeWidget(self.transport)
            self.transport.setParent(self.stage)
            self.rootLayout.setContentsMargins(0, 0, 0, 0)
            self._cursorPosition = QCursor.pos()
            self._pointerTimer.start()
            self._showFullscreenControls()
        else:
            self._idleTimer.stop()
            self._pointerTimer.stop()
            self.stage.unsetCursor()
            self.surface.unsetCursor()
            self.rootLayout.setContentsMargins(16, 10, 16, 13)
            self.leftLayout.addWidget(self.transport)
            self.sideLayout.addWidget(self.panel)
            self.panel.show()
            self.transport.show()
        self._refreshPanelButton()
        QTimer.singleShot(0, self._placeOverlays)
        if self._ready:
            self.surface.setFocus(Qt.FocusReason.OtherFocusReason)

    def _placeOverlays(self):
        if not self._isFullscreen:
            return
        width = self.stage.width()
        height = self.stage.height()
        toolbarHeight = self.transport.sizeHint().height()
        self.transport.setGeometry(0, height - toolbarHeight, width, toolbarHeight)
        self.transport.raise_()
        if self.panel.isVisible():
            panelWidth = min(390, width - 32)
            panelHeight = min(576, height - toolbarHeight - 32)
            self.panel.setGeometry(width - panelWidth - 18, height - panelHeight - toolbarHeight - 12, panelWidth, panelHeight)
            self.panel.raise_()

    def _showFullscreenControls(self):
        self.stage.unsetCursor()
        self.surface.unsetCursor()
        self.transport.show()
        self._placeOverlays()
        self._idleTimer.start()

    def _hideFullscreenControls(self):
        if self._isSeeking or QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            self._idleTimer.start()
            return
        self.panel.hide()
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
        if self._isFullscreen:
            self.toggleFullscreen()

    def setActive(self, active):
        if self._isActive == active:
            return
        self._isActive = active
        if self._mpv is not None:
            if active:
                if self._shouldResume:
                    self._mpv.set("pause", False)
                self._shouldResume = False
            else:
                self._shouldResume = not self._mpv.get("pause", True) and not self._isAtEnd
                self._mpv.set("pause", True)
                self._saveMedia()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refreshTitle()
        QTimer.singleShot(0, self._placeOverlays)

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
        self._tickTimer.stop()
        self._pointerTimer.stop()
        self._idleTimer.stop()
        self._saveMedia()
        self._store.sync()
        self._commentsPool.shutdown(wait=False, cancel_futures=True)
        if self._mpv is not None:
            self._overlay.close()
            self._mpv.close()
            self._mpv = None
            self._overlay = None
