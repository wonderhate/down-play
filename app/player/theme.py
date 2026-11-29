from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap, QTextLayout, QTextOption
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QSizePolicy, QStyle, QStyleOptionComboBox, QToolButton
from qfluentwidgets import CheckBox


COLORS = {
    "chrome": "#1b1e25", "panel": "#161920", "field": "#222631", "hover": "#303644",
    "line": "#3b4251", "divider": "#2a2f39", "track": "#595f6e",
    "text": "#f3f4f8", "muted": "#acb4c4", "faint": "#767f92",
    "accent": "#a6b6ff", "accent_hover": "#c0ccff", "ink": "#151b2c", "matte": "#0e1015",
    "warning": "#f4be8c", "selection": "#272f47", "black": "#000000",
}

CONTROLS_STYLE = """
QWidget { color: %(text)s; font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; }
QLabel[role="muted"], QLabel[role="hint"] { color: %(muted)s; font-size: 12px; }
QLabel[role="value"] { color: %(accent)s; font-size: 12px; }
QToolButton, QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    border: 1px solid transparent; border-radius: 5px; background: %(field)s;
    padding: 4px 8px; min-height: 19px;
}
QToolButton[plain="true"], QPushButton[plain="true"] { background: transparent; padding: 3px 5px; }
QPushButton[variant="accent"] {
    background: %(accent)s; color: %(ink)s; font-weight: 650; padding: 7px 15px;
}
QToolButton:hover, QPushButton:hover, QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    background: %(hover)s;
}
QPushButton[variant="accent"]:hover { background: %(accent_hover)s; }
QToolButton[plain="true"]:hover, QPushButton[plain="true"]:hover { background: %(field)s; }
QToolButton:checked, QPushButton:checked {
    background: %(selection)s; color: %(accent)s;
}
QToolButton[plain="true"]:checked, QPushButton[plain="true"]:checked { background: %(selection)s; }
QToolButton:pressed, QPushButton:pressed { background: %(hover)s; }
QToolButton:focus, QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QCheckBox:focus, QToolButton[plain="true"]:focus, QPushButton[plain="true"]:focus {
    border: 1px solid %(accent)s;
}
QPushButton:disabled, QToolButton:disabled, QLineEdit:disabled, QComboBox:disabled, QCheckBox:disabled {
    color: %(faint)s;
}
QCheckBox { spacing: 6px; border: 1px solid transparent; border-radius: 4px; padding: 2px; }
QMenu { background: %(chrome)s; color: %(text)s; border: 1px solid %(line)s; padding: 4px; }
QMenu::item { padding: 6px 22px; border-radius: 4px; }
QMenu::item:selected { background: %(selection)s; color: %(text)s; }
QMenu::item:disabled { color: %(faint)s; }
QMenu::separator { height: 1px; background: %(divider)s; margin: 4px 8px; }
QToolTip { background: %(chrome)s; color: %(text)s; border: 1px solid %(line)s; padding: 4px; }
"""

