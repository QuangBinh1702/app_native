from PySide6.QtGui import QIcon, QPixmap, QPainter
from PySide6.QtCore import QSize, Qt
from PySide6.QtSvg import QSvgRenderer
import base64
import re

# Lucide-like SVG Icons (Teal color)
ICONS_SVG = {
    "user_plus": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#4fdbc8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/></svg>""",
    "fingerprint": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#4fdbc8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12a10 10 0 0 1 20 0"/><path d="M7 10a5 5 0 0 1 10 0"/><path d="M12 21v-4"/><path d="M8 21a10 10 0 0 0 8 0"/><path d="M12 11V7"/><path d="M12 3v1"/></svg>""",
    "users": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#4fdbc8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>""",
    "arrow_left": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#e1e2ec" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/></svg>""",
    "trash": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#ffb4ab" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/></svg>""",
    "refresh": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#e1e2ec" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>""",
    # Tam giác cảnh báo cho màn hình nghi ngờ giả mạo. Vẽ bằng SVG chứ không
    # dùng emoji: RK3588S thường không có font emoji nên ⚠️ sẽ ra ô vuông.
    "alert": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#f87171" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" x2="12" y1="9" y2="13"/><line x1="12" x2="12.01" y1="17" y2="17"/></svg>""",
    # Bộ icon cho thông báo: thành công / lỗi / thông tin / mất mạng / đang gửi.
    "check": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#4ade80" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>""",
    "error": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#f87171" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" x2="9" y1="9" y2="15"/><line x1="9" x2="15" y1="9" y2="15"/></svg>""",
    "info": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="16" y2="12"/><line x1="12" x2="12.01" y1="8" y2="8"/></svg>""",
    "offline": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#fbbf24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m2 2 20 20"/><path d="M5.78 5.78A7 7 0 0 0 9 19h8.5a4.5 4.5 0 0 0 1.3-.19"/><path d="M21.53 16.5A4.5 4.5 0 0 0 17.5 10h-1.79A7 7 0 0 0 10 5.07"/></svg>""",
    "sending": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>""",
}

def get_robot_pixmap(name: str, size: int = 24, color: str | None = None) -> QPixmap:
    """Icon SVG dựng thành pixmap; ``color`` ghi đè màu nét vẽ của icon."""
    if name not in ICONS_SVG:
        return QPixmap()

    svg = ICONS_SVG[name]
    if color:
        svg = re.sub(r'stroke="#[0-9a-fA-F]{3,8}"', f'stroke="{color}"', svg)
    svg_data = svg.encode('utf-8')
    renderer = QSvgRenderer(svg_data)

    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()

    return pixmap


def get_robot_icon(name: str, size: int = 24) -> QIcon:
    pixmap = get_robot_pixmap(name, size)
    if pixmap.isNull():
        return QIcon()
    return QIcon(pixmap)

"""Robot/Innovation Space design tokens and QSS for PySide6."""

ROBOT_COLORS = {
    "bg_dark": "#020617",  # Deep Slate Navy
    # Màu này phải ĐỤC. Trước đây nó là rgba(6,182,212,0.15): cả nền app trở
    # thành bán trong suốt, và vì `QWidget { background: transparent }` ở trên
    # nên phía dưới không có gì tô — màn hình Home hiện ra xám bạc thay vì xanh
    # đen. Đây chính là màu cũ đã trộn sẵn trên nền #020617.
    "bg_radial_start": "#04283b",
    "primary": "#22d3ee",  # Cyan 400
    "primary_hover": "#67e8f9",
    "primary_glow": "rgba(34, 211, 238, 0.25)",
    "text_main": "#f8fafc",
    "text_dim": "#94a3b8",
    "glass_bg": "rgba(30, 41, 59, 0.4)",
    "glass_border": "rgba(255, 255, 255, 0.1)",
    "card_hover": "rgba(34, 211, 238, 0.06)",
    "accent_purple": "#a78bfa",
    "error": "#fb7185",
    "success": "#34d399",
}

ROBOT_STYLE = """
/* Global Styles */
QWidget {
    background: transparent;
    color: %(text_main)s;
    font-family: "Outfit", "Inter", sans-serif;
}

QMainWindow {
    background-color: %(bg_dark)s;
}

/* Background with Radial Gradient Simulation */
#mainBackground {
    background-color: qradialgradient(cx:0.5, cy:0.3, radius:1.2, fx:0.5, fy:0.3, 
                                      stop:0 %(bg_radial_start)s, 
                                      stop:1 %(bg_dark)s);
}

/* Home Screen Labels */
#welcomeTitle {
    font-size: 56px;
    font-weight: 900;
    color: %(text_main)s;
    letter-spacing: -1px;
    margin-bottom: 2px;
}

#welcomeSubtitle {
    font-size: 24px;
    font-weight: 400;
    color: %(text_dim)s;
    margin-bottom: 50px;
}

/* Action Cards (Buttons) */
QPushButton#actionCard {
    background-color: %(glass_bg)s;
    border: 1px solid %(glass_border)s;
    border-radius: 32px;
    padding: 30px;
    font-size: 18px;
    font-weight: 700;
    color: %(text_main)s;
    text-align: center;
}

QPushButton#actionCard:hover {
    background-color: %(card_hover)s;
    border: 1px solid %(primary)s;
    margin-top: -5px; /* Subtle lift effect */
}

