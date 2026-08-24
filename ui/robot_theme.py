"""Bảng màu, icon và QSS cho giao diện PySide6 — hỗ trợ nhiều bộ giao diện.

Toàn bộ màu của app đi qua một đối tượng :class:`Theme` duy nhất. Muốn thêm
một giao diện mới thì chỉ cần thêm một Theme vào :data:`THEMES`; QSS, icon,
toast và mấy khối HTML trong ``main_window`` đều đọc từ đó chứ không tự chế
màu riêng.

Hai bộ hiện có:

``cyber``
    Bản gốc — xanh cyan trên nền xanh navy gần đen, kiểu bảng điều khiển.

``aurora``
    Tím–hồng trên nền chàm gần đen. Bớt neon, nhiều khoảng thở, nút chính là
    một dải chuyển màu tím sang hồng.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

# Lucide-like SVG Icons. Màu nét vẽ trong chuỗi chỉ là mặc định — mọi chỗ gọi
# đều truyền màu theo theme đang dùng.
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
    # Nút đổi giao diện.
    "palette": """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#e1e2ec" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="13.5" cy="6.5" r=".5"/><circle cx="17.5" cy="10.5" r=".5"/><circle cx="8.5" cy="7.5" r=".5"/><circle cx="6.5" cy="12.5" r=".5"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/></svg>""",
}


# --------------------------------------------------------------------- theme
@dataclass(frozen=True)
class Theme:
    key: str
    name: str  # tên hiện trên nút đổi giao diện
    tagline: str  # mô tả một dòng

    bg: str  # nền sâu nhất
    bg_glow: str  # tâm của gradient nền — PHẢI đục
    surface: str  # mặt kính của thẻ/khung
    surface_solid: str  # nền đục cho hộp thoại
    panel: str  # nền của các panel nhỏ (đồng bộ, ô nhập)
    border: str
    border_soft: str

    primary: str
    primary_hover: str
    primary_fill: str  # giá trị QSS cho nền nút chính (màu phẳng hoặc gradient)
    on_primary: str  # màu chữ nằm trên nút chính
    accent: str  # màu phụ, dùng cho gradient/progress

    text: str
    text_dim: str
    text_faint: str
    divider: str

    ok: str
    warn: str
    error: str
    info: str

    toast_top: str  # nền thẻ toast, phía trên
    toast_bottom: str
    toast_ink: str  # chữ trong toast

    radius: int  # bo góc thẻ lớn
    radius_md: int
    radius_sm: int


CYBER = Theme(
    key="cyber",
    name="Cyber",
    tagline="Cyan trên nền navy — bản gốc",
    bg="#020617",
    # Màu này phải ĐỤC. Trước đây nó là rgba(6,182,212,0.15): cả nền app trở
    # thành bán trong suốt, và vì `QWidget { background: transparent }` nên
    # phía dưới không có gì tô — màn hình Home hiện ra xám bạc.
    bg_glow="#04283b",
    surface="rgba(30, 41, 59, 0.40)",
    surface_solid="#0f172a",
    panel="rgba(15, 23, 42, 0.55)",
    border="rgba(255, 255, 255, 0.10)",
    border_soft="rgba(255, 255, 255, 0.05)",
    primary="#22d3ee",
    primary_hover="#67e8f9",
    primary_fill="#22d3ee",
    on_primary="#02131a",
    accent="#a78bfa",
    text="#f8fafc",
    text_dim="#94a3b8",
    text_faint="#64748b",
    divider="#334155",
    ok="#4ade80",
    warn="#fbbf24",
    error="#f87171",
    info="#38bdf8",
    toast_top="#172236",
    toast_bottom="#0b1222",
    toast_ink="#dbe4ef",
    radius=32,
    radius_md=16,
    radius_sm=12,
)

