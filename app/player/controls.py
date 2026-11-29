from bisect import bisect_left
from dataclasses import asdict, fields
from datetime import datetime, timezone
import json
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel, QEvent, QModelIndex, QPointF, QRectF, QSignalBlocker, QSortFilterProxyModel, Qt, Signal,
)
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QDoubleSpinBox, QFileDialog,
    QFrame, QHBoxLayout, QHeaderView, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QPushButton, QScrollArea, QSlider, QSpinBox, QStyle, QTabWidget, QTableView, QToolButton, QToolTip,
    QVBoxLayout, QWidget,
)
import regex

from .comments import Filter, Rule, TYPE_LABELS, bounded, compile_rule, normalized
from .layout import Settings
from .theme import COLORS, PlayerComboBox, checkbox, label


SLIDERS = {
    "opacity": ("不透明度", 0, 100, "%"),
    "size": ("弹幕字号", 40, 180, "%"),
    "speed": ("滚动速度", 40, 200, "%"),
    "vertical": ("区域下移", 0, 75, "%"),
    "quality": ("智能屏蔽强度", 0, 10, ""),
}
SPINS = {
    "lanes": ("每类轨道上限", 0, 40, "", "自动"),
    "gap": ("轨道间距", 0, 40, " px", ""),
    "density": ("同屏条数上限", 0, 300, " 条", "自动"),
    "safe_percent": ("底部保留区", 5, 45, "%", ""),
}
BOOLEAN = {
    "subtitle_safe": "保留底部画面", "portrait": "智能防挡人像", "merge": "合并同屏重复弹幕",
    "sync_size": "字号跟随画面缩放", "sync_speed": "弹幕速度跟随播放倍速", "bold": "粗体",
}
EDGES = [("描边", "outline"), ("重墨", "heavy"), ("斜投影", "shadow"), ("无", "none")]
DENSITY_MODES = [("正常", "normal"), ("较多", "more"), ("重叠", "overlap")]
FONTS = [
    ("微软雅黑 UI", "Microsoft YaHei UI"), ("微软雅黑", "Microsoft YaHei"),
    ("微软雅黑 Light", "Microsoft YaHei Light"), ("黑体", "SimHei"),
    ("宋体", "SimSun"), ("新宋体", "NSimSun"), ("仿宋", "FangSong"),
    ("Noto Sans", "Noto Sans"), ("Noto Sans CJK SC", "Noto Sans CJK SC"),
    ("Segoe UI", "Segoe UI"), ("Arial", "Arial"),
]
RULE_LABELS = {"keyword": "关键词", "exact": "完整内容", "regex": "正则", "sender": "发送者"}
DISPLAY_KEYS = ({*SLIDERS, *SPINS, *BOOLEAN, "area", "density_mode", "edge", "font"} - {"quality"})


def settings_from_data(data):
    result = Settings()
    if not isinstance(data, dict):
        return result
    for item in fields(result):
        value = data.get(item.name)
        current = getattr(result, item.name)
        if isinstance(current, bool) and isinstance(value, bool):
            setattr(result, item.name, value)
        elif item.name in SLIDERS | SPINS and isinstance(value, int) and not isinstance(value, bool):
            _, low, high, *_ = (SLIDERS | SPINS)[item.name]
            setattr(result, item.name, bounded(value, low, high))
    area = data.get("area")
    if isinstance(area, int) and area in {0, 25, 50, 75, 100}:
        result.area = area or 100
    if data.get("density_mode") in [value for _, value in DENSITY_MODES]:
        result.density_mode = data["density_mode"]
    elif area == 0:
        result.density_mode = "overlap"
    if data.get("font") in [family for _, family in FONTS]:
        result.font = data["font"]
    if data.get("edge") in [value for _, value in EDGES]:
        result.edge = data["edge"]
    if isinstance(data.get("hidden_types"), list):
        result.hidden_types = [kind for kind in data["hidden_types"] if isinstance(kind, str) and kind in {*TYPE_LABELS, "color", "special"}]
    result.rules = parse_rules(data.get("rules"))
    return result


