"""Welcome artwork with an accessible text description."""
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


WELCOME_COPY = (
    "Omini 延续原名，Duck 取自程序员的「橡皮鸭调试」，"
    "遇到问题时，先像对小鸭一样把思路说清楚"
)


class WelcomePage(QWidget):
    def __init__(self, artwork: Path):
        super().__init__()
        self.setObjectName("duckWelcome")
        self.artwork = QPixmap(str(artwork))
        self.dark = True

        self.artwork_area = QWidget()
        self.artwork_area.setAccessibleName("Omini Duck")
        self.artwork_area.setAccessibleDescription(WELCOME_COPY)
        if self.artwork.isNull():
            fallback = QVBoxLayout(self.artwork_area)
            title = QLabel("Omini Duck")
            title.setObjectName("pageTitle")
            description = QLabel(WELCOME_COPY)
            description.setWordWrap(True)
            fallback.addStretch(1)
            fallback.addWidget(title)
            fallback.addWidget(description)
            fallback.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.addWidget(self.artwork_area, 1)

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self.update()

    def artwork_rect(self) -> QRectF:
        available = QRectF(self.artwork_area.geometry())
        if self.artwork.isNull() or available.isEmpty():
            return QRectF()
        width, height = self.artwork.width(), self.artwork.height()
        scale = min(available.width() / width, available.height() / height)
        fitted = QRectF(0, 0, width * scale, height * scale)
        fitted.moveCenter(available.center())
        return fitted

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#060D15" if self.dark else "#FBF6EA"))
        fitted = self.artwork_rect()
        if not fitted.isEmpty():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(fitted, self.artwork, QRectF(self.artwork.rect()))
