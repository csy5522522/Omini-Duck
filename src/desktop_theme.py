"""Shared light and dark styling for the desktop pages."""

from math import cos, radians, sin

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication


def sidebar_colors(dark: bool) -> tuple[str, str]:
    return ("#09121C", "#F2F0EA") if dark else ("#EFE8DD", "#322820")


def apply_desktop_caption(window, dark: bool) -> None:
    from window_caption import apply_window_caption

    surface, foreground = sidebar_colors(dark)
    apply_window_caption(window, dark=dark, surface=surface, foreground=foreground)


def navigation_icon(section: str, dark: bool) -> QIcon:
    path = QPainterPath()
    if section == "home":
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
    elif section == "folders":
        path.moveTo(2.5, 6)
        path.lineTo(2.5, 4.5)
        path.lineTo(8, 4.5)
        path.lineTo(10, 7)
        path.lineTo(17.5, 7)
        path.lineTo(17.5, 16)
        path.lineTo(2.5, 16)
        path.closeSubpath()
    elif section == "remote_control":
        path.addRoundedRect(2.5, 3.5, 15, 10.5, 1.5, 1.5)
        path.moveTo(10, 14)
        path.lineTo(10, 17)
        path.moveTo(6.5, 17)
        path.lineTo(13.5, 17)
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
    normal, selected = ("#A8B8C7", "#FFD18A") if dark else ("#625449", "#67430E")
    for mode, color in ((QIcon.Mode.Normal, normal), (QIcon.Mode.Selected, selected)):
        pixmap = QPixmap(40, 40)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.end()
        icon.addPixmap(pixmap, mode)
    return icon


