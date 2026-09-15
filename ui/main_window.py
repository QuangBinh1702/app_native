import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from typing import Any

import cv2
from PySide6.QtCore import QRect, QSize, Qt, QThread, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QGuiApplication,
    QImage,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpacerItem,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import config.settings as settings
from face_controller import FaceController
from module.registration_worker import RegistrationWorker
from ui.robot_theme import (
    Theme,
    build_qss,
    current_theme,
    get_robot_icon,
    get_robot_pixmap,
    next_theme,
    set_theme,
    theme_swatch,
    tint,
)
from ui.toast import ToastManager


class MainWindow(QWidget):
    # Thứ tự các trang trong QStackedWidget.
    _HOME_VIEW_INDEX = 0
    _REGISTER_VIEW_INDEX = 1
    _ATTENDANCE_VIEW_INDEX = 2

    # Bảng trạng thái đồng bộ offline cạnh camera. Tắt vì người đứng điểm danh
    # không cần đọc nó: mất mạng thì bản ghi vẫn được lưu và tự gửi lại, còn
    # toast lúc check-in đã báo "lưu trên máy" rồi. Đặt True để hiện lại bảng
    # (kèm nút "Chi tiết" và vòng cập nhật 2 giây).
    SHOW_SYNC_PANEL = False

    def __init__(self, controller: FaceController):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("HR Robot - Innovation Space")
        self._apply_screen_sizing()

        # Những widget không lấy màu qua QSS được — icon SVG, ảnh, khối HTML —
        # đăng ký một hàm tô lại vào đây; đổi giao diện là gọi hết một lượt.
        self._themed: list[Any] = []
        self._theme_buttons: list[QPushButton] = []
        self.setStyleSheet(build_qss(current_theme()))

        # Main Container with Background
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)

        self.bg_frame = QFrame()
        self.bg_frame.setObjectName("mainBackground")
        self.bg_layout = QVBoxLayout(self.bg_frame)
        self.main_layout.addWidget(self.bg_frame)

        # Stacked Widget for Views
        self.stack = QStackedWidget()
        self.bg_layout.addWidget(self.stack)

        self._preview_seq = -1
        self._preview_label = None
        # Kết quả Identify gần nhất, giữ lại để vẽ lại được khối chữ danh tính
        # bằng bảng màu mới khi người dùng đổi giao diện giữa chừng.
        self._last_identify: dict | None = None
        self._spoof_percent: float | None = None

        # Toast nổi lên trên mọi trang: thông báo phải thấy được dù đang ở màn
        # hình nào, và không được đẩy layout của trang đang mở.
        self.toasts = ToastManager(self)

        # Initialize Views
        self._init_home_view()
        self._init_register_view()
        self._init_attendance_view()
        self._init_manage_members_view()

        # Mỗi lần rời hoặc mở lại màn hình check-in/check-out là một lượt mới:
        # kết quả Identify của người trước phải biến mất.
        self.stack.currentChanged.connect(self._on_view_changed)

        # Shared Logic State
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="native-ai"
        )
        # Separate lane: a stalled HTTP check-in must not sit behind an
        # Identify job (and vice versa) in the single-worker AI executor.
        self._net_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="native-net"
        )
        self._identify_future: Future | None = None
        self._attendance_future: Future | None = None
        self._attendance_title = "Attendance"
        # Thao tác check-in/out đang chờ nhận diện xong: (nhãn, hàm gọi).
        self._pending_attendance: tuple[str, Any] | None = None
        self._reg_thread: QThread | None = None
        self._reg_worker: RegistrationWorker | None = None

        # Timers
        self._preview_timer = QTimer(self)
        self._preview_timer.timeout.connect(self._update_preview)
        self._preview_timer.start(33)

        self._worker_timer = QTimer(self)
        self._worker_timer.timeout.connect(self._poll_worker_results)
        self._worker_timer.start(40)

        self._sync_status_timer = QTimer(self)
        self._sync_status_timer.timeout.connect(self._update_sync_status)
        # 2 s, not 1 s: this reads SQLite on the GUI thread and the panel only
        # ever changes on a check-in or a sync tick, neither of which is fast.
        # Panel đang ẩn thì không chạy vòng này: mỗi nhịp là một lần đọc SQLite
        # trên GUI thread, trên RK3588S đó là chi phí thật cho thứ không ai thấy.
        if self.SHOW_SYNC_PANEL:
            self._sync_status_timer.start(2000)
            self._update_sync_status()

        # Current Camera Target
        self.active_camera_label = None

        self._apply_responsive_metrics()

    # ----------------------------------------------------------- giao diện
    def _register_themed(self, retint) -> None:
        """Ghi nhận một hàm tô màu lại và chạy nó ngay với giao diện hiện tại."""
        self._themed.append(retint)
        retint(current_theme())

    def _retint_spoof_icon(self, theme: Theme) -> None:
        self.att_status_icon.setPixmap(get_robot_pixmap("alert", 30, theme.error))
        self.att_status_icon.setStyleSheet(
            f"background-color: {tint(theme.error, 0.14)};"
            f" border: 1px solid {tint(theme.error, 0.35)};"
            f" border-radius: 18px;"
        )

    def _themed_icon(
        self, button: QPushButton, icon_name: str, size: int, token: str = "primary"
    ) -> None:
        """Gắn icon cho nút và tô lại mỗi khi đổi giao diện.

        Icon là SVG có màu nét vẽ nằm ngay trong chuỗi, QSS không với tới được,
        nên phải dựng lại pixmap bằng màu mới.
        """
        self._register_themed(
            lambda theme, b=button, n=icon_name, s=size, k=token: b.setIcon(
                get_robot_icon(n, s, getattr(theme, k))
            )
        )

    def _theme_button(self) -> QPushButton:
        """Nút đổi giao diện — mỗi màn hình một cái, cùng chung một trạng thái."""
        button = QPushButton()
        button.setObjectName("themeBtn")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setIconSize(QSize(18, 18))
        button.clicked.connect(self._toggle_theme)
        self._theme_buttons.append(button)
        self._refresh_theme_buttons()
        return button

    def _refresh_theme_buttons(self) -> None:
        # Nút luôn nói tên bộ SẮP bật, không phải bộ đang dùng: người ta bấm nó
        # để lấy cái gì thì hiện cái đó.
        nxt = next_theme()
        for button in self._theme_buttons:
            button.setText(f"  {nxt.name}")
            button.setIcon(QIcon(theme_swatch(nxt, 18)))
            button.setToolTip(f"Đổi giao diện: {nxt.name} — {nxt.tagline}  (F2)")

    def _toggle_theme(self) -> None:
        theme = set_theme(next_theme().key)
        self._apply_theme()
        self._toast(
            "info",
            f"Đã chuyển sang giao diện <b>{theme.name}</b> · {theme.tagline}",
            title="GIAO DIỆN",
            timeout_ms=4000,
            key="theme",
        )

    def _apply_theme(self) -> None:
        """Vẽ lại toàn bộ giao diện bằng bảng màu đang chọn."""
        theme = current_theme()
        self.setStyleSheet(build_qss(theme))
        self._refresh_theme_buttons()
        for retint in self._themed:
            retint(theme)
        # Mấy khối chữ dựng bằng HTML mang màu trong chính chuỗi của chúng, nên
        # phải dựng lại chứ stylesheet mới không với tới được.
        self._redraw_identity_panel()
        self._update_sync_status()
        self.toasts.refresh_theme()
        # Danh sách thành viên có nút xoá mang icon riêng; chỉ nạp lại khi đang
        # đứng ở trang đó, mở lại trang lúc nào cũng tự nạp.
        if self.stack.currentIndex() == 3:
            self._load_members_list()

    # ------------------------------------------------------------ thông báo
    # icon + tên trường màu trong Theme — dùng chung cho hộp thoại và toast để
    # mọi thông báo trong app trông như cùng một hệ.
    _NOTIFY_KINDS = {
        "ok": ("check", "ok"),
        "error": ("error", "error"),
        "warn": ("alert", "warn"),
        "info": ("info", "info"),
    }

    @staticmethod
    def _tint(hex_color: str, alpha: float) -> str:
        return tint(hex_color, alpha)

    @staticmethod
    def _kind_colour(kind: str) -> tuple[str, str]:
        """(tên icon, mã màu) cho một loại thông báo, theo giao diện hiện tại."""
        icon, token = MainWindow._NOTIFY_KINDS.get(
            kind, MainWindow._NOTIFY_KINDS["info"]
        )
        return icon, getattr(current_theme(), token)

    def _icon_badge(self, icon_name: str, colour: str, size: int = 56) -> QLabel:
        """Icon đặt trong khung bo tròn nền cùng tông — mô-típ dùng lại nhiều chỗ."""
        badge = QLabel()
        badge.setPixmap(get_robot_pixmap(icon_name, int(size * 0.54), colour))
        badge.setFixedSize(size, size)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"background-color: {self._tint(colour, 0.14)};"
            f" border: 1px solid {self._tint(colour, 0.35)};"
            f" border-radius: {size // 3}px;"
        )
        return badge

    def _build_notify_dialog(
        self, kind: str, title: str, message: str
    ) -> tuple[QDialog, QHBoxLayout]:
        icon_name, colour = self._kind_colour(kind)
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setStyleSheet(build_qss(current_theme()))
        dialog.setMinimumWidth(460)

        shell = QVBoxLayout(dialog)
        shell.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("notifyCard")
        shell.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(26, 24, 26, 20)
        layout.setSpacing(20)

        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(self._icon_badge(icon_name, colour), 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(6)
        heading = QLabel(title)
        heading.setObjectName("notifyTitle")
        heading.setStyleSheet(f"color: {colour};")
        body = QLabel(message)
        body.setObjectName("notifyText")
        body.setWordWrap(True)
        text_col.addWidget(heading)
        text_col.addWidget(body)
        row.addLayout(text_col, 1)
        layout.addLayout(row)

        button_row = QHBoxLayout()
        button_row.addStretch()
        layout.addLayout(button_row)
        return dialog, button_row

    def _toast(
        self,
        kind: str,
        text: str,
        *,
        title: str | None = None,
        caption: str | None = None,
        timeout_ms: int | None = None,
        image_jpeg: bytes | None = None,
        key: str | None = "attendance",
    ):
        """Thông báo nổi. Cùng ``key`` thì thay tại chỗ thay vì xếp chồng.

        Một lượt điểm danh đi qua "đang nhận diện" → "đang gửi" → "thành công";
        ba thẻ riêng cho ba bước ấy chỉ làm màn hình đầy lên. Dùng chung một
        key, thẻ tự đổi nội dung ngay tại chỗ.
        """
        return self.toasts.show(
            kind,
            text,
            title=title,
            caption=caption,
            timeout_ms=timeout_ms,
            image_jpeg=image_jpeg,
            key=key,
        )

    def _notify(self, kind: str, title: str, message: str) -> None:
        """Thông báo không chặn — thay cho QMessageBox.information/warning.

        Máy chạy ở chế độ kiosk trên màn cảm ứng: một hộp thoại phải bấm "Đã
        hiểu" mới đi tiếp được chặn luôn cả người tiếp theo đang xếp hàng, nên
        thông báo một chiều đi bằng toast, chỉ còn câu hỏi xác nhận
        (``_confirm``) là giữ dạng hộp thoại.
        """
        self._toast(kind, message, title=title, key=None)

    def _confirm(
        self,
        title: str,
        message: str,
        *,
        confirm_text: str = "Đồng ý",
        danger: bool = False,
    ) -> bool:
        """Hỏi xác nhận. Trả về True nếu người dùng chọn nút khẳng định."""
        dialog, button_row = self._build_notify_dialog(
            "warn" if danger else "info", title, message
        )
        btn_cancel = QPushButton("Huỷ")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(dialog.reject)
        btn_ok = QPushButton(confirm_text)
        btn_ok.setObjectName("deleteBtn" if danger else "primaryBtn")
        btn_ok.setMinimumWidth(140)
        btn_ok.clicked.connect(dialog.accept)
        button_row.addWidget(btn_cancel)
        button_row.addWidget(btn_ok)
        return dialog.exec() == QDialog.DialogCode.Accepted

    # ---------------------------------------------------------------- window
    # Kích thước "vừa vặn nhất" phụ thuộc màn hình đang cắm: màn RK3588S ngoài
    # hiện trường không giống màn hình máy phát triển, nên mọi con số ở đây đều
    # lấy từ QScreen chứ không hard-code.
    def _current_screen(self):
        return self.screen() or QGuiApplication.primaryScreen()

    def _apply_screen_sizing(self) -> None:
        screen = self._current_screen()
        if screen is None:
            self.resize(1200, 800)
            return

        available = screen.availableGeometry()
        # Minimum 1000x700 có thể lớn hơn cả màn hình nhỏ/xoay dọc, khiến cửa sổ
        # bị đẩy tràn ra ngoài. Kẹp lại theo màn hình thật.
        self.setMinimumSize(
            QSize(
                min(1000, max(640, available.width())),
                min(700, max(480, available.height())),
            )
        )
        # Kích thước khi người dùng bấm thu nhỏ (bỏ maximize/fullscreen): giữ
        # đúng 1200x800 như trước đây, chỉ thu lại nếu màn hình bé hơn. Việc mở
        # app to hết màn hình do showMaximized()/showFullScreen() lo.
        restore = QSize(
            min(1200, available.width()), min(800, available.height())
        )
        self.resize(restore)
        self.move(
            available.left() + (available.width() - restore.width()) // 2,
            available.top() + (available.height() - restore.height()) // 2,
        )

    # Cỡ chữ và cỡ thẻ ở màn hình chính tính theo chiều cao cửa sổ. Màn hình
    # hiện trường của RK3588S có thể chỉ 1024x600: để nguyên 56px cho tiêu đề
    # và 220px cho thẻ là ba thẻ bị đẩy tụt xuống dưới mép màn hình.
    def _apply_responsive_metrics(self) -> None:
        cards = getattr(self, "home_cards", None)
        if not cards:
            return
        height = max(360, self.height())

        def clamp(low: int, value: float, high: int) -> int:
            return int(max(low, min(high, value)))

        title_font = self.home_title.font()
        title_font.setPixelSize(clamp(30, height * 0.062, 56))
        title_font.setWeight(QFont.Weight.Black)
        self.home_title.setFont(title_font)

        subtitle_font = self.home_subtitle.font()
        subtitle_font.setPixelSize(clamp(15, height * 0.028, 24))
        self.home_subtitle.setFont(subtitle_font)

        card_height = clamp(172, height * 0.27, 232)
        for card in cards:
            card.setFixedHeight(card_height)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_responsive_metrics()

    def show_scaled_to_screen(self) -> None:
        """Mở app ở kích thước lớn nhất của màn hình đang dùng.

        UI_WINDOW_MODE=fullscreen cho chế độ kiosk (không thanh tiêu đề);
        mặc định là maximized. F11 đổi qua lại, Esc thoát fullscreen.
        """
        self._apply_screen_sizing()
        if getattr(settings, "UI_WINDOW_MODE", "maximized") == "fullscreen":
            self.showFullScreen()
        else:
            self.showMaximized()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_F11:
            if self.isFullScreen():
                self.showMaximized()
            else:
                self.showFullScreen()
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self.isFullScreen():
            self.showMaximized()
            event.accept()
            return
        if key == Qt.Key.Key_F2:
            # Ở chế độ kiosk toàn màn hình, bàn phím thường là cách duy nhất
            # nhanh hơn việc quay về Home để bấm nút.
            self._toggle_theme()
            event.accept()
            return
        super().keyPressEvent(event)

    def _init_home_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(40, 24, 40, 40)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Nút đổi giao diện chỉ có ở màn hình chính này — đây là thiết lập, đặt
        # một chỗ là đủ; ba màn hình kia giữ nguyên thanh tiêu đề cũ. Ở chế độ
        # kiosk còn có phím F2 dùng được từ bất cứ đâu.
        #
        # Nằm bên TRÁI chứ không phải góc phải: góc trên–phải là chỗ toast rơi
        # xuống (toast báo đăng ký xong hiện ngay trên màn hình này), để nút ở
        # đó thì cứ có thông báo là nút bị che.
        top_row = QHBoxLayout()
        top_row.addWidget(self._theme_button())
        top_row.addStretch()
        layout.addLayout(top_row)

        # Welcome Header
        self.home_title = QLabel("Welcome to Innovation Space")
        self.home_title.setObjectName("welcomeTitle")
        self.home_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.home_subtitle = QLabel("How can I help you today?")
        self.home_subtitle.setObjectName("welcomeSubtitle")
        self.home_subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addStretch(2)
        layout.addWidget(self.home_title)
        layout.addWidget(self.home_subtitle)
        layout.addSpacing(34)

        # Ba thẻ hành động. Trước đây chúng là QPushButton có sẵn icon + nhãn
        # hai dòng, cỡ cứng 260x220: icon nằm bên trái nhãn nên khối chữ lệch
        # hẳn về một bên, và trên màn hình rộng thì ba ô bé tí nằm giữa một
        # khoảng trống mênh mông. Giờ mỗi thẻ tự dựng layout riêng bên trong và
        # co giãn theo bề ngang cửa sổ.
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(26)
        cards_layout.addStretch(1)
        self.home_cards = [
            self._home_card(
                "user_plus",
                "Register New Member",
                "Thu ảnh mẫu, thêm người mới",
                lambda: self.stack.setCurrentIndex(self._REGISTER_VIEW_INDEX),
            ),
            self._home_card(
                "fingerprint",
                "Check in / Check out",
                "Nhận diện và ghi nhận giờ ra vào",
                lambda: self.stack.setCurrentIndex(self._ATTENDANCE_VIEW_INDEX),
            ),
            self._home_card(
                "users",
                "Manage Members",
                "Xem và xoá người đã đăng ký",
                self._go_manage_members,
            ),
        ]
        for card in self.home_cards:
            cards_layout.addWidget(card, 3)
        cards_layout.addStretch(1)

        layout.addLayout(cards_layout)
        layout.addStretch(3)

        self.stack.addWidget(view)

    def _home_card(
        self, icon_name: str, title: str, subtitle: str, on_click
    ) -> QPushButton:
        """Một thẻ ở màn hình chính: huy hiệu icon, tên, một dòng mô tả."""
        card = QPushButton()
        card.setObjectName("actionCard")
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        card.setMinimumWidth(210)
        card.setMaximumWidth(360)
        card.clicked.connect(on_click)

        inner = QVBoxLayout(card)
        inner.setContentsMargins(22, 22, 22, 22)
        inner.setSpacing(0)
        # Khối icon + chữ canh giữa theo chiều dọc: thẻ nào mô tả dài phải xuống
        # hai dòng thì vẫn cân, không bị dồn lên trên để hở một mảng trống dưới.
        inner.addStretch(1)

        badge = QLabel()
        badge.setFixedSize(76, 76)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._register_themed(
            lambda theme, b=badge, n=icon_name: self._retint_card_badge(theme, b, n)
        )
        inner.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
        inner.addSpacing(18)

        name = QLabel(title)
        name.setObjectName("cardTitle")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setWordWrap(True)
        inner.addWidget(name)
        inner.addSpacing(7)

        note = QLabel(subtitle)
        note.setObjectName("cardSubtitle")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setWordWrap(True)
        inner.addWidget(note)
        inner.addStretch(1)

        # Con trỏ và cú bấm phải rơi vào chính cái nút, không phải mấy nhãn
        # nằm trên nó — nếu không thì bấm trúng chữ là không ăn.
        for child in (badge, name, note):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return card

    @staticmethod
    def _retint_card_badge(theme: Theme, badge: QLabel, icon_name: str) -> None:
        badge.setPixmap(get_robot_pixmap(icon_name, 36, theme.primary))
        badge.setStyleSheet(
            f"background-color: {tint(theme.primary, 0.13)};"
            f" border: 1px solid {tint(theme.primary, 0.30)};"
            f" border-radius: 26px;"
        )

    def _init_register_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(50, 40, 50, 40)

        # Header
        header_layout = QHBoxLayout()
        back_btn = QPushButton(" Back")
        back_btn.setObjectName("secondaryBtn")
        back_btn.clicked.connect(self._go_home)
        self._themed_icon(back_btn, "arrow_left", 16, "text")

        title = QLabel("Member Registration")
        title.setObjectName("sectionHeader")

        header_layout.addWidget(back_btn)
        header_layout.addSpacing(20)
        header_layout.addWidget(title)
        header_layout.addStretch()
        layout.addLayout(header_layout)
        layout.addSpacing(30)

        # Content
        content = QFrame()
        content.setObjectName("viewContainer")
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(30, 30, 30, 30)
        content_layout.setSpacing(40)

        # Left: Camera
        cam_frame = QFrame()
        cam_frame.setStyleSheet("background: transparent; border-radius: 24px;")
        cam_layout = QVBoxLayout(cam_frame)
        cam_layout.setContentsMargins(0, 0, 0, 0)
        self.reg_cam_label = QLabel("Camera Active")
        self.reg_cam_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reg_cam_label.setMinimumSize(480, 360)
        cam_layout.addWidget(self.reg_cam_label)
        content_layout.addWidget(cam_frame, stretch=3)

        # Right: Form
        form_layout = QVBoxLayout()
        form_layout.setSpacing(15)

        form_layout.addWidget(QLabel("USER ID"))
        self.user_id_edit = QLineEdit()
        self.user_id_edit.setPlaceholderText("Enter ID")
        form_layout.addWidget(self.user_id_edit)

        form_layout.addWidget(QLabel("FULL NAME"))
        self.user_name_edit = QLineEdit()
        self.user_name_edit.setPlaceholderText("Enter legal name")
        form_layout.addWidget(self.user_name_edit)

        form_layout.addWidget(QLabel("SAMPLES"))
        self.sample_count_spin = QSpinBox()
        self.sample_count_spin.setRange(1, 100)
        self.sample_count_spin.setValue(settings.REGISTRATION_TARGET_SAMPLES)
        form_layout.addWidget(self.sample_count_spin)

        form_layout.addStretch()

        self.btn_register = QPushButton("START REGISTRATION")
        self.btn_register.setObjectName("primaryBtn")
        self.btn_register.setFixedHeight(50)
        self.btn_register.clicked.connect(self._on_register_toggle)
        form_layout.addWidget(self.btn_register)

        self.register_progress = QProgressBar()
        form_layout.addWidget(self.register_progress)

        self.reg_status_label = QLabel("Ready to initialize identity sequence.")
        self.reg_status_label.setObjectName("statusMsg")
        self.reg_status_label.setWordWrap(True)
        form_layout.addWidget(self.reg_status_label)

        content_layout.addLayout(form_layout, stretch=2)
        layout.addWidget(content)

        self.stack.addWidget(view)

    def _init_attendance_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(50, 40, 50, 40)

        # Header
        header_layout = QHBoxLayout()
        back_btn = QPushButton(" Back")
        back_btn.setObjectName("secondaryBtn")
        back_btn.clicked.connect(self._go_home)
        self._themed_icon(back_btn, "arrow_left", 16, "text")

        title = QLabel("Check in / Check out")
        title.setObjectName("sectionHeader")

        header_layout.addWidget(back_btn)
        header_layout.addSpacing(20)
        header_layout.addWidget(title)
        header_layout.addStretch()
        layout.addLayout(header_layout)
        layout.addSpacing(30)

        # Content
        content = QFrame()
        content.setObjectName("viewContainer")
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(30, 30, 30, 30)
        content_layout.setSpacing(40)

        # Left: Camera
        cam_frame = QFrame()
        cam_frame.setStyleSheet("background: transparent; border-radius: 24px;")
        cam_layout = QVBoxLayout(cam_frame)
        cam_layout.setContentsMargins(0, 0, 0, 0)
        self.att_cam_label = QLabel("Camera Active")
        self.att_cam_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.att_cam_label.setMinimumSize(640, 480)
        cam_layout.addWidget(self.att_cam_label)
        content_layout.addWidget(cam_frame, stretch=4)

        # Right: Actions
        actions_layout = QVBoxLayout()
        actions_layout.setSpacing(20)

        # 1. Ai vừa được nhận diện — giữ nguyên cho tới lần Identify kế tiếp.
        status_row = QHBoxLayout()
        status_row.setSpacing(16)
        status_row.setContentsMargins(0, 0, 0, 0)

        # Icon cảnh báo, chỉ hiện khi nghi ngờ giả mạo. Đặt trong một "badge"
        # nền đỏ nhạt và canh giữa theo chiều dọc của khối chữ — icon trần,
        # nét mảnh đứng cạnh dòng tiêu đề 24px trông lạc lõng.
        self.att_status_icon = QLabel()
        self.att_status_icon.setFixedSize(56, 56)
        self.att_status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.att_status_icon.hide()
        self._register_themed(self._retint_spoof_icon)
        status_row.addWidget(
            self.att_status_icon, alignment=Qt.AlignmentFlag.AlignVCenter
        )

        self.att_status_label = QLabel("Scanning for credentials...")
        self.att_status_label.setObjectName("statusMsg")
        self.att_status_label.setWordWrap(True)
        self.att_status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        status_row.addWidget(self.att_status_label, stretch=1)
        actions_layout.addLayout(status_row)

        # 2. Kết quả của thao tác vừa bấm giờ đi bằng toast nổi ở góc trên–phải
        # (xem ui/toast.py), không còn khối banner chen trong cột này nữa: nó
        # đẩy hai nút CLOCK IN/OUT tụt xuống mỗi lần có thông báo, và ở chỗ đó
        # thì người đang đứng nhìn camera gần như không thấy.

        # Offline-sync panel. Luôn theo ngày hôm nay — gộp mọi lần chạy app
        # trong ngày — chứ không phải tổng tích luỹ cả đời máy. Giữ đúng hai
        # dòng: panel này nằm cạnh camera, cao thêm là đẩy nút xuống dưới màn.
        #
        # ĐANG TẮT (SHOW_SYNC_PANEL = False): người dùng cuối không cần nhìn
        # trạng thái đồng bộ — offline vẫn điểm danh được và hàng đợi tự gửi
        # lại. Widget vẫn được tạo (chỉ ẩn) để _update_sync_status() và
        # _show_sync_detail() không phải sửa gì; đổi cờ về True là hiện lại.
        sync_box = QFrame()
        sync_box.setObjectName("syncPanel")
        sync_layout = QVBoxLayout(sync_box)
        sync_layout.setContentsMargins(12, 8, 12, 8)
        sync_layout.setSpacing(2)

        head_row = QHBoxLayout()
        head_row.setSpacing(6)
        self.sync_headline = QLabel("Đang đọc...")
        self.sync_headline.setObjectName("syncHeadline")
        head_row.addWidget(self.sync_headline)
        head_row.addStretch()

        # Ngày của các con số bên dưới. Trước đây nó là nút gạt Ngày/Phiên; bỏ
        # nút rồi thì vẫn phải nói rõ đang thống kê ngày nào, không thì người
        # đọc không biết "3 lượt mất mạng" là của hôm nay hay của cả đời máy.
        self.sync_day_label = QLabel("")
        self.sync_day_label.setObjectName("syncStats")
        head_row.addWidget(self.sync_day_label)

        # "N lỗi" trên bảng không cho biết ai bị mất điểm danh; nút này mở danh
        # sách cụ thể kèm nút gửi lại.
        self.btn_sync_detail = QPushButton("Chi tiết")
        self.btn_sync_detail.setObjectName("syncScopeBtn")
        self.btn_sync_detail.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync_detail.clicked.connect(self._show_sync_detail)
        head_row.addWidget(self.btn_sync_detail)

        sync_layout.addLayout(head_row)

        self.sync_status_label = QLabel("—")
        self.sync_status_label.setObjectName("syncStats")
        sync_layout.addWidget(self.sync_status_label)

        actions_layout.addWidget(sync_box)
        self.sync_box = sync_box
        if not self.SHOW_SYNC_PANEL:
            # Ẩn cả khối, không chỉ chữ: widget ẩn trong layout chiếm 0 chiều
            # cao nên hai nút CLOCK IN/OUT nhích lên đúng chỗ cũ.
            sync_box.hide()

        actions_layout.addStretch()

        # Không còn nút IDENTIFY riêng: nhận diện đã nằm trong chính hai nút
        # này, nên chúng là hành động chính của màn hình.
        self.btn_in = QPushButton("CLOCK IN")
        self.btn_in.setObjectName("primaryBtn")
        self.btn_in.setFixedHeight(60)
        self.btn_in.clicked.connect(self._on_clock_in)
        actions_layout.addWidget(self.btn_in)

        self.btn_out = QPushButton("CLOCK OUT")
        self.btn_out.setObjectName("secondaryBtn")
        self.btn_out.setFixedHeight(60)
        self.btn_out.clicked.connect(self._on_clock_out)
        actions_layout.addWidget(self.btn_out)

        if not self.controller.attendance.urls_configured():
            self.btn_in.setEnabled(False)
            self.btn_out.setEnabled(False)

        content_layout.addLayout(actions_layout, stretch=2)
        layout.addWidget(content)

        self.stack.addWidget(view)

    def _init_manage_members_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(50, 40, 50, 40)

        # Header
        header_layout = QHBoxLayout()
        back_btn = QPushButton(" Back")
        back_btn.setObjectName("secondaryBtn")
        back_btn.clicked.connect(self._go_home)
        self._themed_icon(back_btn, "arrow_left", 16, "text")

        title = QLabel("Member Management")
        title.setObjectName("sectionHeader")

        header_layout.addWidget(back_btn)
        header_layout.addSpacing(20)
        header_layout.addWidget(title)
        header_layout.addStretch()

        refresh_btn = QPushButton(" Refresh List")
        refresh_btn.setObjectName("secondaryBtn")
        refresh_btn.clicked.connect(self._load_members_list)
        self._themed_icon(refresh_btn, "refresh", 16, "text")
        header_layout.addWidget(refresh_btn)

        layout.addLayout(header_layout)
        layout.addSpacing(30)

        # Table Container
        content = QFrame()
        content.setObjectName("viewContainer")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(20, 20, 20, 20)

        self.members_table = QTableWidget()
        self.members_table.setColumnCount(4)
        self.members_table.setHorizontalHeaderLabels(
            ["ID", "Name", "Samples", "Action"]
        )
        self.members_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.members_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.members_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.members_table.verticalHeader().setVisible(False)
        self.members_table.verticalHeader().setDefaultSectionSize(
            80
        )  # Tăng chiều cao hàng lên 80

        content_layout.addWidget(self.members_table)
        layout.addWidget(content)

        self.stack.addWidget(view)

    def _go_manage_members(self):
        self._load_members_list()
        self.stack.setCurrentIndex(3)

    def _load_members_list(self):
        members = self.controller.get_all_members()
        self.members_table.setRowCount(len(members))

        for i, m in enumerate(members):
            uid = m.get("user_id")
            name = m.get("user_name")
            samples = m.get("sample_count", 0)

            self.members_table.setItem(i, 0, QTableWidgetItem(str(uid)))
            self.members_table.setItem(i, 1, QTableWidgetItem(name))
            self.members_table.setItem(i, 2, QTableWidgetItem(f"{samples} vectors"))

            # Delete Button
            del_btn = QPushButton(" Delete")
            del_btn.setObjectName("deleteBtn")
            del_btn.setIcon(get_robot_icon("trash", 14, current_theme().error))
            del_btn.setMinimumHeight(32)
            del_btn.clicked.connect(
                lambda checked=False, u=uid, n=name: self._on_delete_member(u, n)
            )

            # Center the button in the cell
            container = QWidget()
            btn_layout = QHBoxLayout(container)
            btn_layout.setContentsMargins(0, 0, 0, 0)
            btn_layout.addWidget(del_btn)
            btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.members_table.setCellWidget(i, 3, container)

    def _on_delete_member(self, user_id, user_name):
        if not self._confirm(
            "Xoá thành viên",
            f"Xoá '{user_name}' (ID {user_id}) khỏi hệ thống?\n"
            "Toàn bộ ảnh mẫu của người này sẽ mất và không khôi phục được.",
            confirm_text="Xoá",
            danger=True,
        ):
            return

        if self.controller.delete_member(user_id):
            self._notify("ok", "Đã xoá", f"Đã xoá thành viên {user_name} (ID {user_id}).")
            self._load_members_list()
        else:
            self._notify(
                "error",
                "Không xoá được",
                "Không xoá được thành viên. Kiểm tra kết nối tới cơ sở dữ liệu.",
            )

    def _go_home(self):
        # Stop any active registration
        if self._reg_thread and self._reg_thread.isRunning():
            self._reg_worker.stop()
        self.stack.setCurrentIndex(0)

    def _on_view_changed(self, index: int) -> None:
        self._reset_attendance_state()

    def _reset_attendance_state(self) -> None:
        """Xoá kết quả Identify để màn hình trở về trạng thái 'chưa có ai'.

        Cả khi thoát ra lẫn khi mở lại: người kế tiếp không được thấy — và
        càng không được check-in bằng — danh tính của người trước.
        """
        self._pending_attendance = None
        self._last_identify = None
        self._spoof_percent = None
        self.controller.clear_identification()
        self.att_status_icon.hide()
        self.att_status_label.setText("Scanning for credentials...")
        self.toasts.dismiss("attendance")
        # Rời trang giữa lúc đang nhận diện thì hai nút bị khoá dở; mở lại,
        # trừ khi vẫn còn một lượt gửi web đang chạy.
        if self._attendance_future is None and self.controller.attendance.urls_configured():
            self.btn_in.setEnabled(True)
            self.btn_out.setEnabled(True)

    def _update_preview(self) -> None:
        # Determine which camera label is currently visible
        idx = self.stack.currentIndex()
        if idx == 1:
            self.active_camera_label = self.reg_cam_label
        elif idx == 2:
            self.active_camera_label = self.att_cam_label
        else:
            self.active_camera_label = None
            return

        frame, seq = self.controller.get_preview_with_seq()
        if frame is None or self.active_camera_label is None:
            return

        # The camera thread runs at its own pace; repainting a frame the user
        # is already looking at just burns CPU on the RK3588S.
        if seq == self._preview_seq and self.active_camera_label is self._preview_label:
            return
        self._preview_seq = seq
        self._preview_label = self.active_camera_label

        # Keep the original Full HD frame in FaceController for Identify, but
        # downscale only the UI preview before converting it to a QPixmap.
        # This avoids a costly smooth Qt scale of a 1920x1080 image 30 times/s.
        label_size = self.active_camera_label.size()
        target_w = label_size.width()
        target_h = label_size.height()
        src_h, src_w = frame.shape[:2]
        if target_w > 0 and target_h > 0:
            scale = min(target_w / src_w, target_h / src_h)
            if scale < 1.0:
                preview_w = max(1, int(round(src_w * scale)))
                preview_h = max(1, int(round(src_h * scale)))
                # INTER_LINEAR, not INTER_AREA: roughly 3x cheaper for a
                # throwaway preview and the difference is not visible at this
                # size. INTER_AREA was costing ~15 ms/frame on the board.
                frame = cv2.resize(
                    frame,
                    (preview_w, preview_h),
                    interpolation=cv2.INTER_LINEAR,
                )

        # flip() already returns a fresh contiguous buffer, and Qt can read BGR
        # directly — so the mirror is the only pass over the pixels here. The
        # old cvtColor + ascontiguousarray pair was two extra full copies.
        mirrored = cv2.flip(frame, 1)
        h, w, ch = mirrored.shape
        qimg = QImage(mirrored.data, w, h, ch * w, QImage.Format.Format_BGR888)
        pix = QPixmap.fromImage(qimg)

        # Identification Overlay removed as per user request (results moved to status label)
        self.active_camera_label.setPixmap(pix)

    def _on_register_toggle(self) -> None:
        if self._reg_thread and self._reg_thread.isRunning():
            self.reg_status_label.setText("Cancelling...")
            if self._reg_worker:
                self._reg_worker.stop()
            return

        if self._identify_future is not None:
            self.reg_status_label.setText("Please wait for identification to finish.")
            return

        uid_s = self.user_id_edit.text().strip()
        name = self.user_name_edit.text().strip()
        if not uid_s or not name:
            self._notify(
                "warn", "Thiếu thông tin", "Hãy nhập cả mã nhân viên và họ tên."
            )
            return
        try:
            uid = int(uid_s)
        except ValueError:
            self._notify(
                "warn", "Mã không hợp lệ", "Mã nhân viên phải là số nguyên."
            )
            return

        target = int(self.sample_count_spin.value())
        self.register_progress.setRange(0, target)
        self.register_progress.setValue(0)
        self.btn_register.setText("CANCEL REGISTRATION")
        self.user_id_edit.setEnabled(False)
        self.user_name_edit.setEnabled(False)
        self.sample_count_spin.setEnabled(False)

        # Initialize Worker and Thread
        self._reg_thread = QThread()
        self._reg_worker = RegistrationWorker(self.controller, uid, name, target)
        self._reg_worker.moveToThread(self._reg_thread)

        # Connect signals
        self._reg_thread.started.connect(self._reg_worker.run)
        self._reg_worker.progress_updated.connect(self._handle_worker_progress)
        self._reg_worker.status_message.connect(self._handle_worker_status)
        self._reg_worker.finished.connect(self._handle_worker_finished)

        # Cleanup
        self._reg_worker.finished.connect(self._reg_thread.quit)
        self._reg_worker.finished.connect(self._reg_worker.deleteLater)
        self._reg_thread.finished.connect(self._reg_thread.deleteLater)

        self._reg_thread.start()

    def _handle_worker_progress(self, current: int, total: int) -> None:
        self.register_progress.setValue(current)

    def _handle_worker_status(self, message: str) -> None:
        theme = current_theme()
        self.reg_status_label.setText(message)
        if "HƯỚNG DẪN" in message:
            self.reg_status_label.setStyleSheet(
                f"color: {theme.primary}; font-weight: bold; font-size: 16px;"
            )
        else:
            self.reg_status_label.setStyleSheet(
                f"color: {theme.text_dim}; font-size: 14px;"
            )

    def _handle_worker_finished(self, success: bool, message: str) -> None:
        self.btn_register.setText("START REGISTRATION")
        self.btn_register.setEnabled(True)
        self.user_id_edit.setEnabled(True)
        self.user_name_edit.setEnabled(True)
        self.sample_count_spin.setEnabled(True)

        if success:
            # Kèm ảnh khuôn mặt vừa thu: người đứng máy thấy ngay đã đăng ký
            # đúng người, không phải mở lại danh sách thành viên để kiểm tra.
            self._toast(
                "ok",
                message,
                title="ĐÃ ĐĂNG KÝ",
                caption="Ảnh mẫu cuối cùng vừa thu",
                image_jpeg=self.controller.get_evidence_jpeg(),
                key=None,
            )
            # Clear the form and go back home, otherwise the next operator
            # lands on the previous person's ID and name still filled in.
            self._reset_register_form()
            self.stack.setCurrentIndex(0)
        else:
            self._notify("error", "Đăng ký không thành công", message)
            self.reg_status_label.setText(f"Failed: {message}")

        self.register_progress.setValue(0)
        # Dừng hẳn luồng trước khi buông tham chiếu Python cuối cùng tới nó.
        # ``finished`` của worker được nối vào hàm này *trước* khi nối vào
        # ``QThread.quit``, nên khi tới đây quit() mới chỉ nằm trong hàng đợi —
        # luồng vẫn đang ở trong exec(). Gán None lúc đó là để PySide huỷ đối
        # tượng C++ của một QThread đang chạy, và Qt đáp lại bằng qFatal, tức
        # là app tắt ngay giữa chừng. Trước đây chỗ này gọi QMessageBox, và
        # vòng lặp sự kiện lồng của hộp thoại vô tình xử lý hết quit() trong
        # lúc chờ người dùng bấm OK; đổi sang toast không chặn thì lớp che đó
        # biến mất. Đây đúng là cặp lệnh mà closeEvent đã dùng.
        if self._reg_thread is not None:
            self._reg_thread.quit()
            self._reg_thread.wait(2000)
        self._reg_thread = None
        self._reg_worker = None

    def _reset_register_form(self) -> None:
        self.user_id_edit.clear()
        self.user_name_edit.clear()
        self.sample_count_spin.setValue(settings.REGISTRATION_TARGET_SAMPLES)
        self.register_progress.setValue(0)
        self.reg_status_label.setText("Ready to initialize identity sequence.")
        self.reg_status_label.setStyleSheet(
            f"color: {current_theme().text_dim}; font-size: 14px;"
        )

    def _poll_worker_results(self) -> None:
        if self._identify_future is not None and self._identify_future.done():
            future = self._identify_future
            self._identify_future = None
            if self.stack.currentIndex() != self._ATTENDANCE_VIEW_INDEX:
                # Người dùng đã rời màn hình trước khi Identify chạy xong; kết
                # quả này thuộc về lượt đã kết thúc nên bỏ đi, không được vẽ
                # đè lên trạng thái "chưa có ai" vừa reset.
                self._reset_attendance_state()
            else:
                try:
                    result = future.result()
                except Exception as exc:
                    self._pending_attendance = None
                    self.att_status_label.setText(f"Error: {exc}")
                    self._abort_attendance(f"Nhận diện lỗi: {exc}")
                else:
                    self._handle_identify_result(result)
                    self._continue_attendance_after_identify(result)

        if self._attendance_future is not None and self._attendance_future.done():
            self._finish_attendance(self._attendance_future)

    def _handle_identify_result(self, res: dict) -> None:
        # Nhớ lại kết quả để dựng lại được khối chữ này nếu người dùng đổi giao
        # diện: màu nằm ngay trong chuỗi HTML nên stylesheet mới không sửa được.
        self._last_identify = res
        self._spoof_percent = None
        if not res.get("ok") and res.get("status") == "fake_face":
            self._spoof_percent = float(res.get("fake_percent", 0.0))
        self._redraw_identity_panel()

    def _redraw_identity_panel(self) -> None:
        """Vẽ khối danh tính bên phải màn hình check-in bằng màu hiện hành."""
        res = self._last_identify
        if res is None:
            return
        if self._spoof_percent is not None:
            self._show_spoof_warning(self._spoof_percent)
            return

        theme = current_theme()
        if not res.get("ok"):
            self.att_status_icon.hide()
            self.att_status_label.setText(
                f"<div style='color: {theme.text_dim}; font-size: 18px;'>"
                f"{res.get('message', 'Error')}</div>"
            )
            return

        name = res.get("user_name", "Người lạ")
        uid = res.get("user_id")
        match = res.get("match_percent", 0.0)
        live = res.get("liveness_score", 0.0)
        is_real = res.get("is_real", False)
        matched = res.get("matched", False)

        if matched:
            identity = (
                f"{name} <span style='font-size: 14px; font-weight: normal;"
                f" color: {theme.text_faint};'>(ID {uid})</span>"
            )
            prefix = "ĐÃ NHẬN DIỆN"
            color = theme.primary
        else:
            identity = name
            prefix = "KẾT QUẢ"
            color = theme.text_dim

        # If fake, override color to the error tone
        if not is_real:
            color = theme.error
            prefix = "CẢNH BÁO GIẢ MẠO"
            self.att_status_icon.show()
        else:
            self.att_status_icon.hide()

        status_html = f"""
            <div style="line-height: 150%;">
                <div style="color: {color}; font-size: 12px; font-weight: bold; letter-spacing: 1px;">{prefix}</div>
                <div style="color: {theme.text}; font-size: 28px; font-weight: 800; margin-top: 5px;">{identity}</div>
                <div style="margin-top: 15px; padding-top: 10px; border-top: 1px solid {theme.divider};">
                    <span style="color: {theme.text_dim}; font-size: 14px;">Match: </span>
                    <span style="color: {theme.text}; font-size: 16px; font-weight: bold;">{match:.1f}%</span>
                    <span style="color: {theme.divider}; margin: 0 15px;">|</span>
                    <span style="color: {theme.text_dim}; font-size: 14px;">Real: </span>
                    <span style="color: {theme.ok if is_real else theme.error}; font-size: 16px; font-weight: bold;">{live:.1f}%</span>
                </div>
            </div>
        """
        self.att_status_label.setText(status_html)

    def _show_spoof_warning(self, fake_percent: float = 0.0) -> None:
        """Báo rõ 'nghi ngờ giả mạo' thay vì thuật ngữ liveness.

        Giữ thật ngắn: người đứng trước máy chỉ cần biết bị từ chối vì nghi
        ảnh/màn hình và phải làm gì. Toast cố tình không lặp lại nội dung này —
        hai khối chữ giống nhau chồng lên nhau đọc rất mệt.
        """
        theme = current_theme()
        self.att_status_icon.show()
        score = (
            f"<span style='color: {theme.text_dim}; font-weight: 600;'>"
            f" &nbsp;·&nbsp; {fake_percent:.0f}%</span>"
            if fake_percent > 0.0
            else ""
        )
        self.att_status_label.setText(
            f"""
            <div style="line-height: 132%;">
                <div style="color: {theme.error}; font-size: 11px; font-weight: 800; letter-spacing: 1.5px;">CẢNH BÁO GIẢ MẠO{score}</div>
                <div style="color: {theme.error}; font-size: 24px; font-weight: 800; margin-top: 6px;">Khuôn mặt không hợp lệ</div>
                <div style="color: {theme.text_dim}; font-size: 14px; margin-top: 8px;">
                    Nghi ảnh chụp hoặc màn hình điện thoại.<br>
                    Hãy để người thật đứng trước camera.
                </div>
            </div>
            """
        )

    def _on_clock_in(self) -> None:
        self._identify_then_submit("Check-in", self.controller.clock_in, "check_in")

    def _on_clock_out(self) -> None:
        self._identify_then_submit("Check-out", self.controller.clock_out, "check_out")

    def _identify_then_submit(self, title: str, action, log_action: str) -> None:
        """Một chạm: nhận diện xong là gửi luôn check-in/check-out.

        Nhận diện chạy trên luồng AI, còn HTTP chạy trên luồng mạng riêng —
        nối hai bước bằng ``_pending_attendance`` thay vì gọi lồng nhau, để một
        đường truyền chết không giữ luôn luồng chạy model.
        """
        if self._identify_future is not None or self._attendance_future is not None:
            return
        if self._reg_thread and self._reg_thread.isRunning():
            return

        self._pending_attendance = (title, action)
        self.btn_in.setEnabled(False)
        self.btn_out.setEnabled(False)
        self.att_status_icon.hide()
        self.att_status_label.setText("Đang nhận diện...")
        # Tiêu đề chỉ mang *loại* thông báo, còn hành động (check-in hay
        # check-out) đứng đầu phần thân. Nhồi cả hai vào tiêu đề thì nó chen
        # với đồng hồ ở cùng dòng và thẻ trông chật.
        self._toast(
            "pending",
            f"{title} · đang đối chiếu khuôn mặt...",
            title="ĐANG NHẬN DIỆN",
        )
        self._identify_future = self._executor.submit(
            self.controller.identify_from_preview, log_action
        )

    def _continue_attendance_after_identify(self, res: dict) -> None:
        """Quyết định có gửi tiếp check-in/out sau khi đã có kết quả nhận diện."""
        pending = self._pending_attendance
        if pending is None:
            return
        title, action = pending
        self._pending_attendance = None

        if not res.get("ok"):
            if res.get("status") == "fake_face":
                fake = float(res.get("fake_percent", 0.0))
                # Ngắn gọn: khối chữ bên dưới đã giải thích kỹ vì sao bị từ
                # chối, toast chỉ cần nói kết quả và cho xem ảnh máy đã chụp.
                self._abort_attendance(
                    f"{title} bị từ chối · nghi <b>ảnh chụp hoặc màn hình "
                    "điện thoại</b>.",
                    kind="spoof",
                    caption=(f"Độ nghi giả mạo {fake:.0f}%" if fake > 0 else None),
                    with_evidence=True,
                )
            else:
                self._abort_attendance(
                    f"{title} chưa gửi được · "
                    + str(res.get("message") or "không nhận diện được khuôn mặt."),
                )
            return
        if not res.get("matched"):
            self._abort_attendance(
                "Người này <b>chưa có trong hệ thống</b>. Hãy đăng ký trước khi "
                "điểm danh.",
                kind="warn",
                title="KHÁCH",
                with_evidence=True,
            )
            return
        if not res.get("is_real", False):
            self._abort_attendance(
                f"{title} bị từ chối · nghi ngờ giả mạo khuôn mặt.",
                kind="spoof",
                with_evidence=True,
            )
            return

        self._submit_attendance(title, action)

    def _abort_attendance(
        self,
        message: str,
        *,
        kind: str = "error",
        title: str | None = None,
        caption: str | None = None,
        with_evidence: bool = False,
    ) -> None:
        self._toast(
            kind,
            message,
            title=title,
            caption=caption,
            image_jpeg=self.controller.get_evidence_jpeg() if with_evidence else None,
        )
        if self.controller.attendance.urls_configured():
            self.btn_in.setEnabled(True)
            self.btn_out.setEnabled(True)

    def _submit_attendance(self, title: str, action) -> None:
        """Run check-in/check-out off the GUI thread.

        A dead Wi-Fi link can hold the HTTP call for seconds (DNS on Linux is
        not covered by the requests timeout), and doing that inline froze the
        whole window — camera preview included — on the RK3588S.
        """
        if self._attendance_future is not None:
            return
        self.btn_in.setEnabled(False)
        self.btn_out.setEnabled(False)
        self._attendance_title = title
        name = (self.controller.last_identified_result or {}).get("user_name")
        self._toast(
            "pending",
            (
                f"{title} · <b>{name}</b>"
                if name
                else f"Đang gửi {title} lên web..."
            ),
            title="ĐANG GỬI LÊN WEB",
            image_jpeg=self.controller.get_evidence_jpeg(),
        )
        self._attendance_future = self._net_executor.submit(action)

    def _finish_attendance(self, future: Future) -> None:
        self._attendance_future = None
        if self.controller.attendance.urls_configured():
            self.btn_in.setEnabled(True)
            self.btn_out.setEnabled(True)
        title = getattr(self, "_attendance_title", "Attendance")
        self._update_sync_status()

        # Ảnh minh chứng: đúng khung hình vừa được gửi kèm lên web. Đưa lên
        # toast để người vận hành thấy ngay máy đã ghi nhận *ai*, thay vì chỉ
        # đọc một cái tên.
        evidence = self.controller.get_evidence_jpeg()
        name = (self.controller.last_identified_result or {}).get("user_name")
        who = f"<b>{name}</b> · " if name else ""

        try:
            r = future.result()
        except Exception as exc:
            self._toast(
                "error",
                f"{title} lỗi không mong đợi · {exc}",
                image_jpeg=evidence,
            )
            return

        message = str(r.get("message") or "").replace("\n", "<br>")
        if r.get("offline"):
            # Offline is a SUCCESS for the operator: the record is saved and
            # will sync itself. Showing it in alarm red made people think the
            # check-in had been lost.
            self._toast(
                "offline",
                f"{who}{title} đã ghi nhận, <b>lưu trên máy</b> và sẽ tự gửi "
                "khi có mạng.",
                caption="Ảnh minh chứng lưu kèm bản ghi",
                image_jpeg=evidence,
            )
        elif r.get("success"):
            # Không thêm tiền tố hành động: tiêu đề toast đã là "THÀNH CÔNG"
            # và câu trả lời của web đã nói rõ đây là check-in hay check-out,
            # nên "Check-out — Checkout thành công" chỉ là nói hai lần.
            self._toast(
                "ok",
                f"{who}{message}",
                caption="Ảnh minh chứng đã gửi kèm lên web",
                image_jpeg=evidence,
            )
        else:
            self._toast(
                "error",
                f"{title} không ghi nhận được · {message}",
                image_jpeg=evidence,
            )

    # (tên trường màu trong Theme, nhãn) cho từng trạng thái hàng đợi.
    _SYNC_STATUS_TEXT = {
        "pending": ("warn", "Đang chờ gửi"),
        "failed": ("warn", "Chờ gửi lại (mất mạng)"),
        "permanent_failed": ("error", "Web từ chối — cần gửi lại"),
    }

    @staticmethod
    def _make_event_table(headers: list[str]) -> QTableWidget:
        table = QTableWidget()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return table

    def _show_sync_detail(self) -> None:
        """Hai tab: lượt chưa lên được web, và lượt đã gửi thành công hôm nay."""
        attendance = self.controller.attendance
        pending_fn = getattr(attendance, "pending_events", None)
        synced_fn = getattr(attendance, "synced_events", None)
        if not callable(pending_fn):
            self._notify(
                "info", "Đồng bộ", "Bản này chưa hỗ trợ xem chi tiết hàng đợi."
            )
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Đồng bộ điểm danh")
        dialog.setStyleSheet(build_qss(current_theme()))
        dialog.resize(820, 480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        tabs = QTabWidget()
        layout.addWidget(tabs)

        # --- Tab 1: chưa gửi được ---------------------------------------
        pending_tab = QWidget()
        pending_layout = QVBoxLayout(pending_tab)
        pending_layout.setContentsMargins(0, 12, 0, 0)
        pending_layout.setSpacing(10)
        pending_summary = QLabel()
        pending_summary.setObjectName("syncStats")
        pending_summary.setWordWrap(True)
        pending_layout.addWidget(pending_summary)
        pending_table = self._make_event_table(
            ["Thời điểm", "Người", "Loại", "Trạng thái", ""]
        )
        # Máy chạy trên màn cảm ứng: một nút ngay trên dòng nhanh hơn nhiều so
        # với chọn dòng rồi bấm nút ở dưới. Cột nút phải đặt bề rộng cố định —
        # ResizeToContents đo theo ô trống nên nút bị cắt mất chữ.
        pending_table.verticalHeader().setDefaultSectionSize(46)
        pending_table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Fixed
        )
        pending_table.setColumnWidth(4, 120)
        pending_layout.addWidget(pending_table)
        btn_retry = QPushButton("Gửi lại tất cả")
        btn_retry.setObjectName("primaryBtn")
        retry_row = QHBoxLayout()
        retry_row.addWidget(btn_retry)
        retry_row.addStretch()
        pending_layout.addLayout(retry_row)
        tabs.addTab(pending_tab, "Chưa gửi")

        # --- Tab 2: đã gửi thành công -----------------------------------
        sent_tab = QWidget()
        sent_layout = QVBoxLayout(sent_tab)
        sent_layout.setContentsMargins(0, 12, 0, 0)
        sent_layout.setSpacing(10)
        sent_summary = QLabel()
        sent_summary.setObjectName("syncStats")
        sent_summary.setWordWrap(True)
        sent_layout.addWidget(sent_summary)
        sent_table = self._make_event_table(
            ["Thời điểm", "Người", "Loại", "Gửi lúc"]
        )
        sent_layout.addWidget(sent_table)
        tabs.addTab(sent_tab, "Đã gửi thành công")

        btn_close = QPushButton("Đóng")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(dialog.accept)
        close_row = QHBoxLayout()
        close_row.addStretch()
        close_row.addWidget(btn_close)
        layout.addLayout(close_row)

        def fill(table: QTableWidget, rows: list[list[str]], colours: list[str]) -> None:
            table.setRowCount(len(rows))
            for r, cells in enumerate(rows):
                for c, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if c == 3 and colours[r]:
                        item.setForeground(QColor(colours[r]))
                    table.setItem(r, c, item)

        def reload_pending() -> None:
            try:
                events = pending_fn()
            except Exception as exc:
                pending_summary.setText(f"Không đọc được hàng đợi: {exc}")
                pending_table.setRowCount(0)
                btn_retry.setEnabled(False)
                return

            theme = current_theme()
            rows, colours, retryable = [], [], 0
            for event in events:
                token, status_text = self._SYNC_STATUS_TEXT.get(
                    event.status, ("text_dim", event.status)
                )
                colour = getattr(theme, token)
                if event.status in ("failed", "permanent_failed"):
                    retryable += 1
                rows.append(
                    [
                        self._format_event_time(event.occurred_at),
                        f"{event.user_name} (ID {event.user_id})",
                        "Vào" if event.event_type == "check_in" else "Ra",
                        status_text,
                        "",
                    ]
                )
                colours.append(colour)
            fill(pending_table, rows, colours)

            for row, event in enumerate(events):
                if event.status not in ("failed", "permanent_failed"):
                    # Bản ghi 'pending' đã nằm sẵn trong hàng đợi, bấm gửi lại
                    # không đổi gì — để trống thay vì cho một nút vô nghĩa.
                    pending_table.setCellWidget(row, 4, None)
                    continue
                cell_btn = QPushButton("Gửi lại")
                cell_btn.setObjectName("syncScopeBtn")
                cell_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                cell_btn.setMinimumHeight(30)
                cell_btn.setMinimumWidth(100)
                cell_btn.clicked.connect(
                    lambda checked=False, e=event: retry_one(e)
                )
                holder = QWidget()
                holder_layout = QHBoxLayout(holder)
                holder_layout.setContentsMargins(0, 0, 0, 0)
                holder_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                holder_layout.addWidget(cell_btn)
                pending_table.setCellWidget(row, 4, holder)
            tabs.setTabText(0, f"Chưa gửi ({len(events)})" if events else "Chưa gửi")

            if events:
                pending_summary.setText(
                    f"<span style='color:{theme.text};'>{len(events)}</span> lượt "
                    "điểm danh chưa lên web. Máy vẫn tự gửi lại khi có mạng; nút "
                    "bên dưới chỉ cần dùng cho các bản ghi bị web từ chối."
                )
            else:
                pending_summary.setText(
                    f"<span style='color:{theme.ok};'>Không còn bản ghi nào chờ "
                    "gửi.</span>"
                )
            btn_retry.setEnabled(retryable > 0)

        def reload_sent() -> None:
            if not callable(synced_fn):
                sent_summary.setText("Bản này chưa đọc được lịch sử đã gửi.")
                return
            try:
                events = synced_fn()
            except Exception as exc:
                sent_summary.setText(f"Không đọc được lịch sử: {exc}")
                sent_table.setRowCount(0)
                return

            rows = [
                [
                    self._format_event_time(event.occurred_at),
                    f"{event.user_name} (ID {event.user_id})",
                    "Vào" if event.event_type == "check_in" else "Ra",
                    self._format_event_time(event.synced_at),
                ]
                for event in events
            ]
            fill(sent_table, rows, ["" for _ in rows])
            sent_summary.setText(
                f"<span style='color:{current_theme().ok};'>{len(events)}</span> "
                "lượt đã lên web hôm nay."
                if events
                else "Hôm nay chưa có lượt nào lên web."
            )

        def retry_one(event) -> None:
            """Gửi lại đúng một bản ghi, không đụng tới những bản ghi khác."""
            try:
                changed = attendance.requeue_events([event.event_id])
            except Exception as exc:
                self._notify("error", "Không gửi lại được", str(exc))
                return
            reload_pending()
            self._update_sync_status()
            if changed:
                self._toast(
                    "pending",
                    f"Đang gửi lại điểm danh của <b>{event.user_name}</b>...",
                    title="ĐỒNG BỘ LẠI",
                    timeout_ms=6000,
                    key="sync",
                )
            else:
                self._notify(
                    "info", "Đồng bộ", "Bản ghi này đã ở trong hàng đợi rồi."
                )

        def retry_all() -> None:
            try:
                changed = attendance.requeue_events(None)
            except Exception as exc:
                self._notify("error", "Không gửi lại được", str(exc))
                return
            reload_pending()
            self._update_sync_status()
            if changed:
                self._notify(
                    "ok",
                    "Đã đưa vào hàng đợi",
                    f"{changed} bản ghi sẽ được gửi lên web ở lượt đồng bộ kế tiếp.",
                )
            else:
                self._notify(
                    "info", "Đồng bộ", "Không có bản ghi nào cần gửi lại."
                )

        btn_retry.clicked.connect(retry_all)
        # Đổi tab là đọc lại: hàng đợi chạy nền nên danh sách cũ hết hạn nhanh.
        tabs.currentChanged.connect(
            lambda index: reload_sent() if index == 1 else reload_pending()
        )
        reload_pending()
        reload_sent()
        dialog.exec()

    @staticmethod
    def _format_event_time(iso_ts: str | None) -> str:
        if not iso_ts:
            return "—"
        try:
            return datetime.fromisoformat(str(iso_ts)).strftime("%H:%M:%S %d/%m")
        except ValueError:
            # Bản ghi từ bản cũ có thể mang định dạng khác; hiện thô còn hơn ẩn.
            return str(iso_ts)[:19]

    def _update_sync_status(self) -> None:
        if not self.SHOW_SYNC_PANEL:
            # Bảng đang ẩn — bỏ luôn phần đọc hàng đợi, không chỉ phần vẽ.
            return

        label = getattr(self, "sync_status_label", None)
        if label is None:
            return

        theme = current_theme()
        attendance = self.controller.attendance
        if not attendance.urls_configured():
            self.sync_headline.setText(
                f"<span style='color:{theme.text_faint};'>● Chưa bật</span>"
            )
            self.sync_day_label.setText("")
            label.setText("Thiếu URL check-in/check-out trong .env")
            return

        report_fn = getattr(attendance, "sync_report", None)
        if not callable(report_fn):
            label.setText("Chưa đọc được trạng thái đồng bộ web.")
            return

        try:
            report = report_fn("day")
        except Exception as exc:
            self.sync_headline.setText(
                f"<span style='color:{theme.error};'>● Lỗi hàng đợi</span>"
            )
            label.setText(str(exc)[:120])
            return

        outages = int(report.get("outages", 0))
        outages_open = int(report.get("outages_open", 0))
        offline_events = int(report.get("offline_events", 0))
        offline_synced = int(report.get("offline_synced", 0))
        offline_waiting = int(report.get("offline_waiting", 0))
        offline_failed = int(report.get("offline_permanent_failed", 0))
        online = bool(report.get("online", True))

        # Amber, not red: losing Wi-Fi does not stop attendance — records are
        # queued locally. Red here made operators think the system was down.
        if outages_open:
            color, text = theme.warn, "● MẤT MẠNG — vẫn điểm danh được"
        elif not online:
            color, text = theme.warn, "● Đang dò lại mạng"
        else:
            color, text = theme.ok, "● Đã kết nối"
        self.sync_headline.setText(f"<span style='color:{color};'>{text}</span>")
        self.sync_day_label.setText(str(report.get("label", "")))

        # One dense line: outages · offline queued/synced/waiting.
        parts = [f"<span style='color:{theme.text};'>{outages}</span> lượt mất mạng"]
        if offline_events:
            parts.append(
                f"offline <span style='color:{theme.text};'>{offline_events}</span>"
                f" (<span style='color:{theme.ok};'>{offline_synced}</span> đã đồng bộ"
                + (
                    f", <span style='color:{theme.warn};'>{offline_waiting}</span> chờ)"
                    if offline_waiting
                    else ")"
                )
            )
        if offline_failed:
            parts.append(
                f"<span style='color:{theme.error};'>{offline_failed}</span> lỗi"
            )
        label.setText(" · ".join(parts))

        # Which day / which meeting, plus the online tally, live in the tooltip
        # so the panel itself stays two lines tall.
        label.setToolTip(
            f"{report.get('label', '')}\n"
            f"Gửi thẳng lên web: {int(report.get('online_events', 0))}\n"
            f"Tổng lượt điểm danh: {int(report.get('total_events', 0))}"
        )

        # Nguyên văn lỗi mạng không còn hiện trên giao diện — người vận hành
        # không đọc được "gaierror: getaddrinfo failed" mà chỉ thấy rối. Lỗi
        # vẫn được lưu trong SQLite (cột last_error) để tra khi cần.

    def closeEvent(self, event) -> None:  # noqa: N802
        self.toasts.dismiss_all()
        if self._reg_thread and self._reg_thread.isRunning():
            if self._reg_worker:
                self._reg_worker.stop()
            self._reg_thread.quit()
            self._reg_thread.wait()

        self._preview_timer.stop()
        self._worker_timer.stop()
        self._sync_status_timer.stop()
        if self._identify_future is not None and not self._identify_future.done():
            self._identify_future.cancel()
        if self._attendance_future is not None and not self._attendance_future.done():
            self._attendance_future.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._net_executor.shutdown(wait=False, cancel_futures=True)
        self.controller.close()
        super().closeEvent(event)
