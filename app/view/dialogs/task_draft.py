from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QTextCursor, QTextOption
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QHBoxLayout, QSizePolicy, QVBoxLayout
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    ComboBox, FluentIcon, FluentStyleSheet, FluentTitleBar,
    IndeterminateProgressBar, IndeterminateProgressRing, InfoBar, InfoBarIcon, InfoBarPosition,
    MessageBoxBase, PrimarySplitPushButton, PushButton, SubtitleLabel,
    ToolTipFilter,
)

from app.config.cfg import cfg
from app.view.cards.draft_cards import FailedDraftCard
from app.view.components.card_groups import DraftCardGroup, OptionCardGroup
from app.view.components.editors import AutoSizingEdit, addRecentFolder
from app.view.components.option_cards import OutputFolderCard, SubworkerCountCard
from app.i18n import toLocalizedError

if TYPE_CHECKING:
    from app.models.task import Task, TaskError
    from app.services.task_draft import TaskDraft


class StandaloneWrapper(FramelessDialog):

    def __init__(self, dialog: TaskDraftDialog):
        super().__init__()
        self._dialog = dialog
        self.contentLayout = QVBoxLayout(self)

        self._initWidget()
        self._initLayout()

    def _initWidget(self) -> None:
        titleBar = FluentTitleBar(self)
        self.setTitleBar(titleBar)
        self.titleBar.maxBtn.hide()
        self.titleBar.iconLabel.hide()
        self.titleBar.setDoubleClickEnabled(False)
        self.titleBar.setFixedHeight(30)
        self.setWindowTitle(self._dialog.tr("添加任务"))
        FluentStyleSheet.DIALOG.apply(self)

    def _initLayout(self) -> None:
        self.contentLayout.setContentsMargins(0, 30, 0, 0)
        self.contentLayout.setSpacing(0)

    def setContent(self, widget) -> None:
        self.contentLayout.addWidget(widget)

    def takeContent(self, widget) -> None:
        self.contentLayout.removeWidget(widget)

    def event(self, e) -> bool:
        isHandled = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:
            self._refreshHeight()
        return isHandled

    def _refreshHeight(self) -> None:
        available = self.screen().availableGeometry()
        height = min(self.contentLayout.sizeHint().height(), available.height())
        self.setFixedHeight(height)
        self.move(self.x(), min(self.y(), available.bottom() - height + 1))

    def closeEvent(self, event) -> None:
        event.ignore()
        self._dialog.reject()