AURORA = Theme(
    key="aurora",
    name="Aurora",
    tagline="Tím–hồng, mềm và hiện đại",
    bg="#0a0812",
    bg_glow="#241a3f",
    surface="rgba(255, 255, 255, 0.045)",
    surface_solid="#171226",
    panel="rgba(255, 255, 255, 0.035)",
    border="rgba(196, 181, 253, 0.16)",
    border_soft="rgba(196, 181, 253, 0.08)",
    primary="#a78bfa",
    primary_hover="#c4b5fd",
    # Chữ ký của bộ này: nút chính không phải một mảng màu phẳng mà là dải
    # chuyển tím sang hồng.
    primary_fill=(
        "qlineargradient(x1:0, y1:0, x2:1, y2:1,"
        " stop:0 #a78bfa, stop:0.55 #c084fc, stop:1 #f472b6)"
    ),
    on_primary="#170a26",
    accent="#f472b6",
    text="#f6f2ff",
    text_dim="#a99fc4",
    text_faint="#7b7196",
    divider="#332b4a",
    ok="#4ade9b",
    warn="#f5b44c",
    error="#fb7a92",
    info="#c4b5fd",
    toast_top="#241d3a",
    toast_bottom="#130f21",
    toast_ink="#ece6fb",
    radius=28,
    radius_md=15,
    radius_sm=11,
)

THEMES: dict[str, Theme] = {CYBER.key: CYBER, AURORA.key: AURORA}
THEME_ORDER = [CYBER.key, AURORA.key]

_PREFS_PATH = Path(__file__).resolve().parent.parent / "data" / "ui_prefs.json"