BASE_STYLE = (CONTROLS_STYLE + """
QWidget#PlayerPage, QWidget#playerStage, QWidget#canvas, QFrame#transport { background: %(black)s; }
QWidget#blank { background: %(matte)s; }
QFrame#panel { background: %(panel)s; border-left: 1px solid %(divider)s; }
QFrame#panel[flyout="true"] { border: 1px solid %(line)s; }
QWidget#panelPage, QScrollArea, QScrollArea > QWidget > QWidget { background: %(panel)s; }
QLabel[role="title"] { font-size: 16px; font-weight: 600; }
QLabel[role="emptyTitle"] { font-size: 22px; font-weight: 600; }
QLabel[role="warning"] { color: %(warning)s; font-size: 12px; }
QLabel[role="section"] { font-size: 13px; font-weight: 600; }
QLabel[role="time"] { font-size: 12px; color: %(muted)s; }
QFrame[role="divider"] { background: %(divider)s; }
QToolButton#sideGrip { background: %(field)s; border-radius: 5px; }
QToolButton#sideGrip:hover { background: %(hover)s; }
CheckBox::indicator { width: 14px; height: 14px; }
QComboBox { padding-right: 23px; }
QComboBox::drop-down { background: transparent; border: 0; width: 21px; }
QComboBox::down-arrow { width: 0; height: 0; }
QFrame#volumeFlyout { background: %(chrome)s; border: 1px solid %(line)s; border-radius: 5px; }
QFrame#transport QToolButton[plain="true"]:checked { background: transparent; }
QFrame#transport QToolButton[plain="true"]:checked:hover { background: %(field)s; }
QTabWidget::pane { border: 0; border-top: 1px solid %(divider)s; background: %(panel)s; }
QTabWidget::tab-bar { left: 9px; }
QTabBar::tab {
    color: %(muted)s; padding: 5px 8px; margin: 8px 1px;
    border: 1px solid transparent; border-radius: 5px; font-weight: 600;
}
QTabBar::tab:hover { color: %(text)s; background: %(field)s; }
QTabBar::tab:selected { color: %(accent)s; background: %(selection)s; }
QTabBar::tab:focus { border-color: %(accent)s; }
QScrollArea { border: 0; }
QScrollBar:vertical { width: 6px; background: %(panel)s; border: 0; }
QScrollBar::handle:vertical { background: %(line)s; min-height: 24px; border-radius: 3px; }
QScrollBar::handle:vertical:hover { background: %(faint)s; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; border: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QTableView, QListWidget {
    background: %(matte)s; alternate-background-color: %(panel)s; border: 1px solid %(divider)s;
    border-radius: 5px; selection-background-color: %(selection)s; selection-color: %(text)s;
    gridline-color: %(line)s; outline: 0;
}
QTableView:focus, QListWidget:focus { border-color: %(accent)s; }
QComboBox QAbstractItemView {
    background: %(field)s; selection-background-color: %(selection)s; border: 1px solid %(line)s; outline: 0;
}
QTableView::item, QListWidget::item { padding: 5px; }
QHeaderView::section {
    color: %(muted)s; background: %(field)s; border: none; border-bottom: 1px solid %(line)s;
    padding: 6px 5px;
}
QListWidget#queue { background: %(panel)s; border: 0; }
""") % COLORS

CHROME_STYLE = (CONTROLS_STYLE + """
MSFluentTitleBar { background: %(chrome)s; border-bottom: 1px solid %(divider)s; }
TitleBarButton { qproperty-normalColor: %(text)s; qproperty-hoverColor: %(text)s; }
MinimizeButton, MaximizeButton { qproperty-pressedColor: %(text)s; }
""") % COLORS


def label(text="", role=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    return widget


def primary(text):
    button = QPushButton(text)
    button.setProperty("variant", "accent")
    return button


def checkbox(text):
    widget = CheckBox(text)
    widget.setCheckedColor(COLORS["selection"], COLORS["accent"])
    widget.setTextColor(COLORS["text"], COLORS["text"])
    return widget


class PlayerComboBox(QComboBox):
    def __init__(self):
        super().__init__()
        self._arrow = make_icon("chevron-down", 14, "muted")

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self,
        )
        painter = QPainter(self)
        self._arrow.paint(painter, rect, mode=QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled)
        painter.end()


def title_lines(text, font, width, *, wrap=False):
    metrics = QFontMetrics(font)
    if not wrap or metrics.horizontalAdvance(text) <= width or width <= 0:
        return (metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, width)),)
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(width)
    layout.endLayout()
    encoded = text.encode("utf-16-le", "replace")
    split = 2 * line.textLength()
    first = encoded[:split].decode("utf-16-le", "replace").rstrip()
    remaining = encoded[split:].decode("utf-16-le", "replace").lstrip()
    return first, metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, width)


