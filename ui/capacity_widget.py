from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout, QHBoxLayout
from PySide6.QtCore import Qt, Signal, QObject, QUrl
from PySide6.QtGui import QColor, QFont

class CapacitySignal(QObject):
    updated = Signal(dict)

class CapacityWidget(QWidget):
    """
    Widget hiển thị trạng thái capacity góc màn hình dashboard với giao diện premium kính mờ (glassmorphism).
    """
    COLORS = {
        "SAFE":     {"bg": "rgba(34, 211, 238, 0.1)", "border": "rgba(34, 211, 238, 0.3)", "text": "#22d3ee", "dot": "●"}, # Cyan / Theme match
        "WARNING":  {"bg": "rgba(250, 204, 21, 0.1)", "border": "rgba(250, 204, 21, 0.3)", "text": "#facc15", "dot": "●"}, # Yellow
        "OVERLOAD": {"bg": "rgba(244, 63, 94, 0.1)",  "border": "rgba(244, 63, 94, 0.3)",  "text": "#f43f5e", "dot": "●"}, # Rose
    }
    LABELS = {
        "SAFE":     "Không gian tiêu chuẩn",
        "WARNING":  "Sắp hết chỗ ngồi",
        "OVERLOAD": "Quá tải — Vui lòng nhường chỗ",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._signal = CapacitySignal()
        self._signal.updated.connect(self._on_update)

        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(20, 14, 20, 14)
        main_layout.setSpacing(14)

        # Indicator dot
        self._dot = QLabel()
        self._dot.setStyleSheet("font-size: 20px;")
        self._dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        # Text container
        text_layout = QVBoxLayout()
        text_layout.setSpacing(4)
        
        self._label = QLabel("Đang kết nối...")
        self._label.setObjectName("statusTitle")
        self._label.setStyleSheet("font-weight: 800; font-size: 15px; letter-spacing: 0.5px;")
        
        self._detail = QLabel("Đang đồng bộ dữ liệu")
        self._detail.setStyleSheet("color: #94a3b8; font-size: 13px; font-weight: 500;")

        text_layout.addWidget(self._label)
        text_layout.addWidget(self._detail)
        
        main_layout.addWidget(self._dot, alignment=Qt.AlignmentFlag.AlignTop)
        main_layout.addLayout(text_layout)
        
        self.setFixedWidth(340)
        self.setFixedHeight(75)
        
        self._set_style("SAFE")

        self._effect = None
        try:
            from PySide6.QtMultimedia import QSoundEffect
            self._effect = QSoundEffect()
            self._effect.setSource(QUrl.fromLocalFile("assets/alert.wav"))
        except Exception:
            pass

    def _set_style(self, status):
        theme = self.COLORS.get(status, self.COLORS["SAFE"])
        self.setStyleSheet(f"""
            CapacityWidget {{
                background-color: {theme['bg']};
                border: 1px solid {theme['border']};
                border-radius: 18px;
            }}
            QLabel#statusTitle {{
                color: {theme['text']};
            }}
        """)
        self._dot.setText(theme["dot"])
        self._dot.setStyleSheet(f"color: {theme['text']}; font-size: 18px;")

    def notify(self, data: dict):
        self._signal.updated.emit(data)

    def _on_update(self, data: dict):
        status = data.get("status", "SAFE")
        future = data.get("future_count", 0)
        current = data.get("current_count", 0)
        max_cap = data.get("max_capacity", 20)

        self._label.setText(self.LABELS.get(status, self.LABELS["SAFE"]))
        self._detail.setText(f"{current} hiện tại  ·  Dự báo: {future} / {max_cap}")

        self._set_style(status)

        if status == "OVERLOAD":
            self._play_alert()

    def _play_alert(self):
        if self._effect:
            try:
                if not self._effect.isPlaying():
                    self._effect.play()
            except Exception:
                pass