QPushButton#actionCard:pressed {
    background-color: %(primary_glow)s;
}

/* View Containers */
#viewContainer {
    background-color: %(glass_bg)s;
    border: 1px solid %(glass_border)s;
    border-radius: 32px;
}

/* Input Fields */
QLineEdit, QSpinBox {
    background-color: rgba(15, 23, 42, 0.8);
    border: 1px solid %(glass_border)s;
    border-radius: 16px;
    padding: 14px;
    color: %(text_main)s;
    font-size: 15px;
}

QLineEdit:focus, QSpinBox:focus {
    border: 1px solid %(primary)s;
    background-color: rgba(15, 23, 42, 1.0);
}

/* Standard Buttons */
QPushButton#primaryBtn {
    background-color: %(primary)s;
    color: %(bg_dark)s;
    border-radius: 16px;
    padding: 14px 28px;
    font-weight: 800;
    font-size: 15px;
}

QPushButton#primaryBtn:hover {
    background-color: %(primary_hover)s;
}

QPushButton#secondaryBtn {
    background-color: rgba(255, 255, 255, 0.05);
    border: 1px solid %(glass_border)s;
    color: %(text_main)s;
    border-radius: 16px;
    padding: 14px 28px;
    font-weight: 600;
}

QPushButton#secondaryBtn:hover {
    background-color: rgba(255, 255, 255, 0.1);
    border: 1px solid %(text_dim)s;
}

/* Phản hồi của thao tác vừa bấm giờ là toast nổi (ui/toast.py) — thẻ đó tự vẽ
   bằng QPainter nên không có QSS ở đây. */

/* Offline-sync panel */
#syncPanel {
    background-color: rgba(15, 23, 42, 0.45);
    border: 1px solid %(glass_border)s;
    border-radius: 14px;
}

#syncHeadline {
    font-size: 12px;
    font-weight: 800;
    letter-spacing: 0.5px;
}

#syncStats {
    color: %(text_dim)s;
    font-size: 12px;
}

/* Hộp thông báo dùng chung (thay cho QMessageBox mặc định). */
#notifyCard {
    background-color: rgba(15, 23, 42, 0.96);
    border: 1px solid %(glass_border)s;
    border-radius: 20px;
}

#notifyTitle {
    font-size: 18px;
    font-weight: 800;
}

#notifyText {
    color: %(text_dim)s;
    font-size: 14px;
}

/* Bảng hai tab của hộp thoại đồng bộ. */
QTabWidget::pane {
    border: 1px solid rgba(148, 163, 184, 0.18);
    border-radius: 12px;
    top: -1px;
}

QTabBar::tab {
    background: rgba(148, 163, 184, 0.10);
    color: %(text_dim)s;
    padding: 8px 18px;
    margin-right: 6px;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    font-size: 12px;
    font-weight: 700;
}

QTabBar::tab:selected {
    background: rgba(34, 211, 238, 0.18);
    color: %(text_main)s;
}

/* Compact button — the standard secondaryBtn padding is far too
   large for a control this small and swallows the label entirely. */
QPushButton#syncScopeBtn {
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid %(glass_border)s;
    color: %(text_dim)s;
    border-radius: 8px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
    min-height: 0px;
}

QPushButton#syncScopeBtn:hover {
    background-color: rgba(255, 255, 255, 0.09);
    color: %(text_main)s;
}

QPushButton#syncScopeBtn:checked {
    background-color: %(primary_glow)s;
    border: 1px solid %(primary)s;
    color: %(primary)s;
}

/* Progress Bar */
QProgressBar {
    background-color: rgba(15, 23, 42, 0.5);
    border: 1px solid %(glass_border)s;
    border-radius: 10px;
    text-align: center;
    color: white;
    height: 12px;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %(accent_purple)s, stop:1 %(primary)s);
    border-radius: 9px;
}

/* Labels */
#statusMsg {
    color: %(text_dim)s;
    font-size: 14px;
    font-weight: 500;
}

#sectionHeader {
    font-size: 36px;
    font-weight: 850;
    color: %(text_main)s;
    letter-spacing: -0.5px;
}

/* Table Widget */
QTableWidget {
    background-color: transparent;
    border: none;
    gridline-color: transparent;
    selection-background-color: %(card_hover)s;
    selection-color: %(primary)s;
}

QTableWidget::item {
    padding: 10px;
    border-bottom: 1px solid %(glass_border)s;
}

QHeaderView::section {
    background-color: transparent;
    color: %(text_dim)s;
    padding: 15px;
    border: none;
    font-weight: 800;
    text-transform: uppercase;
    font-size: 11px;
    letter-spacing: 1px;
}

QScrollBar:vertical {
    border: none;
    background: transparent;
    width: 6px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 0.1);
    min-height: 30px;
    border-radius: 3px;
}

QScrollBar::handle:vertical:hover {
    background: %(primary)s;
}

QPushButton#deleteBtn {
    background-color: rgba(251, 113, 133, 0.1);
    color: %(error)s;
    border: 1px solid rgba(251, 113, 133, 0.3);
    border-radius: 12px;
    padding: 8px 18px;
    font-weight: 700;
}

QPushButton#deleteBtn:hover {
    background-color: %(error)s;
    color: white;
}
""" % ROBOT_COLORS