def _saved_theme_key() -> str | None:
    try:
        data = json.loads(_PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:
        # Thiếu file, JSON hỏng, không có quyền đọc — đều không phải lý do để
        # app không mở lên được. Cứ dùng mặc định.
        return None
    key = data.get("theme")
    return key if key in THEMES else None


def _default_theme_key() -> str:
    env = os.getenv("UI_THEME", "").strip().lower()
    if env in THEMES:
        return env
    return _saved_theme_key() or THEME_ORDER[0]


_active_key = _default_theme_key()


def current_theme() -> Theme:
    return THEMES[_active_key]


def next_theme() -> Theme:
    """Bộ giao diện kế tiếp trong vòng lặp — cái mà nút đổi giao diện sẽ bật."""
    index = THEME_ORDER.index(_active_key)
    return THEMES[THEME_ORDER[(index + 1) % len(THEME_ORDER)]]


def set_theme(key: str) -> Theme:
    """Đổi giao diện đang dùng và ghi nhớ lựa chọn cho lần mở sau."""
    global _active_key
    if key not in THEMES:
        return current_theme()
    _active_key = key
    try:
        _PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _PREFS_PATH.write_text(
            json.dumps({"theme": key}, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass  # không ghi được thì lần sau mở lại về mặc định, không sao
    return current_theme()


# --------------------------------------------------------------------- icons
def get_robot_pixmap(name: str, size: int = 24, color: str | None = None) -> QPixmap:
    """Icon SVG dựng thành pixmap; ``color`` ghi đè màu nét vẽ của icon."""
    if name not in ICONS_SVG:
        return QPixmap()

    svg = ICONS_SVG[name]
    if color:
        svg = re.sub(r'stroke="#[0-9a-fA-F]{3,8}"', f'stroke="{color}"', svg)
    renderer = QSvgRenderer(svg.encode("utf-8"))

    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()

    return pixmap


def get_robot_icon(name: str, size: int = 24, color: str | None = None) -> QIcon:
    pixmap = get_robot_pixmap(name, size, color)
    if pixmap.isNull():
        return QIcon()
    return QIcon(pixmap)


def theme_swatch(theme: Theme, size: int = 18) -> QPixmap:
    """Hai vòng tròn màu chồng nhau — xem trước một bộ giao diện."""
    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    radius = size * 0.34
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(theme.accent))
    painter.drawEllipse(
        int(size - 2 * radius), int(size / 2 - radius), int(2 * radius), int(2 * radius)
    )
    painter.setPen(QPen(QColor(theme.bg), 1.6))
    painter.setBrush(QColor(theme.primary))
    painter.drawEllipse(0, int(size / 2 - radius), int(2 * radius), int(2 * radius))
    painter.end()
    return pixmap


def tint(hex_color: str, alpha: float) -> str:
    """``#rrggbb`` -> chuỗi ``rgba(...)`` dùng được trong QSS."""
    colour = QColor(hex_color)
    return f"rgba({colour.red()}, {colour.green()}, {colour.blue()}, {alpha})"


# ----------------------------------------------------------------------- QSS
_QSS_TEMPLATE = """
/* Global Styles */
QWidget {
    background: transparent;
    color: %(text)s;
    font-family: "Outfit", "Inter", sans-serif;
}

QMainWindow { background-color: %(bg)s; }

#mainBackground {
    background-color: qradialgradient(cx:0.5, cy:0.3, radius:1.2, fx:0.5, fy:0.3,
                                      stop:0 %(bg_glow)s,
                                      stop:1 %(bg)s);
}

/* Home Screen Labels */
#welcomeTitle {
    font-size: 56px;
    font-weight: 900;
    color: %(text)s;
    letter-spacing: -1px;
    margin-bottom: 2px;
}

#welcomeSubtitle {
    font-size: 24px;
    font-weight: 400;
    color: %(text_dim)s;
    margin-bottom: 50px;
}

/* Action Cards (Buttons)
   Nền là gradient sáng dần lên trên chứ không phải một mảng phẳng: viền 1px ở
   DPI lẻ (125%%) rơi vào giữa hai pixel nên cạnh trên gần như biến mất, và khi
   đó chỉ còn độ tương phản của chính mặt thẻ giữ lấy đường viền. Viền cũng đậm
   hơn %(border)s dùng chung vì lý do này. */
QPushButton#actionCard {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 %(card_top)s, stop:1 %(card_bottom)s);
    border: 1px solid %(card_border)s;
    border-radius: %(radius)spx;
    padding: 0px;
    text-align: center;
}

QPushButton#actionCard:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 %(card_top_hover)s, stop:1 %(card_bottom)s);
    border: 1px solid %(primary)s;
}

QPushButton#actionCard:pressed { background: %(primary_glow)s; }

#cardTitle {
    font-size: 19px;
    font-weight: 800;
    color: %(text)s;
    letter-spacing: -0.2px;
}

#cardSubtitle { font-size: 13px; font-weight: 500; color: %(text_dim)s; }

/* View Containers — cùng lý do với thẻ ở trên: thêm một dải sáng ở mép trên
   để cạnh trên không biến mất trên màn hình có DPI lẻ. */
#viewContainer {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 %(card_top)s, stop:0.35 %(card_bottom)s,
                                stop:1 %(card_bottom)s);
    border: 1px solid %(card_border)s;
    border-radius: %(radius)spx;
}

/* Input Fields */
QLineEdit, QSpinBox {
    background-color: %(panel)s;
    border: 1px solid %(border)s;
    border-radius: %(radius_md)spx;
    padding: 14px;
    color: %(text)s;
    font-size: 15px;
}

QLineEdit:focus, QSpinBox:focus {
    border: 1px solid %(primary)s;
    background-color: %(panel_focus)s;
}

/* Standard Buttons */
QPushButton#primaryBtn {
    background: %(primary_fill)s;
    color: %(on_primary)s;
    border: none;
    border-radius: %(radius_md)spx;
    padding: 14px 28px;
    font-weight: 800;
    font-size: 15px;
}

QPushButton#primaryBtn:hover { background: %(primary_hover)s; }
QPushButton#primaryBtn:disabled {
    background: %(disabled_bg)s;
    color: %(text_faint)s;
}

QPushButton#secondaryBtn {
    background-color: %(border_soft)s;
    border: 1px solid %(border)s;
    color: %(text)s;
    border-radius: %(radius_md)spx;
    padding: 14px 28px;
    font-weight: 600;
}

QPushButton#secondaryBtn:hover {
    background-color: %(border)s;
    border: 1px solid %(text_dim)s;
}

QPushButton#secondaryBtn:disabled { color: %(text_faint)s; }

/* Nút đổi giao diện — nhỏ, nằm ở góc phải mỗi màn hình. */
QPushButton#themeBtn {
    background-color: %(border_soft)s;
    border: 1px solid %(border)s;
    color: %(text_dim)s;
    border-radius: %(radius_sm)spx;
    padding: 7px 14px;
    font-size: 12px;
    font-weight: 700;
    text-align: left;
}

QPushButton#themeBtn:hover {
    background-color: %(card_hover)s;
    border: 1px solid %(primary)s;
    color: %(text)s;
}

/* Offline-sync panel */
#syncPanel {
    background-color: %(panel)s;
    border: 1px solid %(border)s;
    border-radius: %(radius_sm)spx;
}

#syncHeadline { font-size: 12px; font-weight: 800; letter-spacing: 0.5px; }
#syncStats { color: %(text_dim)s; font-size: 12px; }

/* Hộp thoại dùng chung (thay cho QMessageBox mặc định). */
#notifyCard {
    background-color: %(surface_solid)s;
    border: 1px solid %(border)s;
    border-radius: 20px;
}

#notifyTitle { font-size: 18px; font-weight: 800; }
#notifyText { color: %(text_dim)s; font-size: 14px; }

/* Bảng hai tab của hộp thoại đồng bộ. */
QTabWidget::pane {
    border: 1px solid %(border)s;
    border-radius: 12px;
    top: -1px;
}

QTabBar::tab {
    background: %(border_soft)s;
    color: %(text_dim)s;
    padding: 8px 18px;
    margin-right: 6px;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    font-size: 12px;
    font-weight: 700;
}

QTabBar::tab:selected { background: %(primary_glow)s; color: %(text)s; }

/* Compact button — the standard secondaryBtn padding is far too
   large for a control this small and swallows the label entirely. */
QPushButton#syncScopeBtn {
    background-color: %(border_soft)s;
    border: 1px solid %(border)s;
    color: %(text_dim)s;
    border-radius: 8px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
    min-height: 0px;
}

QPushButton#syncScopeBtn:hover { background-color: %(border)s; color: %(text)s; }

QPushButton#syncScopeBtn:checked {
    background-color: %(primary_glow)s;
    border: 1px solid %(primary)s;
    color: %(primary)s;
}

/* Progress Bar */
QProgressBar {
    background-color: %(panel)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
    text-align: center;
    color: %(text)s;
    height: 12px;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                                      stop:0 %(accent)s, stop:1 %(primary)s);
    border-radius: 9px;
}

/* Labels */
#statusMsg { color: %(text_dim)s; font-size: 14px; font-weight: 500; }

#sectionHeader {
    font-size: 36px;
    font-weight: 850;
    color: %(text)s;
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

QTableWidget::item { padding: 10px; border-bottom: 1px solid %(border)s; }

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
    background: %(border)s;
    min-height: 30px;
    border-radius: 3px;
}

QScrollBar::handle:vertical:hover { background: %(primary)s; }

QPushButton#deleteBtn {
    background-color: %(error_soft)s;
    color: %(error)s;
    border: 1px solid %(error_border)s;
    border-radius: 12px;
    padding: 8px 18px;
    font-weight: 700;
}

QPushButton#deleteBtn:hover { background-color: %(error)s; color: %(bg)s; }
"""


def build_qss(theme: Theme | None = None) -> str:
    """Dựng stylesheet cho một bộ giao diện."""
    theme = theme or current_theme()
    values = {
        **{
            field: getattr(theme, field)
            for field in theme.__dataclass_fields__  # type: ignore[attr-defined]
        },
        "card_hover": tint(theme.primary, 0.08),
        "primary_glow": tint(theme.primary, 0.20),
        # Mặt thẻ: sáng ở trên, chìm dần xuống dưới.
        "card_top": tint(theme.text, 0.085),
        "card_top_hover": tint(theme.primary, 0.16),
        "card_bottom": tint(theme.text, 0.028),
        "card_border": tint(theme.text, 0.20),
        "panel_focus": tint(theme.bg, 1.0),
        "disabled_bg": tint(theme.text_faint, 0.18),
        "error_soft": tint(theme.error, 0.12),
        "error_border": tint(theme.error, 0.32),
    }
    return _QSS_TEMPLATE % values


# Tương thích ngược: vài chỗ cũ import hằng số này.
ROBOT_STYLE = build_qss(current_theme())

__all__ = [
    "AURORA",
    "CYBER",
    "ICONS_SVG",
    "ROBOT_STYLE",
    "THEMES",
    "THEME_ORDER",
    "Theme",
    "build_qss",
    "current_theme",
    "get_robot_icon",
    "get_robot_pixmap",
    "next_theme",
    "replace",
    "set_theme",
    "theme_swatch",
    "tint",
]
