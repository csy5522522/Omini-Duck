"""Shared light and dark styling for the desktop pages."""

from math import cos, radians, sin

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

from project_paths import RESOURCE_ROOT


def apply_desktop_caption(window, dark: bool) -> None:
    from window_caption import apply_window_caption

    palette = window.palette()
    apply_window_caption(window, dark=dark, surface=palette.window().color().name(),
                         foreground=palette.windowText().color().name())


def navigation_icon(section: str, dark: bool) -> QIcon:
    path = QPainterPath()
    if section == "video":
        path.addRoundedRect(2, 3, 16, 14, 3, 3)
        path.moveTo(10, 6)
        path.lineTo(10, 13)
        path.moveTo(6.5, 10)
        path.lineTo(10, 13.5)
        path.lineTo(13.5, 10)
    elif section == "tunnel":
        path.addRoundedRect(1, 3, 6, 5, 1, 1)
        path.addRoundedRect(13, 12, 6, 5, 1, 1)
        path.moveTo(7, 5.5)
        path.lineTo(16, 5.5)
        path.lineTo(16, 9)
        path.moveTo(4, 11)
        path.lineTo(4, 14.5)
        path.lineTo(13, 14.5)
    elif section == "play":
        path.moveTo(6, 3.75)
        path.lineTo(16, 10)
        path.lineTo(6, 16.25)
        path.closeSubpath()
    elif section == "folder":
        path.moveTo(2, 15.5)
        path.lineTo(2, 4)
        path.lineTo(7, 4)
        path.lineTo(9.5, 6.5)
        path.lineTo(17.5, 6.5)
        path.lineTo(17.5, 15.5)
        path.closeSubpath()
        path.moveTo(2, 8.5)
        path.lineTo(17.5, 8.5)
    elif section == "refresh":
        path.moveTo(4, 9)
        path.cubicTo(5, 2, 14, 2, 16, 7)
        path.moveTo(16, 3)
        path.lineTo(16, 7)
        path.lineTo(12, 7)
        path.moveTo(16, 11)
        path.cubicTo(15, 18, 6, 18, 4, 13)
        path.moveTo(4, 17)
        path.lineTo(4, 13)
        path.lineTo(8, 13)
    elif section == "save":
        path.moveTo(3, 17)
        path.lineTo(3, 3)
        path.lineTo(13, 3)
        path.lineTo(17, 7)
        path.lineTo(17, 17)
        path.closeSubpath()
        path.addRect(6, 11, 8, 6)
        path.moveTo(7, 3)
        path.lineTo(7, 7)
        path.lineTo(12, 7)
    elif section == "network":
        path.moveTo(1.5, 10)
        for point in ((5, 10), (8, 3.5), (12, 16.5), (15, 10), (18.5, 10)):
            path.lineTo(*point)
    elif section in ("chevron_down", "chevron_up"):
        y = 8 if section == "chevron_down" else 12
        path.moveTo(5, y)
        path.lineTo(10, 20 - y)
        path.lineTo(15, y)
    elif section == "copy":
        path.addRoundedRect(7.5, 7.5, 9, 9, 2, 2)
        path.moveTo(4, 12)
        path.lineTo(3, 12)
        path.lineTo(3, 3)
        path.lineTo(12, 3)
        path.lineTo(12, 4)
    elif section == "star":
        for index in range(10):
            angle = radians(36 * index - 90)
            radius = 8 if index % 2 == 0 else 4.1
            point = (10 + radius * cos(angle), 10 + radius * sin(angle))
            (path.lineTo if index else path.moveTo)(*point)
        path.closeSubpath()
    elif section == "external_link":
        path.moveTo(8, 4)
        for point in ((3.5, 4), (3.5, 16.5), (16, 16.5), (16, 12)):
            path.lineTo(*point)
        path.moveTo(9, 11)
        path.lineTo(17, 3)
        path.moveTo(11, 3)
        path.lineTo(17, 3)
        path.lineTo(17, 9)
    elif section == "download":
        path.moveTo(10, 2.5)
        path.lineTo(10, 12)
        path.moveTo(6, 8)
        path.lineTo(10, 12)
        path.lineTo(14, 8)
        path.moveTo(3, 13)
        path.lineTo(3, 16.5)
        path.lineTo(17, 16.5)
        path.lineTo(17, 13)
    elif section == "usage":
        for x, y in ((4, 11), (10, 4), (16, 8)):
            path.addRoundedRect(x - 1.5, y, 3, 17 - y, 1, 1)
    elif section == "home":
        path.moveTo(2.75, 9.5)
        path.lineTo(10, 3.25)
        path.lineTo(17.25, 9.5)
        path.moveTo(4.75, 8.5)
        path.lineTo(4.75, 16.75)
        path.lineTo(8.25, 16.75)
        path.lineTo(8.25, 12.5)
        path.lineTo(11.75, 12.5)
        path.lineTo(11.75, 16.75)
        path.lineTo(15.25, 16.75)
        path.lineTo(15.25, 8.5)
    elif section == "codex":
        path.addRoundedRect(2.5, 4, 15, 12, 2, 2)
        path.moveTo(5.5, 7.5)
        path.lineTo(8, 10)
        path.lineTo(5.5, 12.5)
        path.moveTo(10.5, 12)
        path.lineTo(14, 12)
    elif section == "deepseek":
        for y in (8, 12):
            path.moveTo(3, y)
            path.cubicTo(5.5, y, 5.5, y - 2.5, 8, y - 2.5)
            path.cubicTo(10.5, y - 2.5, 10.5, y + 1.5, 13, y + 1.5)
            path.cubicTo(15, y + 1.5, 15, y - 0.5, 17, y - 0.5)
    elif section == "antigravity":
        path.moveTo(10, 3)
        path.lineTo(17, 16)
        path.lineTo(10, 12.5)
        path.lineTo(3, 16)
        path.closeSubpath()
    elif section == "claude_desktop":
        for x, y in ((10, 2.5), (15.3, 4.7), (17.5, 10), (15.3, 15.3),
                     (10, 17.5), (4.7, 15.3), (2.5, 10), (4.7, 4.7)):
            path.moveTo(10, 10)
            path.lineTo(x, y)
    elif section == "history":
        path.addEllipse(3, 3, 14, 14)
        path.moveTo(10, 6)
        path.lineTo(10, 10)
        path.lineTo(13, 11.5)
    elif section == "prompt_library":
        path.addRoundedRect(4, 2.5, 12, 15, 1.5, 1.5)
        for y, end in ((6.5, 13), (10, 13), (13.5, 10.5)):
            path.moveTo(7, y)
            path.lineTo(end, y)
    elif section == "settings":
        for index in range(24):
            angle = radians(15 * index - 7.5)
            radius = 7.7 if index % 4 in (0, 1) else 6.1
            point = (10 + radius * cos(angle), 10 + radius * sin(angle))
            if index == 0:
                path.moveTo(*point)
            else:
                path.lineTo(*point)
        path.closeSubpath()
        path.addEllipse(7.5, 7.5, 5, 5)
    elif section in ("expand", "collapse"):
        path.addRoundedRect(2.5, 4, 15, 12, 2, 2)
        path.moveTo(7, 4)
        path.lineTo(7, 16)
        x = 13.5 if section == "collapse" else 11
        delta = -2.5 if section == "collapse" else 2.5
        path.moveTo(x, 7.5)
        path.lineTo(x + delta, 10)
        path.lineTo(x, 12.5)
    elif section == "sun":
        path.addEllipse(6.5, 6.5, 7, 7)
        for dx, dy in ((0, -1), (.7, -.7), (1, 0), (.7, .7), (0, 1), (-.7, .7), (-1, 0), (-.7, -.7)):
            path.moveTo(10 + dx * 5.7, 10 + dy * 5.7)
            path.lineTo(10 + dx * 7.5, 10 + dy * 7.5)
    elif section == "moon":
        path.moveTo(10.5, 3.1)
        path.cubicTo(4, 3, 1, 10, 5.3, 14.7)
        path.cubicTo(9.5, 19.2, 16, 16.2, 16.9, 11.4)
        path.cubicTo(12.3, 14, 6.7, 8.4, 10.5, 3.1)
    else:
        path.addEllipse(3, 3, 14, 14)
        path.moveTo(8, 7.5)
        path.cubicTo(8.3, 5.5, 12.5, 6, 12.5, 8.1)
        path.cubicTo(12.5, 9.6, 10, 9.6, 10, 11)
        path.addEllipse(9.8, 13, 0.4, 0.4)

    icon = QIcon()
    normal, selected = ("#ADBED2", "#FFCA70") if dark else ("#526278", "#794400")
    if section in ("download", "play"):
        normal = selected = "#302008"
    for mode, color in ((QIcon.Mode.Normal, normal), (QIcon.Mode.Selected, selected)):
        pixmap = QPixmap(40, 40)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if section == "play":
            painter.setBrush(QColor(color))
        painter.drawPath(path)
        painter.end()
        icon.addPixmap(pixmap, mode)
    return icon


