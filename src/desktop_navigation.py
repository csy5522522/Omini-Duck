"""Paint navigation groups without inserting extra rows in the keyboard order."""
from typing import ClassVar

from PySide6.QtCore import QEvent, QModelIndex, QRect, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import QListWidget, QStyle, QStyledItemDelegate, QToolTip


class NavigationList(QListWidget):
    def indexAt(self, point):
        index = super().indexAt(point)
        if index.isValid() and not NavigationDelegate.row_rect(self.visualRect(index)).contains(point):
            return QModelIndex()
        return index


class NavigationDelegate(QStyledItemDelegate):
    _GROUPS: ClassVar = {"codex": "AI 助手", "history": "工具与设置", "video": "专业工具"}
    _ROW = 42

    @classmethod
    def item_height(cls, key, collapsed):
        heading = (14 if collapsed else 36) if key in cls._GROUPS else 0
        return cls._ROW + heading + 3

    @classmethod
    def row_rect(cls, rect):
        return QRect(rect.left(), rect.bottom() - cls._ROW - 2, rect.width(), cls._ROW)

    def helpEvent(self, event, view, option, index):
        if event.type() == QEvent.Type.ToolTip and index.isValid():
            label = index.data(Qt.ItemDataRole.ToolTipRole)
            keys = index.data(Qt.ItemDataRole.AccessibleDescriptionRole)
            QToolTip.showText(event.globalPos(), f"{label}    {keys}", view)
            return True
        return super().helpEvent(event, view, option, index)

    def paint(self, painter, option, index):
        key = index.data(Qt.ItemDataRole.UserRole)
        label = index.data(Qt.ItemDataRole.DisplayRole)
        group = self._GROUPS.get(key)
        selected = option.state & QStyle.StateFlag.State_Selected
        hovered = option.state & QStyle.StateFlag.State_MouseOver
        focused = option.state & QStyle.StateFlag.State_HasFocus
        dark = option.palette.windowText().color().lightness() > 128
        muted = QColor("#94A5B9" if dark else "#647184")
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = self.row_rect(option.rect)
        font = QFont(option.font)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if group:
            painter.setPen(muted)
            if label:
                font.setPixelSize(12)
                font.setWeight(QFont.Weight.DemiBold)
                painter.setFont(font)
                painter.drawText(QRect(row.left() + 14, row.top() - 29, row.width() - 22, 23), align, group)
            else:
                painter.drawLine(row.center().x() - 6, row.top() - 9, row.center().x() + 6, row.top() - 9)
        if selected or hovered or focused:
            fill = "#352E23" if dark else "#FFEBC5"
            if not selected:
                fill = "#202B39" if dark else "#E8EDF3"
            painter.setPen(QPen(QColor("#458795"), 1.3) if focused and option.state &
                           QStyle.StateFlag.State_KeyboardFocusChange else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(row.adjusted(1, 1, -1, -1), 10, 10)
        color = QColor("#FFCA70" if dark else "#794400") if selected else option.palette.windowText().color()
        left = row.left() + 14 if label else row.left() + (row.width() - 20) // 2
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon):
            icon.paint(painter, QRect(left, row.top() + 11, 20, 20),
                       Qt.AlignmentFlag.AlignCenter, QIcon.Mode.Selected if selected else QIcon.Mode.Normal)
        if label:
            font.setPixelSize(14)
            font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(color)
            text_rect = row.adjusted(45, 0, -12, 0)
            painter.drawText(text_rect, align, painter.fontMetrics().elidedText(
                label, Qt.TextElideMode.ElideRight, text_rect.width()))
        painter.restore()
