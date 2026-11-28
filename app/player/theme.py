from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel, QPushButton, QToolButton


COLORS = {
    "window": "#181e26", "panel": "#202832", "field": "#283440", "hover": "#324352",
    "line": "#3b4958", "text": "#eef4fb", "muted": "#b4c3d2", "faint": "#8d9fb1",
    "accent": "#83d8d3", "accent_hover": "#a7ece8", "ink": "#102b2d", "matte": "#10161e",
    "warning": "#f4be8c", "selection": "#28464d", "black": "#000000",
}

BASE_STYLE = """
QWidget { color: %(text)s; font-size: 13px; }
QWidget#PlayerPage { background: %(window)s; }
QFrame#transport { background: %(window)s; }
QFrame#transport[fullscreen="true"] { background: %(matte)s; border-top: 1px solid %(line)s; }
QWidget#playerStage, QWidget#canvas { background: %(black)s; }
QWidget#blank { background: %(matte)s; }
QFrame#panel { background: %(panel)s; border: 1px solid %(line)s; border-radius: 8px; }
QWidget#panelPage, QScrollArea, QScrollArea > QWidget > QWidget { background: %(panel)s; }
QLabel[role="title"] { font-size: 16px; font-weight: 650; }
QLabel[role="emptyTitle"] { font-size: 21px; font-weight: 650; }
QLabel[role="muted"], QLabel[role="hint"], QLabel[role="value"] { color: %(muted)s; font-size: 12px; }
QLabel[role="value"] { color: %(accent)s; }
QLabel[role="warning"] { color: %(warning)s; font-size: 12px; }
QLabel[role="section"] { font-size: 13px; font-weight: 700; padding-top: 5px; }
QLabel[role="time"] { font-size: 12px; color: %(muted)s; }
QToolButton, QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    border: 1px solid %(line)s; border-radius: 6px; background: %(field)s;
    padding: 5px 9px; min-height: 19px;
}
QToolButton[plain="true"] { background: transparent; border-color: transparent; padding: 4px; }
QPushButton[variant="accent"] {
    background: %(accent)s; color: %(ink)s; border-color: %(accent)s; font-weight: 700;
    padding: 7px 13px;
}
QToolButton:hover, QPushButton:hover, QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    background: %(hover)s; border-color: %(faint)s;
}
QPushButton[variant="accent"]:hover { background: %(accent_hover)s; border-color: %(accent_hover)s; }
QToolButton[plain="true"]:hover { background: %(field)s; border-color: %(line)s; }
QToolButton:checked, QPushButton:checked {
    background: %(selection)s; border-color: %(faint)s; color: %(accent)s;
}
QToolButton:pressed, QPushButton:pressed { background: %(selection)s; }
QToolButton:focus, QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QCheckBox:focus, QTableView:focus, QListWidget:focus { border: 1px solid %(accent)s; }
QPushButton:disabled, QToolButton:disabled, QLineEdit:disabled, QComboBox:disabled, QCheckBox:disabled {
    color: %(faint)s; border-color: %(line)s;
}
QPushButton[variant="accent"]:disabled { color: %(muted)s; background: %(field)s; border-color: %(line)s; }
QCheckBox { spacing: 8px; border: 1px solid transparent; padding: 1px 0; }
QCheckBox::indicator { width: 14px; height: 14px; }
QTabWidget::pane { border: 0; background: %(panel)s; }
QTabBar::tab {
    color: %(muted)s; padding: 10px 11px 9px; background: %(panel)s;
    border-bottom: 2px solid transparent; font-weight: 600;
}
QTabBar::tab:hover { color: %(text)s; background: %(field)s; }
QTabBar::tab:selected { color: %(accent)s; border-bottom: 2px solid %(accent)s; }
QTabBar::tab:focus { border-top: 1px solid %(accent)s; }
QScrollArea { border: 0; }
QScrollBar:vertical { width: 8px; background: %(panel)s; border: 0; }
QScrollBar::handle:vertical { background: %(line)s; min-height: 24px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: %(faint)s; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; border: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QTableView, QListWidget {
    background: %(window)s; alternate-background-color: %(panel)s; border: 1px solid %(line)s;
    border-radius: 6px; selection-background-color: %(selection)s; selection-color: %(text)s;
    gridline-color: %(line)s; outline: 0;
}
QTableView::item, QListWidget::item { padding: 5px; }
QHeaderView::section {
    color: %(muted)s; background: %(field)s; border: none; border-bottom: 1px solid %(line)s;
    padding: 6px 5px;
}
QMenu { background: %(panel)s; color: %(text)s; border: 1px solid %(line)s; padding: 4px; }
QMenu::item { padding: 6px 22px; border-radius: 4px; }
QMenu::item:selected { background: %(selection)s; color: %(text)s; }
QMenu::item:disabled { color: %(faint)s; }
QMenu::separator { height: 1px; background: %(line)s; margin: 4px 8px; }
QToolTip { background: %(panel)s; color: %(text)s; border: 1px solid %(line)s; padding: 4px; }
QListWidget#queue { border: 0; background: %(panel)s; }
QListWidget#queue::item { min-height: 30px; padding: 4px 8px; border-radius: 5px; }
QSlider#volume::groove:horizontal { height: 3px; background: %(line)s; border-radius: 1px; }
QSlider#volume::handle:horizontal { width: 9px; background: %(accent)s; border-radius: 4px; margin: -3px 0; }
"""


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
            line((8, 5), (8, 19))
            line((16, 5), (16, 19))
        elif name in ("previous", "next"):
            if name == "previous":
                painter.translate(24, 0)
                painter.scale(-1, 1)
            line((6, 6), (15, 12), (6, 18), (6, 6))
            line((18, 6), (18, 18))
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
            line((7, 8), (17, 8))
            line((7, 12), (13, 12))
            line((8, 21), (16, 21))
        elif name in ("danmaku", "danmaku-off"):
            line((4, 4), (20, 4), (20, 16), (10, 16), (5, 20), (5, 16), (4, 16), (4, 4))
            if name == "danmaku":
                line((8, 8), (16, 8))
                line((8, 12), (13, 12))
            else:
                line((3, 3), (21, 21))
        elif name == "panel":
            painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
            line((14, 5), (14, 19))
            line((17, 9), (18.5, 9))
            line((17, 12), (18.5, 12))
        elif name == "folder":
            line((3, 18), (3, 6), (9, 6), (11, 8), (20, 8), (20, 18), (3, 18))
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
    button.setToolTip(description)
    button.setAccessibleName(description)
    button.setCheckable(checkable)
    button.setFixedSize(35, 33)
    return button