def parse_rules(records):
    rules = []
    if not isinstance(records, list):
        return rules
    for record in records[:500]:
        if not isinstance(record, dict):
            continue
        kind, value = record.get("kind"), record.get("value")
        if isinstance(kind, str) and kind in RULE_LABELS and isinstance(value, str) and value.strip():
            rules.append(Rule(kind, value.strip()[:256], record.get("enabled") is not False))
    return rules


def clock(seconds, precise=False):
    if seconds is None:
        return "—:—"
    value = max(0, round(seconds * 1000))
    hours, remainder = divmod(value // 1000, 3600)
    minutes, remainder = divmod(remainder, 60)
    base = f"{hours}:{minutes:02d}:{remainder:02d}" if hours else f"{minutes:02d}:{remainder:02d}"
    return f"{base}.{value % 1000 // 100}" if precise else base


def sent_date(comment):
    if not 1 <= comment.date <= 253402300799:
        return ""
    try:
        return datetime.fromtimestamp(comment.date, timezone.utc).astimezone().strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return ""


class ClickSlider(QSlider):
    inset = 8

    def __init__(self, orientation, parent=None, *, timeline=False):
        super().__init__(orientation, parent)
        self._activity = ()
        self._isTimeline = timeline
        self._isHovered = False
        self.duration = 0.0

    def setActivity(self, values):
        self._activity = values
        self.update()

    def value_at(self, position):
        span = max(1, self.width() - 2 * self.inset)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), round(position) - self.inset, span)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        center = self.height() - 6 if self._isTimeline else self.height() / 2
        span = max(1, self.width() - 2 * self.inset)
        if self._activity:
            step = span / len(self._activity)
            base = center - 1.5
            shape = QPainterPath(QPointF(self.inset, base))
            for index, intensity in enumerate(self._activity):
                point = QPointF(self.inset + (index + .5) * step, base - (center - 6) * intensity)
                previous = shape.currentPosition()
                midpoint = (previous.x() + point.x()) / 2
                shape.cubicTo(midpoint, previous.y(), midpoint, point.y(), point.x(), point.y())
            shape.lineTo(self.inset + span, base)
            shape.closeSubpath()
            painter.fillPath(shape, QColor(COLORS["divider"]))
        value_span = self.maximum() - self.minimum()
        fill = span * (self.sliderPosition() - self.minimum()) / max(1, value_span)
        accent = QColor(COLORS["accent" if self.isEnabled() else "faint"])
        hasHandle = self.isEnabled() and (
            not self._isTimeline or self._isHovered or self.hasFocus() or self.isSliderDown()
        )
        radius = 2 if hasHandle else 1.5
        painter.setBrush(QColor(COLORS["track" if self.isEnabled() else "divider"]))
        painter.drawRoundedRect(QRectF(self.inset, center - radius, span, 2 * radius), radius, radius)
        painter.setBrush(accent)
        if fill > 0:
            painter.drawRoundedRect(QRectF(self.inset, center - radius, fill, 2 * radius), radius, radius)
        if hasHandle:
            if self.hasFocus():
                painter.setPen(QPen(QColor(COLORS["text"]), 1.25))
            painter.drawEllipse(QPointF(self.inset + fill, center), 5, 5)
        painter.end()

    def enterEvent(self, event):
        self._isHovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._isHovered = False
        self.update()
        super().leaveEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self._isTimeline and self.duration:
            value = self.value_at(event.pos().x()) / self.maximum()
            QToolTip.showText(event.globalPos(), clock(value * self.duration), self)
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.setSliderDown(True)
            self.setValue(self.value_at(event.position().x()))
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.setValue(self.value_at(event.position().x()))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            event.accept()
            self.setSliderDown(False)
        else:
            super().mouseReleaseEvent(event)