def apply_desktop_theme(window, dark: bool) -> None:
    if dark:
        canvas, card, field = "#060D15", "#101B26", "#0B1520"
        ink, muted, border = "#F4F1E9", "#B9C6D2", "#2A3D4E"
        soft, hover, disabled = "#192838", "#223549", "#8899A9"
        accent, accent_hover, pressed = "#F5B655", "#FFCC7E", "#DC9634"
        focus, detail, brand = "#53D1DE", "#267888", "#F7BF68"
        title_edge, rail_thumb, rail_hover = "#13272F", "#496477", "#61A9B1"
        current_badge = ("#103931", "#93F3C6", "#2E6C5B")
        update_badge = ("#483316", "#FFD683", "#A67837")
    else:
        canvas, card, field = "#F8F5EF", "#FFFDFA", "#FFFFFF"
        ink, muted, border = "#281F18", "#62574E", "#D9CCBD"
        soft, hover, disabled = "#F2E9DC", "#F4E6D0", "#77695D"
        accent, accent_hover, pressed = "#D99B42", "#EAB160", "#C58930"
        focus, detail, brand = "#086973", "#2F7781", "#725017"
        title_edge, rail_thumb, rail_hover = "#F7EBD9", "#AF997D", "#60828A"
        current_badge = ("#D6EFE2", "#175644", "#83B9A3")
        update_badge = ("#F9E1A7", "#674413", "#C7A25D")

    accent_ink = "#261807"
    sidebar_surface, sidebar_text = sidebar_colors(dark)
    if dark:
        side_border, side_hover, side_pressed = "#253543", "#162534", "#203145"
        side_selected, side_selected_text, side_accent = "#35291C", "#FFD18A", "#F5B655"
    else:
        side_border, side_hover, side_pressed = "#D8CCBA", "#EADDCC", "#EFDBC1"
        side_selected, side_selected_text, side_accent = "#F3DFBD", "#67430E", "#A86D1E"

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

        QFrame#sidebar {{ background: {sidebar_surface}; border-right: 1px solid {side_border}; }}
        QFrame#sidebarDivider {{ background: {side_border}; }}
        QLabel#sidebarBrand {{ color: {brand}; font-size: 17px; font-weight: 700; }}
        QToolButton#sidebarToggle, QToolButton#themeToggle {{
            background: transparent; color: {sidebar_text}; border: 1px solid transparent; border-radius: 8px;
        }}
        QToolButton#versionButton {{
            color: {muted}; background: {soft}; border: 1px solid {border}; border-radius: 7px;
            padding: 2px 6px; font-size: 10px; font-weight: 700;
        }}
        QToolButton#versionButton[updateStatus="current"] {{
            background: {current_badge[0]}; color: {current_badge[1]}; border-color: {current_badge[2]};
        }}
        QToolButton#versionButton[updateStatus="available"] {{
            background: {update_badge[0]}; color: {update_badge[1]}; border-color: {update_badge[2]};
        }}
        QToolButton#sidebarToggle, QToolButton#themeToggle {{ padding: 0; }}
        QToolButton#sidebarToggle:hover, QToolButton#themeToggle:hover {{
            background: {side_hover};
        }}
        QToolButton#sidebarToggle:pressed, QToolButton#themeToggle:pressed {{
            background: {side_pressed};
        }}
        QToolButton#versionButton:hover, QToolButton#versionButton:focus,
        QToolButton#sidebarToggle:focus, QToolButton#themeToggle:focus {{
            border-color: {focus};
        }}
        QListWidget#navigation {{ background: transparent; border: 0; outline: 0; }}
        QListWidget#navigation::item {{
            border: 1px solid transparent; border-left-width: 3px; border-radius: 8px;
            color: {sidebar_text}; font-weight: 600; padding: 0 10px; margin-bottom: 3px;
        }}
        QListWidget#navigation::item:hover {{ background: {side_hover}; }}
        QListWidget#navigation::item:selected {{
            background: {side_selected}; border-left-color: {side_accent}; color: {side_selected_text};
        }}
        QListWidget#navigation::item:focus {{ border-top-color: {detail}; border-bottom-color: {detail}; }}

        QFrame#pageHeader {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {card}, stop:1 {title_edge});
            border: 1px solid {border}; border-radius: 15px;
        }}
        QLabel#pageTitle {{ font-size: 29px; font-weight: 700; }}
        QLabel#pageSubtitle, QLabel#muted {{ color: {muted}; }}
        QLabel#pageSubtitle {{ font-size: 14px; }}
        QLabel#sectionTitle {{ font-size: 17px; font-weight: 700; }}
        QLabel#aiPageStatus {{
            color: {muted}; background: {card}; border: 1px solid {border};
            border-left: 2px solid {detail}; border-radius: 9px; padding: 7px 12px;
        }}
        QGroupBox {{
            background: {card}; border: 1px solid {border}; border-radius: 12px;
            margin-top: 11px; padding: 14px 9px 9px; font-weight: 700;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin; left: 14px; padding: 0 6px; background: {card};
        }}
        QScrollArea#assistantFormScroll QGroupBox {{
            font-size: 14px; padding: 16px 11px 11px;
        }}
        QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
            background: {field}; border: 1px solid {border}; border-radius: 7px;
            padding: 6px 9px; selection-background-color: {accent}; selection-color: {accent_ink};
        }}
        QScrollArea#assistantFormScroll QLineEdit, QScrollArea#assistantFormScroll QComboBox,
        QScrollArea#assistantFormScroll QSpinBox, QScrollArea#assistantFormScroll QDoubleSpinBox {{
            font-size: 14px; min-height: 24px; padding: 6px 10px;
        }}
        QFrame#metricCard {{
            background: {card}; border: 1px solid {border}; border-radius: 12px;
        }}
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
            background: {card}; border: 1px solid {border}; border-radius: 7px; padding: 6px 11px;
        }}
        QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {soft}; }}
        QPushButton:focus, QToolButton:focus {{ border-color: {focus}; }}
        QPushButton#primary {{ background: {accent}; color: {accent_ink}; font-weight: 700; }}
        QPushButton#primary:hover {{ background: {accent_hover}; }}
        QPushButton#primary:pressed {{ background: {pressed}; }}
        QScrollArea#assistantFormScroll QPushButton {{ min-height: 23px; }}
        QPushButton:disabled, QToolButton:disabled, QPushButton#primary:disabled {{
            background: {soft}; color: {disabled};
        }}
        QTabWidget#aiConfigTabs::pane {{ border: 0; background: transparent; top: 0; }}
        QTabWidget::pane {{ border: 1px solid {border}; background: {card}; border-radius: 9px; top: -1px; }}
        QTabBar::tab {{
            color: {muted}; background: {soft}; border-radius: 7px;
            border: 1px solid transparent; padding: 7px 13px; margin: 0 4px 4px 0;
        }}
        QTabBar::tab:hover {{ background: {hover}; }}
        QTabBar::tab:selected {{
            background: {side_selected}; color: {side_selected_text}; font-weight: 700;
            border-color: {side_accent};
        }}
        QTabBar::tab:focus {{ border-color: {focus}; }}
        QTableWidget {{
            background: {field}; gridline-color: {border}; border: 1px solid {border}; border-radius: 7px;
        }}
        QHeaderView::section {{ background: {soft}; border: 0; padding: 8px; color: {ink}; }}
        QTableWidget::item:selected {{ background: {accent}; color: {accent_ink}; }}
        QScrollArea#assistantFormScroll QScrollBar:vertical {{
            background: transparent; width: 12px; margin: 4px 0;
        }}
        QScrollArea#assistantFormScroll QScrollBar::handle:vertical {{
            background: {rail_thumb}; border: 2px solid {canvas}; border-radius: 6px; min-height: 30px;
        }}
        QScrollArea#assistantFormScroll QScrollBar::handle:vertical:hover {{ background: {rail_hover}; }}
        QScrollArea#assistantFormScroll QScrollBar::add-line:vertical,
        QScrollArea#assistantFormScroll QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollArea#assistantFormScroll QScrollBar::add-page:vertical,
        QScrollArea#assistantFormScroll QScrollBar::sub-page:vertical {{ background: transparent; }}
    """)
    apply_desktop_caption(window, dark)