class TaskDraftDialog(MessageBoxBase):
    playRequested = Signal(str, str, dict)

    def __init__(self, draft: TaskDraft, featureService, categoryService, parent=None):
        super().__init__(parent)
        self._draft = draft
        self._featureService = featureService
        self._categoryService = categoryService
        self._parseTimer = QTimer(self, singleShot=True)
        self._standaloneWrapper = StandaloneWrapper(self)
        self.destroyed.connect(self._standaloneWrapper.deleteLater)
        self._isStandalone = False
        self._isClosing = False
        self._maskPress = None
        self._shouldFillClipboard = False
        self.titleLabel = SubtitleLabel(self.tr("添加任务"), self)
        self.urlEdit = AutoSizingEdit(self)
        self.progressBar = IndeterminateProgressBar(self)
        self.progressRing = IndeterminateProgressRing(self)
        self.engineCombo = ComboBox(self)
        self.draftGroup = DraftCardGroup(self)
        self.optionGroup = OptionCardGroup(self)
        self.batchButton = PushButton(FluentIcon.COPY, self.tr("批量添加"), self)
        self.importButton = PushButton(FluentIcon.FOLDER_ADD, self.tr("导入文件"), self)
        self.headerLayout = QHBoxLayout()

        self._initWidget()
        self._initLayout()
        self._bind()

    @property
    def isActive(self) -> bool:
        return self.isVisible() or (self._isStandalone and self._standaloneWrapper.isVisible())

    def _initWidget(self) -> None:
        self.hide()
        self.widget.setFixedWidth(700)
        self.urlEdit.setPlaceholderText(
            self.tr("支持直接粘贴抖音、小红书等分享口令；添加多个链接时请每行一个")
        )
        self.urlEdit.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        self.progressBar.hide()
        self.progressRing.setFixedSize(16, 16)
        self.progressRing.setStrokeWidth(2)
        self.progressRing.hide()
        self.engineCombo.addItem(self.tr("自动（推荐）"), userData="auto")
        self.engineCombo.addItem(self.tr("原生引擎"), userData="native")
        self.engineCombo.addItem(self.tr("ALLParse"), userData="allparse")
        self.engineCombo.setCurrentIndex(0)
        self.engineCombo.setToolTip(self.tr("选择链接解析引擎"))
        self.engineCombo.installEventFilter(ToolTipFilter(self.engineCombo))
        self._fileTypes = self._featureService.fileTypes()
        self.importButton.setVisible(bool(self._fileTypes))

        self.buttonLayout.removeWidget(self.yesButton)
        self.yesButton.hide()
        self.yesButton.deleteLater()
        self.yesButton = None
        self.downloadButton = PrimarySplitPushButton(self.tr("下载"), self.buttonGroup)
        self.downloadButton.setDropIcon(FluentIcon.HISTORY)
        self.downloadButton.dropButton.setToolTip(self.tr("稍后下载"))
        self.downloadButton.dropButton.installEventFilter(ToolTipFilter(self.downloadButton.dropButton))
        self.downloadButton.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.downloadButton.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.downloadButton.hBoxLayout.setAlignment(self.downloadButton.button, Qt.AlignmentFlag(0))
        self.buttonLayout.insertWidget(0, self.downloadButton, 1, Qt.AlignmentFlag.AlignVCenter)
        self.cancelButton.setText(self.tr("取消"))

        self.optionGroup.addCard(OutputFolderCard(self.optionGroup))
        self.optionGroup.addCard(SubworkerCountCard(self.optionGroup))

    def _initLayout(self) -> None:
        self.headerLayout.addWidget(self.titleLabel)
        self.headerLayout.addSpacing(8)
        self.headerLayout.addWidget(self.progressRing)
        self.headerLayout.addStretch(1)
        self.headerLayout.addWidget(self.engineCombo)
        self.headerLayout.addWidget(self.batchButton)
        self.headerLayout.addWidget(self.importButton)
        self.viewLayout.addLayout(self.headerLayout)
        self.viewLayout.addWidget(self.urlEdit)
        self.viewLayout.addWidget(self.progressBar)
        self.viewLayout.addWidget(self.draftGroup)
        self.viewLayout.addWidget(self.optionGroup)

    def _bind(self) -> None:
        self._parseTimer.setInterval(1000)
        self._parseTimer.timeout.connect(self._onParseNeeded)
        self.urlEdit.textChanged.connect(self._parseTimer.start)

        self._draft.parsingBusyChanged.connect(self._onParsingBusyChanged, owner=self)
        self._draft.parseSucceeded.connect(self._onParseSucceeded, owner=self)
        self._draft.parseFailed.connect(self._onParseFailed, owner=self)
        self.engineCombo.currentIndexChanged.connect(self._onEngineChanged)
        self.draftGroup.refreshRequested.connect(self._draft.refreshFailed)
        self._draft.itemsChanged.connect(self._onItemsChanged, owner=self)
        self._draft.itemsCleared.connect(self._onCleared, owner=self)

        self.downloadButton.clicked.connect(self._accept)
        self.downloadButton.dropDownClicked.connect(lambda: self._accept(autoStart=False))
        self.batchButton.clicked.connect(self._onBatchClicked)
        self.importButton.clicked.connect(self._onImportClicked)
        if clipboard := getattr(QApplication.instance(), "clipboardListener", None):
            clipboard.textReady.connect(self._onClipboardTextReady)

    def showStandalone(self) -> None:
        from app.platform.desktop import raiseWindow

        if not self.isActive:
            self._isClosing = False
            self.optionGroup.reset()

        if self._isStandalone and self._standaloneWrapper.isVisible():
            raiseWindow(self._standaloneWrapper)
            self.urlEdit.setFocus()
            self.urlEdit.moveCursor(QTextCursor.MoveOperation.End)
            return

        if self.isVisible() and not self._isStandalone:
            QDialog.done(self, QDialog.DialogCode.Rejected)
            self._isClosing = False
            self._maskPress = None

        if not self._isStandalone:
            self._toStandalone()

        raiseWindow(self._standaloneWrapper)

        self.urlEdit.setFocus()
        self.urlEdit.moveCursor(QTextCursor.MoveOperation.End)
        self._requestClipboard()

    def showMask(self) -> None:
        if self.isActive:
            return
        self._isClosing = False
        self._maskPress = None
        self.optionGroup.reset()
        if self._isStandalone:
            self._toMask()

        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(0, 0, parent.width(), parent.height())
            self.windowMask.resize(self.size())
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 50))
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.urlEdit.setFocus()
        self.urlEdit.moveCursor(QTextCursor.MoveOperation.End)

        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.open()
        self._requestClipboard()

    def addUrls(self, urls: list[str]) -> None:
        if not urls:
            return
        existing = set(self._urls())
        toAdd = [stripped for u in urls if (stripped := u.strip()) and stripped not in existing]
        if not toAdd:
            return
        self.urlEdit.appendPlainText("\n".join(toAdd))
        self._parseTimer.stop()
        self._onParseNeeded()

    def addParsedTasks(self, tasks: list[Task], error: TaskError | None = None) -> None:
        if not tasks:
            return
        newUrls = self._draft.addParsedTasks(tasks)
        if newUrls:
            self.urlEdit.appendPlainText("\n".join(newUrls))
        self._parseTimer.stop()
        if error is not None:
            QTimer.singleShot(0, lambda: self._showAddError(tasks, error))

    def done(self, code: int, autoStart=True) -> None:
        if self._isClosing:
            return
        self._isClosing = True
        self._maskPress = None
        self._shouldFillClipboard = False
        if code == QDialog.DialogCode.Accepted:
            self._draft.confirm(autoStart=autoStart)
            if self._draft.urls():
                self.urlEdit.setPlainText("\n".join(self._draft.urls()))
                self._isClosing = False
                return
            addRecentFolder(str(self.optionGroup.options()["outputFolder"]))
        else:
            self._draft.clear()

        self.urlEdit.clear()
        self._parseTimer.stop()
        self.draftGroup.clear()
        self.draftGroup.updateStats(0, 0, 0)

        if self._isStandalone:
            self._standaloneWrapper.hide()
        else:
            super().done(code)

    def validate(self) -> bool:
        self._parseTimer.stop()
        self._onParseNeeded()
        return self._draft.canConfirm()

    def eventFilter(self, obj, event: QEvent):
        if obj is not self.windowMask:
            return super().eventFilter(obj, event)

        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._maskPress = event.position().toPoint()
            return True

        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            start = self._maskPress
            self._maskPress = None
            if (
                start is not None
                and (event.position().toPoint() - start).manhattanLength() < QApplication.startDragDistance()
                and not self.urlEdit.toPlainText().strip()
                and not self._draft.urls()
            ):
                self.reject()
            return True

        return super().eventFilter(obj, event)

    def _toStandalone(self) -> None:
        self._hBoxLayout.removeWidget(self.widget)
        self._standaloneWrapper.setContent(self.widget)
        self.widget.setStyleSheet("#centerWidget { border: none; border-radius: 0; }")
        self.widget.setMaximumWidth(16777215)
        self.widget.show()
        self._isStandalone = True

    def _toMask(self) -> None:
        self._standaloneWrapper.hide()
        self._standaloneWrapper.takeContent(self.widget)
        self.widget.setStyleSheet("")
        self.widget.setMaximumWidth(700)
        self._hBoxLayout.addWidget(self.widget, 1, Qt.AlignmentFlag.AlignCenter)
        self.widget.show()
        self._isStandalone = False

    def _accept(self, autoStart=True) -> None:
        if self.validate():
            self.done(QDialog.DialogCode.Accepted, autoStart=autoStart)

    def _onParsingBusyChanged(self, isBusy: bool) -> None:
        self.progressBar.setVisible(isBusy)
        self.progressRing.setVisible(isBusy)

    def _onEngineChanged(self, _index: int) -> None:
        self._draft.setBaseOptions(self._currentOptions())
        if self._urls():
            self._draft.reparseAll()

    def _currentOptions(self) -> dict:
        options = self.optionGroup.options()
        options["parseEngine"] = self.engineCombo.currentData() or "auto"
        return options

    def _onParseNeeded(self) -> None:
        self._draft.setBaseOptions(self._currentOptions())
        self._draft.setUrls(self._urls())

    def _onParseSucceeded(self, url: str, task: Task) -> None:
        card = self._featureService.draftCard(task, self.draftGroup)
        card.categoryPicked.connect(lambda cid: self._draft.setUrlCategory(url, cid))
        card.editRequested.connect(lambda u=url: self._onEditRequested(u))
        if hasattr(card, "playRequested"):
            card.playRequested.connect(self.playRequested.emit)
        self.draftGroup.addCard(url, card)
        self._refreshStats()

    def _onEditRequested(self, url: str) -> None:
        from app.view.dialogs.edit_task import DraftEditDialog

        task = self._draft.taskByUrl(url)
        if task is None:
            return
        dialog = DraftEditDialog(task, self._featureService.optionCards(task, self.window()), self.window())
        dialog.exec()
        dialog.deleteLater()

    def _onParseFailed(self, url: str, error: TaskError) -> None:
        if url not in self._urls():
            self.urlEdit.appendPlainText(url)
        reason = toLocalizedError(error)
        card = FailedDraftCard(url, reason, self.draftGroup)
        card.refreshRequested.connect(lambda: self._draft.refresh(url))
        self.draftGroup.addCard(url, card)
        self._refreshStats()
        if self.isActive:
            parent = self._standaloneWrapper if self._isStandalone else self
            InfoBar.error(
                self.tr("解析失败"),
                reason,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )

    def _showAddError(self, tasks: list[Task], error: TaskError) -> None:
        bar = InfoBar(
            icon=InfoBarIcon.ERROR,
            title=self.tr("无法添加任务"),
            content=toLocalizedError(error),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=-1,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self,
        )
        if any(task.outputFolder.is_relative_to(cfg.downloadFolder.value) for task in tasks):
            button = PushButton(self.tr("更改默认文件夹"))
            button.clicked.connect(lambda: self._onChangeDefaultFolderClicked(bar))
            bar.addWidget(button)
        bar.show()

    def _onChangeDefaultFolderClicked(self, bar: InfoBar) -> None:
        folder = QFileDialog.getExistingDirectory(self, self.tr("选择默认下载文件夹"), str(Path.home()))
        if not folder:
            return
        cfg.set(cfg.downloadFolder, folder)
        addRecentFolder(folder)
        self.optionGroup.reset()
        bar.close()

    def _onItemsChanged(self) -> None:
        self.draftGroup.setUrls([item.url for item in self._draft.items() if item.task or item.error])
        self._refreshStats()

    def _onCleared(self) -> None:
        self.draftGroup.clear()
        self.draftGroup.updateStats(0, 0, 0)

    def _refreshStats(self) -> None:
        tasks = [self._draft.taskByUrl(url) for url in self._draft.urls()]
        successCount = sum(1 for t in tasks if t is not None)
        totalSize = sum(t.fileSize for t in tasks if t is not None and t.fileSize > 0)
        self.draftGroup.updateStats(successCount, self._draft.failCount(), totalSize)

    def _urls(self) -> list[str]:
        text = self.urlEdit.toPlainText()
        if not text:
            return []
        try:
            from allparse_pack.allparse_client import extract_url
        except Exception:
            extract_url = None
        urls: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if extract_url is not None and not line.lower().startswith(("http://", "https://", "magnet:", "ed2k:", "ftp://", "ftps://", "file://")):
                extracted = extract_url(line)
                if extracted:
                    line = extracted
            if line not in urls:
                urls.append(line)
        return urls

    def _requestClipboard(self) -> None:
        clipboard = QApplication.instance().clipboardListener
        if clipboard is not None and not self.urlEdit.toPlainText().strip():
            self._shouldFillClipboard = True
            clipboard.requestText()

    def _onClipboardTextReady(self, text: str) -> None:
        shouldFill = self._shouldFillClipboard
        self._shouldFillClipboard = False
        if not shouldFill or not self.isActive or self._isClosing or self.urlEdit.toPlainText().strip():
            return
        urls = [url for line in text.splitlines()
                if (url := line.strip()) and self._featureService.match(url)]
        if urls:
            self.urlEdit.appendPlainText("\n".join(urls))

    def _onBatchClicked(self) -> None:
        from app.view.dialogs.batch_url import BatchUrlDialog
        parent = self._standaloneWrapper if self._isStandalone else self.window()
        dialog = BatchUrlDialog(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.addUrls(dialog.urls())
        dialog.deleteLater()

    def _onImportClicked(self) -> None:
        globs = [f"*{ext}" for ft in self._fileTypes for ext in ft.extensions]
        nameFilters = [self.tr("所有可导入文件 ({0})").format(" ".join(globs))]
        nameFilters += [
            f"{ft.displayName} ({' '.join(f'*{ext}' for ext in ft.extensions)})"
            for ft in self._fileTypes
        ]
        paths, _ = QFileDialog.getOpenFileNames(self, self.tr("导入文件"), "", ";;".join(nameFilters))
        if paths:
            self.addUrls([Path(p).as_uri() for p in paths])