class CommentTable(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.comments = []
        self.times = []
        self.dates = []
        self.keys = []

    def replace(self, comments):
        self.beginResetModel()
        self.comments = comments
        self.times = [comment.time for comment in comments]
        self.dates = [sent_date(comment) for comment in comments]
        self.keys = [normalized(comment.text) for comment in comments]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.comments)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self, index, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return ("时间", "内容", "类型")[index]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        item = self.comments[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return (clock(item.time, True), item.text.replace("\n", " "), TYPE_LABELS[item.kind])[column]
        if role == Qt.ItemDataRole.UserRole:
            return (item.time, self.keys[row], TYPE_LABELS[item.kind])[column]
        if role == Qt.ItemDataRole.ToolTipRole:
            parts = [item.text]
            if self.dates[row]:
                parts.append(self.dates[row])
            if item.sender:
                parts.append(f"发送者 {item.sender}")
            if item.weight is not None:
                parts.append(f"权重 {item.weight}")
            return "\n".join(parts)
        return None


class CommentFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.query = ""
        self.date = ""
        self.blocking = None
        self.favorites = None
        self.favorite_key = None
        self.setSortRole(Qt.ItemDataRole.UserRole)

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        comment = model.comments[row]
        return (
            (not self.query or self.query in model.keys[row] or self.query in normalized(comment.sender))
            and (not self.date or self.date == model.dates[row])
            and (self.favorites is None or self.favorite_key(comment) in self.favorites)
            and (not self.blocking or self.blocking.allows(comment))
        )


class Panel(QFrame):
    changed = Signal(str, object)
    seek = Signal(float)
    comment_menu = Signal(object, object)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.controls = {}
        self.filter_buttons = {}
        self.favorites = set()
        self.setObjectName("panel")
        self.setMinimumWidth(300)
        app_layout = QVBoxLayout(self)
        app_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.addTab(self.display_page(), "弹幕设置")
        self.tabs.addTab(self.filter_page(), "屏蔽")
        self.tabs.addTab(self.list_page(), "弹幕列表")
        app_layout.addWidget(self.tabs)
        self.refresh(settings)

    def scroll_page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("panelPage")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        scroll.setWidget(body)
        return scroll, layout

    def slider(self, key):
        title, minimum, maximum, suffix = SLIDERS[key]
        widget = QWidget()
        col = QVBoxLayout(widget)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        row = QHBoxLayout()
        caption, reading = label(title), label("", "value")
        row.addWidget(caption, 1)
        row.addWidget(reading)
        slider = ClickSlider(Qt.Orientation.Horizontal)
        slider.setMinimumHeight(21)
        slider.setRange(minimum, maximum)
        slider.setPageStep(5 if maximum > 10 else 1)
        slider.setAccessibleName(title)
        caption.setBuddy(slider)
        slider.valueChanged.connect(lambda value: self.adjust_slider(key, value, suffix, reading))
        self.controls[key] = (slider, reading)
        col.addLayout(row)
        col.addWidget(slider)
        return widget

    def adjust_slider(self, key, value, suffix, reading):
        reading.setText("关闭" if key == "quality" and value == 0 else f"{value}{suffix}")
        self.changed.emit(key, value)

    def choice(self, key, title, choices):
        row = QHBoxLayout()
        caption = label(title)
        row.addWidget(caption, 1)
        box = PlayerComboBox()
        for text, value in choices:
            box.addItem(text, value)
        box.setAccessibleName(title)
        box.setFixedWidth(112)
        box.currentIndexChanged.connect(lambda: self.changed.emit(key, box.currentData()))
        caption.setBuddy(box)
        self.controls[key] = box
        row.addWidget(box)
        return row

    def spin(self, key):
        row = QHBoxLayout()
        title, minimum, maximum, suffix, zero = SPINS[key]
        caption = label(title)
        row.addWidget(caption, 1)
        widget = QSpinBox()
        widget.setRange(minimum, maximum)
        widget.setSuffix(suffix)
        if zero:
            widget.setSpecialValueText(zero)
        widget.setFixedWidth(112)
        widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        widget.setAccessibleName(title)
        caption.setBuddy(widget)
        widget.valueChanged.connect(lambda value: self.changed.emit(key, value))
        self.controls[key] = widget
        row.addWidget(widget)
        return row

    def check(self, key):
        widget = checkbox(BOOLEAN[key])
        widget.toggled.connect(lambda value: self.changed.emit(key, value))
        self.controls[key] = widget
        return widget

    def display_page(self):
        page, layout = self.scroll_page()
        layout.addWidget(label("显示区域", "section"))
        button_row = QHBoxLayout()
        button_row.setSpacing(4)
        self.area = QButtonGroup(page)
        for text, identifier in (("1/4 屏", 25), ("半屏", 50), ("3/4 屏", 75), ("全画面", 100)):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.setToolTip({
                25: "使用画面四分之一高度", 50: "使用画面一半高度", 75: "使用画面四分之三高度",
                100: "使用全部可用区域",
            }[identifier])
            self.area.addButton(button, identifier)
            button_row.addWidget(button, 1)
        self.area.idClicked.connect(self.set_area)
        layout.addLayout(button_row)
        for key in ("opacity", "size", "speed"):
            layout.addWidget(self.slider(key))
        layout.addWidget(label("轨道与避让", "section"))
        layout.addLayout(self.choice("density_mode", "弹幕密度", DENSITY_MODES))
        self.controls["density_mode"].setToolTip("正常：留出阅读间隔。较多：缩短间隔。重叠：繁忙时允许弹幕重叠。")
        for key in ("lanes", "gap", "density"):
            layout.addLayout(self.spin(key))
        layout.addWidget(self.slider("vertical"))
        self.controls["vertical"][0].setToolTip("上下移动 1/4、半屏和 3/4 屏的弹幕区域")
        layout.addWidget(self.check("subtitle_safe"))
        layout.addLayout(self.spin("safe_percent"))
        layout.addWidget(self.check("portrait"))
        self.portrait_status = label("", "hint")
        self.portrait_status.setWordWrap(True)
        self.portrait_status.hide()
        layout.addWidget(self.portrait_status)
        layout.addWidget(self.check("merge"))

        collapse = QToolButton()
        collapse.setText("字体与同步")
        collapse.setCheckable(True)
        collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        collapse.setArrowType(Qt.ArrowType.RightArrow)
        detail = QWidget()
        sub_layout = QVBoxLayout(detail)
        sub_layout.setContentsMargins(0, 0, 0, 0)
        sub_layout.setSpacing(7)
        installed = frozenset(QFontDatabase.families())
        sub_layout.addLayout(self.choice("font", "字体", [
            (title, family) for title, family in FONTS
            if family in installed or family in {self.settings.font, Settings().font}
        ]))
        sub_layout.addLayout(self.choice("edge", "轮廓", EDGES))
        for key in ("bold", "sync_size", "sync_speed"):
            sub_layout.addWidget(self.check(key))
        detail.hide()
        collapse.toggled.connect(detail.setVisible)
        collapse.toggled.connect(lambda enabled: collapse.setArrowType(Qt.ArrowType.DownArrow if enabled else Qt.ArrowType.RightArrow))
        layout.addWidget(collapse)
        layout.addWidget(detail)
        row = QHBoxLayout()
        time_label = label("弹幕时间偏移")
        row.addWidget(time_label, 1)
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-120, 120)
        self.offset.setSingleStep(.25)
        self.offset.setDecimals(2)
        self.offset.setSuffix(" s")
        self.offset.setFixedWidth(112)
        self.offset.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.offset.setToolTip("正数使弹幕延后，负数使弹幕提前")
        self.offset.setAccessibleName("弹幕时间偏移")
        time_label.setBuddy(self.offset)
        self.offset.valueChanged.connect(lambda value: self.changed.emit("offset", value))
        row.addWidget(self.offset)
        layout.addLayout(row)
        reset = QPushButton("恢复显示默认值")
        reset.clicked.connect(lambda: self.changed.emit("reset_display", None))
        layout.addWidget(reset)
        layout.addStretch(1)
        return page

    def filter_page(self):
        page, layout = self.scroll_page()
        layout.addWidget(label("按类型屏蔽", "section"))
        for batch in (
            ("scroll", "reverse", "top", "bottom"), ("color", "special", "advanced", "bas"),
        ):
            row = QHBoxLayout()
            row.setSpacing(4)
            for kind in batch:
                text = {"color": "彩色", "special": "全部特效"}.get(kind, TYPE_LABELS.get(kind))
                button = QPushButton(text)
                button.setCheckable(True)
                button.setToolTip(f"屏蔽{text}弹幕")
                button.toggled.connect(self.update_hidden)
                self.filter_buttons[kind] = button
                row.addWidget(button, 1)
            layout.addLayout(row)
        layout.addWidget(self.slider("quality"))
        self.quality_source = label("有原始权重时按权重筛选，其余使用本地规则。", "hint")
        self.quality_source.setWordWrap(True)
        layout.addWidget(self.quality_source)
        layout.addWidget(label("自定义规则", "section"))
        row = QHBoxLayout()
        self.rule_kind = PlayerComboBox()
        for kind, title in RULE_LABELS.items():
            self.rule_kind.addItem(title, kind)
        self.rule_kind.setAccessibleName("规则类型")
        self.rule_text = QLineEdit()
        self.rule_text.setPlaceholderText("输入屏蔽规则")
        self.rule_text.setAccessibleName("规则内容")
        self.rule_text.setMaxLength(256)
        self.rule_text.returnPressed.connect(self.add_rule)
        add = QPushButton("添加")
        add.clicked.connect(self.add_rule)
        row.addWidget(self.rule_kind)
        row.addWidget(self.rule_text, 1)
        row.addWidget(add)
        layout.addLayout(row)
        self.rule_status = label("", "warning")
        self.rule_status.setWordWrap(True)
        self.rule_status.hide()
        layout.addWidget(self.rule_status)
        self.rules = QListWidget()
        self.rules.setMinimumHeight(135)
        self.rules.setMaximumHeight(220)
        self.rules.setAccessibleName("屏蔽规则列表")
        self.rules.itemChanged.connect(self.rule_check)
        layout.addWidget(self.rules)
        footer = QHBoxLayout()
        self.remove_rule_button = QPushButton("删除选中")
        self.remove_rule_button.setEnabled(False)
        self.rules.currentItemChanged.connect(lambda current, previous: self.remove_rule_button.setEnabled(current is not None))
        self.remove_rule_button.clicked.connect(self.remove_rule)
        rule_files = QToolButton()
        rule_files.setText("规则文件")
        rule_files.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(rule_files)
        menu.addAction("导入规则文件…", self.import_rules)
        menu.addAction("导出规则文件…", self.export_rules)
        rule_files.setMenu(menu)
        footer.addWidget(self.remove_rule_button)
        footer.addStretch(1)
        footer.addWidget(rule_files)
        layout.addLayout(footer)
        layout.addStretch(1)
        return page

    def list_page(self):
        page = QWidget()
        self.comments_page = page
        page.setObjectName("panelPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索弹幕内容或发送者")
        self.search.setAccessibleName("搜索弹幕")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_list)
        layout.addWidget(self.search)
        self.date_box = PlayerComboBox()
        self.date_box.setAccessibleName("按发送日期查看")
        self.date_box.setToolTip("按文件中的发送日期切换列表和画面")
        self.date_box.addItem("全部发送日期", "")
        self.date_box.currentIndexChanged.connect(self.filter_list)
        self.list_view = PlayerComboBox()
        self.list_view.addItem("全部", "all")
        self.list_view.addItem("未屏蔽", "visible")
        self.list_view.addItem("已收藏", "saved")
        self.list_view.setAccessibleName("列表筛选范围")
        self.list_view.currentIndexChanged.connect(self.filter_list)
        row = QHBoxLayout()
        row.addWidget(self.date_box, 1)
        row.addWidget(self.list_view)
        layout.addLayout(row)
        self.model = CommentTable(self)
        self.proxy = CommentFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(29)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 78)
        self.table.setColumnWidth(2, 58)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.table_menu)
        self.table.activated.connect(self.seek_row)
        self.table.setAccessibleName("弹幕列表")
        layout.addWidget(self.table, 1)
        self.list_status = label("载入弹幕后可查找或跳转。", "hint")
        layout.addWidget(self.list_status)
        bottom = QHBoxLayout()
        self.follow = checkbox("跟随播放")
        self.follow.setChecked(True)
        bottom.addWidget(self.follow)
        bottom.addStretch(1)
        layout.addLayout(bottom)
        return page

    def refresh(self, settings):
        self.settings = settings
        for key, control in self.controls.items():
            value = getattr(settings, key)
            if key in SLIDERS:
                slider, reading = control
                with QSignalBlocker(slider):
                    slider.setValue(value)
                    reading.setText("关闭" if key == "quality" and value == 0 else f"{value}{SLIDERS[key][3]}")
            else:
                with QSignalBlocker(control):
                    if key in BOOLEAN:
                        control.setChecked(value)
                    elif key in SPINS:
                        control.setValue(value)
                    else:
                        index = control.findData(value)
                        if index >= 0:
                            control.setCurrentIndex(index)
        self.controls["safe_percent"].setEnabled(settings.subtitle_safe)
        self.controls["vertical"][0].setEnabled(settings.area in (25, 50, 75))
        self.area.button(settings.area).setChecked(True)
        with QSignalBlocker(self.offset):
            self.offset.setValue(settings.offset)
        for kind, button in self.filter_buttons.items():
            with QSignalBlocker(button):
                button.setChecked(kind in settings.hidden_types)
        self.refresh_rules()
        self.filter_list()

    def update_hidden(self):
        self.changed.emit("hidden_types", [kind for kind, button in self.filter_buttons.items() if button.isChecked()])

    def set_area(self, area):
        self.controls["vertical"][0].setEnabled(area in (25, 50, 75))
        self.changed.emit("area", area)

    def refresh_rules(self):
        selected = self.rules.currentRow()
        with QSignalBlocker(self.rules):
            self.rules.clear()
            for rule in self.settings.rules:
                item = QListWidgetItem(f"{RULE_LABELS[rule.kind]}  {rule.value}")
                item.setToolTip(rule.value)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked)
                self.rules.addItem(item)
        if 0 <= selected < self.rules.count():
            self.rules.setCurrentRow(selected)
        self.remove_rule_button.setEnabled(self.rules.currentItem() is not None)

    def rule_error(self, message):
        self.rule_status.setText(message)
        self.rule_status.setVisible(bool(message))

    def add_rule(self):
        text = self.rule_text.text().strip()
        if self.append_rule(self.rule_kind.currentData(), text):
            self.rule_text.clear()

    def append_rule(self, kind, value):
        value = value[:256].strip()
        if not value:
            self.rule_error("请输入屏蔽内容。")
            return False
        if kind == "regex":
            try:
                compile_rule(value)
            except (regex.error, ValueError):
                self.rule_error("正则表达式有误，请检查括号和转义。")
                return False
        rules = list(self.settings.rules)
        for index, rule in enumerate(rules):
            if (rule.kind, rule.value) == (kind, value):
                if not rule.enabled:
                    rules[index] = Rule(kind, value)
                    self.changed.emit("rules", rules)
                self.rule_error("")
                return True
        if len(rules) >= 500:
            self.rule_error("规则已满。请删除不用的规则。")
            return False
        self.rule_error("")
        self.changed.emit("rules", [*rules, Rule(kind, value)])
        return True

    def rule_check(self, item):
        row = self.rules.row(item)
        rules = list(self.settings.rules)
        current = rules[row]
        rules[row] = Rule(current.kind, current.value, item.checkState() == Qt.CheckState.Checked)
        self.changed.emit("rules_enabled", rules)

    def remove_rule(self):
        row = self.rules.currentRow()
        if row >= 0:
            rules = list(self.settings.rules)
            del rules[row]
            self.changed.emit("rules", rules)

    def import_rules(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入屏蔽规则", "", "JSON 规则 (*.json)")
        if not filename:
            return
        try:
            with Path(filename).open("r", encoding="utf-8-sig") as source:
                content = json.loads(source.read(512_000))
            imported = parse_rules(content.get("rules") if isinstance(content, dict) else content)
        except (OSError, ValueError, RecursionError):
            self.rule_error("无法读取这个规则文件。")
            return
        if not imported:
            self.rule_error("文件里没有可导入的规则。")
            return
        unique = {(rule.kind, rule.value): rule for rule in self.settings.rules}
        for rule in imported:
            unique.setdefault((rule.kind, rule.value), rule)
        self.changed.emit("rules", list(unique.values())[:500])
        self.rule_error("")

    def export_rules(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出屏蔽规则", "弹幕屏蔽规则.json", "JSON 规则 (*.json)")
        if filename:
            try:
                Path(filename).write_text(json.dumps({"rules": [asdict(rule) for rule in self.settings.rules]},
                                                     ensure_ascii=False, indent=2), encoding="utf-8")
                self.rule_error("")
            except OSError:
                self.rule_error("无法保存规则文件。")

    def set_comments(self, comments, preserve_selection=False):
        prior_date = self.date_box.currentData()
        self.model.replace(comments)
        with QSignalBlocker(self.date_box):
            self.date_box.clear()
            self.date_box.addItem("全部发送日期", "")
            for date in sorted(set(self.model.dates) - {""}, reverse=True):
                self.date_box.addItem(date, date)
            self.date_box.setEnabled(self.date_box.count() > 1)
            if preserve_selection and self.date_box.findData(prior_date) >= 0:
                self.date_box.setCurrentIndex(self.date_box.findData(prior_date))
        if not preserve_selection:
            self.search.clear()
        weighted = sum(comment.weight is not None for comment in comments)
        if not comments:
            text = "有原始权重时按权重筛选，其余使用本地规则。"
        elif not weighted:
            text = "此文件没有原始权重，使用本地规则。"
        elif weighted == len(comments):
            text = "当前弹幕含原始权重，可按强度筛选。"
        else:
            text = f"{weighted:,} 条含原始权重，其余使用本地规则。"
        self.quality_source.setText(text)
        self.filter_list()

    def filter_list(self):
        self.proxy.query = normalized(self.search.text().strip())
        self.proxy.date = self.date_box.currentData()
        self.proxy.blocking = Filter(self.settings) if self.list_view.currentData() == "visible" else None
        self.proxy.favorites = self.favorites if self.list_view.currentData() == "saved" else None
        self.proxy.invalidate()
        count = self.proxy.rowCount()
        total = self.model.rowCount()
        self.list_status.setText(f"{count:,} / {total:,} 条" if total else "载入弹幕后可查找或跳转。")

    def table_menu(self, pos):
        index = self.table.indexAt(pos)
        if index.isValid():
            item = self.model.comments[self.proxy.mapToSource(index).row()]
            self.comment_menu.emit(item, self.table.viewport().mapToGlobal(pos))

    def seek_row(self, index):
        if index.isValid():
            self.seek.emit(self.model.comments[self.proxy.mapToSource(index).row()].time)

    def follow_playback(self, timestamp):
        if (
            not self.isVisible() or self.tabs.currentWidget() is not self.comments_page or not self.follow.isChecked()
            or self.search.text() or self.date_box.currentData() or not self.model.times
            or self.proxy.favorites is not None or self.proxy.sortColumn() != 0
            or self.proxy.sortOrder() != Qt.SortOrder.AscendingOrder or self.table.hasFocus()
        ):
            return
        row = min(len(self.model.times) - 1, bisect_left(self.model.times, timestamp))
        index = self.proxy.mapFromSource(self.model.index(row, 0))
        if index.isValid():
            self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