def apply_desktop_theme(window, dark: bool) -> None:
    if dark:
        canvas, card, field = "#10151E", "#19212D", "#121A25"
        ink, muted, border = "#F1F5FC", "#A9B7C9", "#303C4C"
        soft, hover, disabled = "#242F40", "#2A394B", "#8694A9"
        accent, accent_hover, pressed = "#FFC15C", "#FFCE7E", "#EBA23A"
        focus, brand, tab_ink = "#5CD1C6", "#FFC66B", "#FFC66B"
        rail_thumb, rail_hover = "#415165", "#6F8199"
        side_selected, side_selected_text = "#382D1F", "#FFD383"
        current_badge = ("#12382F", "#91E6BD", "#24564A")
        update_badge = ("#483316", "#FFD683", "#A67837")
    else:
        canvas, card, field = "#F5F7FA", "#FFFFFF", "#FAFBFD"
        ink, muted, border = "#182337", "#536479", "#DCE2EB"
        soft, hover, disabled = "#E9EDF3", "#EFF3F8", "#748194"
        accent, accent_hover, pressed = "#FFBB4A", "#FFCA70", "#EBA035"
        focus, brand, tab_ink = "#0D7D81", "#95520A", "#804603"
        rail_thumb, rail_hover = "#B8C4D2", "#8294A9"
        side_selected, side_selected_text = "#FFF2D9", "#74420C"
        current_badge = ("#E0F4EC", "#13684F", "#C0E7D8")
        update_badge = ("#FFEBBE", "#76450A", "#F1D092")
    accent_ink = "#302008"

    palette = QPalette()
    for role, color in {
        QPalette.ColorRole.Window: canvas,
        QPalette.ColorRole.WindowText: ink,
        QPalette.ColorRole.Base: field,
        QPalette.ColorRole.AlternateBase: soft,
        QPalette.ColorRole.Text: ink,
        QPalette.ColorRole.Button: soft,
        QPalette.ColorRole.ButtonText: ink,
        QPalette.ColorRole.Highlight: accent,
        QPalette.ColorRole.HighlightedText: accent_ink,
        QPalette.ColorRole.PlaceholderText: muted,
        QPalette.ColorRole.Link: focus,
        QPalette.ColorRole.ToolTipBase: card,
        QPalette.ColorRole.ToolTipText: ink,
    }.items():
        palette.setColor(role, QColor(color))
    QApplication.instance().setPalette(palette)

    chevron = (RESOURCE_ROOT / "assets/combo-chevron.svg").as_posix()
    tick = (RESOURCE_ROOT / "assets/checkbox-tick.svg").as_posix()
    window.setStyleSheet(f"""
        QWidget {{
            color: {ink}; font-family: 'Microsoft YaHei UI'; font-size: 13px;
        }}
        QMainWindow, QDialog, QStackedWidget, QScrollArea {{ background: {canvas}; }}
        QScrollArea {{ border: 0; }}
        QMenu {{ background: {card}; border: 1px solid {border}; padding: 4px; }}
        QMenu::item {{ padding: 6px 18px; }}
        QMenu::item:selected {{ background: {side_selected}; color: {side_selected_text}; }}
        QToolTip {{ background: {card}; color: {ink}; border: 1px solid {border}; padding: 4px 6px; }}

        QFrame#sidebar {{ background: {canvas}; }}
        QLabel#sidebarBrand {{ color: {ink}; font-size: 16px; font-weight: 700; }}
        QToolButton#sidebarToggle, QToolButton#themeToggle {{
            background: transparent; color: {ink}; border: 1px solid transparent; border-radius: 8px;
        }}
        QToolButton#versionButton {{
            color: {muted}; background: {soft}; border: 1px solid {border}; border-radius: 7px;
            padding: 2px 5px; font-size: 10px; font-weight: 700;
        }}
        QToolButton#versionButton[updateStatus="current"] {{
            background: {current_badge[0]}; color: {current_badge[1]}; border-color: {current_badge[2]};
        }}
        QToolButton#versionButton[updateStatus="available"] {{
            background: {update_badge[0]}; color: {update_badge[1]}; border-color: {update_badge[2]};
        }}
        QToolButton#sidebarToggle, QToolButton#themeToggle {{ padding: 0; }}
        QToolButton#sidebarToggle:hover, QToolButton#themeToggle:hover {{
            background: {hover};
        }}
        QToolButton#sidebarToggle:pressed, QToolButton#themeToggle:pressed {{
            background: {soft};
        }}
        QToolButton#versionButton:hover, QToolButton#versionButton:focus,
        QToolButton#sidebarToggle:focus, QToolButton#themeToggle:focus {{
            border-color: {focus};
        }}
        QListWidget#navigation {{ background: transparent; border: 0; outline: 0; }}
        QFrame#pageHeader {{ background: transparent; border: 0; }}
        QLabel#pageTitle {{ font-size: 26px; font-weight: 700; }}
        QLabel#pageSubtitle, QLabel#muted {{ color: {muted}; }}
        QLabel#pageSubtitle {{ font-size: 14px; }}
        QLabel#sectionTitle {{ font-size: 17px; font-weight: 700; }}
        QLabel#aiPageStatus {{
            color: {muted}; padding: 0 2px;
        }}
        QGroupBox, QScrollArea#assistantFormScroll QGroupBox {{
            background: {card}; border: 1px solid {border}; border-radius: 14px;
            padding: 34px 11px 9px; font-weight: 700; font-size: 15px;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin; subcontrol-position: top left;
            left: 19px; top: 14px; color: {ink}; background: transparent;
        }}
        QGroupBox[title=""] {{ padding-top: 9px; }}
        QCheckBox {{ spacing: 8px; padding: 3px 0; }}
        QCheckBox:disabled {{ color: {disabled}; }}
        QCheckBox::indicator {{
            width: 15px; height: 15px; background: {field}; border: 1px solid {muted}; border-radius: 4px;
        }}
        QCheckBox::indicator:checked {{
            background: {accent}; border-color: {accent}; image: url("{tick}");
        }}
        QCheckBox::indicator:disabled {{ background: {soft}; border-color: {rail_thumb}; }}
        QCheckBox::indicator:checked:disabled {{ background: {rail_hover}; }}
        QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {focus}; }}
        QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
            background: {field}; border: 1px solid {border}; border-radius: 7px;
            padding: 7px 10px; selection-background-color: {accent}; selection-color: {accent_ink};
        }}
        QScrollArea#assistantFormScroll QLineEdit, QScrollArea#assistantFormScroll QComboBox,
        QScrollArea#assistantFormScroll QSpinBox, QScrollArea#assistantFormScroll QDoubleSpinBox {{
            font-size: 14px; min-height: 24px; padding: 6px 10px;
        }}
        QComboBox::drop-down {{ background: transparent; border: 0; width: 28px; }}
        QComboBox::down-arrow {{ image: url("{chevron}"); width: 14px; height: 14px; }}
        QFrame#metricCard {{
            background: {card}; border: 1px solid {border}; border-radius: 12px;
        }}
        QProgressBar#managerProgress {{ border: 0; background: #314966; border-radius: 3px; }}
        QProgressBar#managerProgress::chunk {{ background: #56DDCE; border-radius: 3px; }}
        QLabel#shortcutIcon {{ background: {soft}; border-radius: 10px; }}
        QLabel#metricValue {{
            font-size: 21px; font-weight: 700; color: {brand};
        }}
        QProgressBar {{
            background: {soft}; border: 1px solid {border}; border-radius: 7px;
            text-align: center; color: {ink}; font-weight: 600;
        }}
        QProgressBar::chunk {{
            background: {accent}; border-radius: 6px;
        }}
        QComboBox QAbstractItemView {{
            background: {card}; border: 1px solid {border}; selection-background-color: {accent};
            selection-color: {accent_ink}; outline: 0;
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QPlainTextEdit:disabled {{
            background: {soft}; color: {disabled};
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
            border-color: {focus};
        }}
        QPushButton, QToolButton {{
            background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 7px 12px;
        }}
        QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {soft}; }}
        QPushButton:focus, QToolButton:focus {{ border-color: {focus}; }}
        QPushButton:checked {{ background: {side_selected}; color: {side_selected_text}; border-color: {accent}; }}
        QPushButton:checked:focus, QPushButton#primary:focus {{ border-color: {focus}; }}
        QPushButton#primary {{ background: {accent}; border-color: {accent}; color: {accent_ink}; font-weight: 700; }}
        QPushButton#primary:hover {{ background: {accent_hover}; }}
        QPushButton#primary:pressed {{ background: {pressed}; }}
        QScrollArea#assistantFormScroll QPushButton {{ min-height: 23px; }}
        QPushButton:disabled, QToolButton:disabled, QPushButton#primary:disabled {{
            background: {soft}; color: {disabled};
        }}
        QTabWidget::pane {{ border: 0; border-top: 1px solid {border}; background: transparent; top: -1px; }}
        QTabWidget#aiConfigTabs::pane {{ border: 0; background: transparent; top: 0; }}
        QTabBar::tab {{
            color: {muted}; border: 0; border-bottom: 3px solid transparent;
            padding: 9px 14px; margin-right: 6px; font-size: 14px;
        }}
        QTabBar::tab:hover {{ background: {soft}; color: {ink}; border-top-left-radius: 8px; border-top-right-radius: 8px; }}
        QTabBar::tab:selected {{ color: {tab_ink}; font-weight: 700; border-bottom-color: {accent}; }}
        QTabBar::tab:focus {{ color: {focus}; }}
        QTabBar QToolButton {{ padding: 2px; }}
        QPlainTextEdit#runLog {{ font-family: 'Cascadia Mono', 'Consolas', 'Microsoft YaHei UI'; padding: 14px; }}
        QTableWidget {{
            background: {field}; gridline-color: {border}; border: 1px solid {border}; border-radius: 7px;
        }}
        QHeaderView::section {{ background: {soft}; border: 0; padding: 8px; color: {ink}; }}
        QTableWidget::item:selected {{ background: {accent}; color: {accent_ink}; }}
        QScrollBar:vertical {{
            background: transparent; width: 10px; margin: 4px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {rail_thumb}; border: 2px solid transparent; border-radius: 5px; min-height: 30px;
        }}
        QScrollBar::handle:vertical:hover {{ background: {rail_hover}; }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{ background: transparent; }}
    """)
    apply_desktop_caption(window, dark)