class ElidedLabel(QLabel):
    def __init__(self, role="", *, wrap=False):
        super().__init__()
        self._caption = ""
        self._wrap = wrap
        self.setProperty("role", role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setCaption(self, text, detail=""):
        self._caption = " ".join(text.splitlines())
        self.setAccessibleName(text)
        self.setToolTip(detail or text)
        self._refreshText()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refreshText()

    def _refreshText(self):
        self.setText("\n".join(title_lines(self._caption, self.font(), self.width(), wrap=self._wrap)))


def make_icon(name, size=22, color="text"):
    result = QIcon()
    for mode, tone in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, "faint")):
        pixmap = QPixmap(size * 2, size * 2)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 24, size / 24)
        pen = QPen(QColor(COLORS[tone]), 1.55, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        def line(*points):
            path = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                path.lineTo(*point)
            painter.drawPath(path)

        if name == "play":
            painter.setBrush(QColor(COLORS[tone]))
            line((8, 5), (19, 12), (8, 19), (8, 5))
        elif name == "pause":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS[tone]))
            for offset in (6, 14):
                painter.drawRoundedRect(QRectF(offset, 5, 4, 14), 1, 1)
        elif name == "queue":
            line((4, 6), (19, 6))
            line((4, 12), (13, 12))
            line((4, 18), (12, 18))
            line((16, 11), (21, 15), (16, 19), (16, 11))
        elif name in ("sound", "mute"):
            line((3, 9), (7, 9), (12, 5), (12, 19), (7, 15), (3, 15), (3, 9))
            if name == "sound":
                painter.drawArc(QRectF(9, 7, 12, 10), -66 * 16, 132 * 16)
                painter.drawArc(QRectF(8, 4, 15, 16), -58 * 16, 116 * 16)
            else:
                line((16, 9), (21, 15))
                line((21, 9), (16, 15))
        elif name in ("full", "restore"):
            inset = 4 if name == "full" else 8
            direction = 5 if name == "full" else -5
            for horiz, vert in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                xx, yy = 12 - horiz * (12 - inset), 12 - vert * (12 - inset)
                line((xx + horiz * direction, yy), (xx, yy), (xx, yy + vert * direction))
        elif name == "screen":
            painter.drawRoundedRect(QRectF(3, 4, 18, 15), 2, 2)
            line((10, 8), (15, 11.5), (10, 15), (10, 8))
        elif name in ("danmaku", "danmaku-off"):
            painter.drawRoundedRect(QRectF(3.5, 5, 17, 14), 3, 3)
            if name == "danmaku":
                line((7, 10), (14, 10))
                line((10, 14), (17, 14))
            else:
                line((6, 6), (18, 18))
        elif name == "panel":
            painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
            line((15, 5), (15, 19))
        elif name == "adjust":
            line((4, 8), (9, 8))
            line((13, 8), (20, 8))
            painter.drawEllipse(QPointF(11, 8), 2, 2)
            line((4, 16), (13, 16))
            line((17, 16), (20, 16))
            painter.drawEllipse(QPointF(15, 16), 2, 2)
        elif name == "folder":
            line((3, 18), (3, 6), (9, 6), (11, 8), (20, 8), (20, 18), (3, 18))
        elif name == "import":
            line((12, 3), (12, 14))
            line((8, 10), (12, 14), (16, 10))
            line((5, 15), (5, 20), (19, 20), (19, 15))
        elif name == "back":
            line((10, 6), (4, 12), (10, 18))
            line((4, 12), (20, 12))
        elif name in ("chevron-left", "chevron-right"):
            if name == "chevron-left":
                painter.translate(24, 0)
                painter.scale(-1, 1)
            line((9, 6), (15, 12), (9, 18))
        elif name == "chevron-down":
            line((6, 9), (12, 15), (18, 9))
        elif name == "more":
            painter.setBrush(QColor(COLORS[tone]))
            for cx in (5, 12, 19):
                painter.drawEllipse(QPointF(cx, 12), .85, .85)
        painter.end()
        result.addPixmap(pixmap, mode)
    return result


def icon_button(name, description, *, checkable=False):
    button = QToolButton()
    button.setProperty("plain", True)
    button.setIcon(make_icon(name))
    button.setIconSize(QSize(20, 20))
    button.setToolTip(description)
    button.setAccessibleName(description)
    button.setCheckable(checkable)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    button.setFixedSize(34, 34)
    return button
