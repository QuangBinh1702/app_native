import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from typing import Any

import cv2
from PySide6.QtCore import QRect, QSize, Qt, QThread, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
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
from ui.robot_theme import ROBOT_STYLE, get_robot_icon, get_robot_pixmap
from ui.toast import ToastManager


class MainWindow(QWidget):
    # Thứ tự các trang trong QStackedWidget.
    _HOME_VIEW_INDEX = 0
    _REGISTER_VIEW_INDEX = 1
    _ATTENDANCE_VIEW_INDEX = 2

    def __init__(self, controller: FaceController):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("HR Robot - Innovation Space")
        self._apply_screen_sizing()

        # Set Global Theme
        self.setStyleSheet(ROBOT_STYLE)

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
        self._sync_status_timer.start(2000)
        self._update_sync_status()

        # Current Camera Target
        self.active_camera_label = None

    # ------------------------------------------------------------ thông báo
    # icon, màu nhấn — dùng chung cho hộp thoại và banner để mọi thông báo
    # trong app trông như cùng một hệ.
    _NOTIFY_KINDS = {
        "ok": ("check", "#4ade80"),
        "error": ("error", "#f87171"),
        "warn": ("alert", "#fbbf24"),
        "info": ("info", "#38bdf8"),
    }

    @staticmethod
    def _tint(hex_color: str, alpha: float) -> str:
        colour = QColor(hex_color)
        return f"rgba({colour.red()}, {colour.green()}, {colour.blue()}, {alpha})"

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
        icon_name, colour = self._NOTIFY_KINDS.get(kind, self._NOTIFY_KINDS["info"])
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setStyleSheet(ROBOT_STYLE)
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
        super().keyPressEvent(event)

    def _init_home_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(40, 40, 40, 40)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Welcome Header
        title = QLabel("Welcome to Innovation Space")
        title.setObjectName("welcomeTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel("How can I help you today?")
        subtitle.setObjectName("welcomeSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addStretch(1)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(20)

        # Action Cards
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(30)

        # Card 1: Register
        btn_reg = QPushButton(" Register New\nMember")
        btn_reg.setObjectName("actionCard")
        btn_reg.setFixedSize(260, 220)
        btn_reg.setIcon(get_robot_icon("user_plus", 48))
        btn_reg.setIconSize(QSize(48, 48))
        btn_reg.clicked.connect(lambda: self.stack.setCurrentIndex(1))

        # Card 2: Attendance
        btn_att = QPushButton(" Check in /\nCheck out")
        btn_att.setObjectName("actionCard")
        btn_att.setFixedSize(260, 220)
        btn_att.setIcon(get_robot_icon("fingerprint", 48))
        btn_att.setIconSize(QSize(48, 48))
        btn_att.clicked.connect(lambda: self.stack.setCurrentIndex(2))

        # Card 3: Management
        btn_mgr = QPushButton(" Manage\nMembers")
        btn_mgr.setObjectName("actionCard")
        btn_mgr.setFixedSize(260, 220)
        btn_mgr.setIcon(get_robot_icon("users", 48))
        btn_mgr.setIconSize(QSize(48, 48))
        btn_mgr.clicked.connect(self._go_manage_members)

        cards_layout.addStretch(1)
        cards_layout.addWidget(btn_reg)
        cards_layout.addWidget(btn_att)
        cards_layout.addWidget(btn_mgr)
        cards_layout.addStretch(1)

        layout.addLayout(cards_layout)
        layout.addStretch(1)

        self.stack.addWidget(view)

    def _init_register_view(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(50, 40, 50, 40)

        # Header
        header_layout = QHBoxLayout()
        back_btn = QPushButton(" Back")
        back_btn.setObjectName("secondaryBtn")
        back_btn.setIcon(get_robot_icon("arrow_left", 16))
        back_btn.clicked.connect(self._go_home)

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
        back_btn.setIcon(get_robot_icon("arrow_left", 16))
        back_btn.clicked.connect(self._go_home)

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
        self.att_status_icon.setPixmap(get_robot_pixmap("alert", 30))
        self.att_status_icon.setFixedSize(56, 56)
        self.att_status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.att_status_icon.setStyleSheet(
            "background-color: rgba(239, 68, 68, 0.14);"
            " border: 1px solid rgba(239, 68, 68, 0.35);"
            " border-radius: 18px;"
        )
        self.att_status_icon.hide()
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
        back_btn.setIcon(get_robot_icon("arrow_left", 16))
        back_btn.clicked.connect(self._go_home)

        title = QLabel("Member Management")
        title.setObjectName("sectionHeader")

        header_layout.addWidget(back_btn)
        header_layout.addSpacing(20)
        header_layout.addWidget(title)
        header_layout.addStretch()

        refresh_btn = QPushButton(" Refresh List")
        refresh_btn.setObjectName("secondaryBtn")
        refresh_btn.setIcon(get_robot_icon("refresh", 16))
        refresh_btn.clicked.connect(self._load_members_list)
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
            del_btn.setIcon(get_robot_icon("trash", 14))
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
        self.reg_status_label.setText(message)
        if "HƯỚNG DẪN" in message:
            self.reg_status_label.setStyleSheet("color: #22d3ee; font-weight: bold; font-size: 16px;")
        else:
            self.reg_status_label.setStyleSheet("color: #94a3b8; font-size: 14px;")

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
        self._reg_thread = None
        self._reg_worker = None

    def _reset_register_form(self) -> None:
        self.user_id_edit.clear()
        self.user_name_edit.clear()
        self.sample_count_spin.setValue(settings.REGISTRATION_TARGET_SAMPLES)
        self.register_progress.setValue(0)
        self.reg_status_label.setText("Ready to initialize identity sequence.")
        self.reg_status_label.setStyleSheet("color: #94a3b8; font-size: 14px;")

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
        if not res.get("ok"):
            if res.get("status") == "fake_face":
                self._show_spoof_warning(float(res.get("fake_percent", 0.0)))
                return
            self.att_status_icon.hide()
            self.att_status_label.setText(
                f"<div style='color: #94a3b8; font-size: 18px;'>{res.get('message', 'Error')}</div>"
            )
            return

        name = res.get("user_name", "Người lạ")
        uid = res.get("user_id")
        match = res.get("match_percent", 0.0)
        live = res.get("liveness_score", 0.0)
        is_real = res.get("is_real", False)
        matched = res.get("matched", False)

        if matched:
            identity = f"{name} <span style='font-size: 14px; font-weight: normal; color: #64748b;'>(ID {uid})</span>"
            prefix = "ĐÃ NHẬN DIỆN"
            color = "#22d3ee"  # Cyan
        else:
            identity = name
            prefix = "KẾT QUẢ"
            color = "#94a3b8"  # Gray

        # If fake, override color to Red
        if not is_real:
            color = "#ef4444"
            prefix = "CẢNH BÁO GIẢ MẠO"
            self.att_status_icon.show()
        else:
            self.att_status_icon.hide()

        status_html = f"""
            <div style="line-height: 150%;">
                <div style="color: {color}; font-size: 12px; font-weight: bold; letter-spacing: 1px;">{prefix}</div>
                <div style="color: white; font-size: 28px; font-weight: 800; margin-top: 5px;">{identity}</div>
                <div style="margin-top: 15px; padding-top: 10px; border-top: 1px solid #334155;">
                    <span style="color: #94a3b8; font-size: 14px;">Match: </span>
                    <span style="color: white; font-size: 16px; font-weight: bold;">{match:.1f}%</span>
                    <span style="color: #334155; margin: 0 15px;">|</span>
                    <span style="color: #94a3b8; font-size: 14px;">Real: </span>
                    <span style="color: {'#4ade80' if is_real else '#f87171'}; font-size: 16px; font-weight: bold;">{live:.1f}%</span>
                </div>
            </div>
        """
        self.att_status_label.setText(status_html)

    def _show_spoof_warning(self, fake_percent: float = 0.0) -> None:
        """Báo rõ 'nghi ngờ giả mạo' thay vì thuật ngữ liveness.

        Giữ thật ngắn: người đứng trước máy chỉ cần biết bị từ chối vì nghi
        ảnh/màn hình và phải làm gì. Banner phía dưới cố tình không lặp lại nội
        dung này — hai khối chữ giống nhau chồng lên nhau đọc rất mệt.
        """
        self.att_status_icon.show()
        score = (
            f"<span style='color: #94a3b8; font-weight: 600;'>"
            f" &nbsp;·&nbsp; {fake_percent:.0f}%</span>"
            if fake_percent > 0.0
            else ""
        )
        self.att_status_label.setText(
            f"""
            <div style="line-height: 132%;">
                <div style="color: #ef4444; font-size: 11px; font-weight: 800; letter-spacing: 1.5px;">CẢNH BÁO GIẢ MẠO{score}</div>
                <div style="color: #f87171; font-size: 24px; font-weight: 800; margin-top: 6px;">Khuôn mặt không hợp lệ</div>
                <div style="color: #94a3b8; font-size: 14px; margin-top: 8px;">
                    Nghi ảnh chụp hoặc màn hình điện thoại.<br>
                    Hãy để người thật đứng trước camera.
                </div>
            </div>
            """
        )

    def _on_clock_in(self) -> None:
        self._identify_then_submit("Check-in", self.controller.clock_in)

    def _on_clock_out(self) -> None:
        self._identify_then_submit("Check-out", self.controller.clock_out)

    def _identify_then_submit(self, title: str, action) -> None:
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
            self.controller.identify_from_preview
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
                title="CHƯA ĐĂNG KÝ",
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

    _SYNC_STATUS_TEXT = {
        "pending": ("#fbbf24", "Đang chờ gửi"),
        "failed": ("#fbbf24", "Chờ gửi lại (mất mạng)"),
        "permanent_failed": ("#f87171", "Web từ chối — cần gửi lại"),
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
        dialog.setStyleSheet(ROBOT_STYLE)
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

            rows, colours, retryable = [], [], 0
            for event in events:
                colour, status_text = self._SYNC_STATUS_TEXT.get(
                    event.status, ("#94a3b8", event.status)
                )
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
                    f"<span style='color:#e2e8f0;'>{len(events)}</span> lượt điểm danh "
                    "chưa lên web. Máy vẫn tự gửi lại khi có mạng; nút bên dưới "
                    "chỉ cần dùng cho các bản ghi bị web từ chối."
                )
            else:
                pending_summary.setText(
                    "<span style='color:#4ade80;'>Không còn bản ghi nào chờ gửi.</span>"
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
                f"<span style='color:#4ade80;'>{len(events)}</span> lượt đã lên web "
                "hôm nay."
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
        label = getattr(self, "sync_status_label", None)
        if label is None:
            return

        attendance = self.controller.attendance
        if not attendance.urls_configured():
            self.sync_headline.setText("<span style='color:#64748b;'>● Chưa bật</span>")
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
            self.sync_headline.setText("<span style='color:#f87171;'>● Lỗi hàng đợi</span>")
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
            color, text = "#fbbf24", "● MẤT MẠNG — vẫn điểm danh được"
        elif not online:
            color, text = "#fbbf24", "● Đang dò lại mạng"
        else:
            color, text = "#4ade80", "● Đã kết nối"
        self.sync_headline.setText(f"<span style='color:{color};'>{text}</span>")
        self.sync_day_label.setText(str(report.get("label", "")))

        # One dense line: outages · offline queued/synced/waiting.
        parts = [f"<span style='color:#e2e8f0;'>{outages}</span> lượt mất mạng"]
        if offline_events:
            parts.append(
                f"offline <span style='color:#e2e8f0;'>{offline_events}</span>"
                f" (<span style='color:#4ade80;'>{offline_synced}</span> đã đồng bộ"
                + (
                    f", <span style='color:#fbbf24;'>{offline_waiting}</span> chờ)"
                    if offline_waiting
                    else ")"
                )
            )
        if offline_failed:
            parts.append(f"<span style='color:#f87171;'>{offline_failed}</span> lỗi")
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
