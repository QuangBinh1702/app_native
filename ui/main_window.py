import time
from concurrent.futures import Future, ThreadPoolExecutor

import cv2
import numpy as np
from PySide6.QtCore import QRect, QSize, Qt, QThread, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpacerItem,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import config.settings as settings
from face_controller import FaceController
from module.registration_worker import RegistrationWorker
from ui.robot_theme import ROBOT_STYLE, get_robot_icon


class MainWindow(QWidget):
    def __init__(self, controller: FaceController):
        super().__init__()
        self.controller = controller
        self.setWindowTitle("HR Robot - Innovation Space")
        self.resize(1200, 800)
        self.setMinimumSize(1000, 700)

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

        # Initialize Views
        self._init_home_view()
        self._init_register_view()
        self._init_attendance_view()
        self._init_manage_members_view()

        # Shared Logic State
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="native-ai"
        )
        self._identify_future: Future | None = None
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
        self._sync_status_timer.start(1000)
        self._update_sync_status()

        # Current Camera Target
        self.active_camera_label = None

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

        self.att_status_label = QLabel("Scanning for credentials...")
        self.att_status_label.setObjectName("statusMsg")
        self.att_status_label.setWordWrap(True)
        self.att_status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        actions_layout.addWidget(self.att_status_label)

        self.sync_status_label = QLabel("Đồng bộ web sẵn sàng. Đang chờ: 0 | Đã đồng bộ: 0")
        self.sync_status_label.setObjectName("statusMsg")
        self.sync_status_label.setWordWrap(True)
        actions_layout.addWidget(self.sync_status_label)

        actions_layout.addStretch()

        self.btn_identify = QPushButton("IDENTIFY")
        self.btn_identify.setObjectName("primaryBtn")
        self.btn_identify.setFixedHeight(60)
        self.btn_identify.clicked.connect(self._on_identify)
        actions_layout.addWidget(self.btn_identify)

        self.btn_in = QPushButton("CLOCK IN")
        self.btn_in.setObjectName("secondaryBtn")
        self.btn_in.setFixedHeight(50)
        self.btn_in.clicked.connect(self._on_clock_in)
        actions_layout.addWidget(self.btn_in)

        self.btn_out = QPushButton("CLOCK OUT")
        self.btn_out.setObjectName("secondaryBtn")
        self.btn_out.setFixedHeight(50)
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
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Are you sure you want to delete member '{user_name}' (ID: {user_id})?\nThis action cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            if self.controller.delete_member(user_id):
                QMessageBox.information(
                    self, "Deleted", f"Member {user_name} has been removed."
                )
                self._load_members_list()
            else:
                QMessageBox.warning(
                    self,
                    "Error",
                    "Could not delete member. Check connection to database.",
                )

    def _go_home(self):
        # Stop any active registration
        if self._reg_thread and self._reg_thread.isRunning():
            self._reg_worker.stop()
        self.stack.setCurrentIndex(0)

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

        frame = self.controller.get_preview_bgr()
        if frame is None or self.active_camera_label is None:
            return

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        rgb = cv2.flip(rgb, 1)  # Mirror the image
        rgb = np.ascontiguousarray(rgb)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        pix = QPixmap.fromImage(qimg).scaled(
            self.active_camera_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

        # Identification Overlay removed as per user request (results moved to status label)
        self.active_camera_label.setPixmap(pix)

    def _on_identify(self) -> None:
        if self._identify_future is not None or (
            self._reg_thread and self._reg_thread.isRunning()
        ):
            return
        self.att_status_label.setText("Identifying...")
        self.btn_identify.setEnabled(False)
        self._identify_future = self._executor.submit(
            self.controller.identify_from_preview
        )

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
            QMessageBox.warning(self, "Missing Info", "Enter user_id and full name.")
            return
        try:
            uid = int(uid_s)
        except ValueError:
            QMessageBox.warning(self, "User ID", "User ID must be an integer.")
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
            QMessageBox.information(self, "Registration", message)
            self.reg_status_label.setText("Success.")
        else:
            QMessageBox.warning(self, "Registration", message)
            self.reg_status_label.setText(f"Failed: {message}")

        self.register_progress.setValue(0)
        self._reg_thread = None
        self._reg_worker = None

    def _poll_worker_results(self) -> None:
        if self._identify_future is not None and self._identify_future.done():
            future = self._identify_future
            self._identify_future = None
            self.btn_identify.setEnabled(True)
            try:
                self._handle_identify_result(future.result())
            except Exception as exc:
                self.att_status_label.setText(f"Error: {exc}")

    def _handle_identify_result(self, res: dict) -> None:
        if not res.get("ok"):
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

    def _on_clock_in(self) -> None:
        r = self.controller.clock_in()
        self._update_sync_status()
        if r.get("success"):
            QMessageBox.information(self, "Clock In", r.get("message", "OK"))
        else:
            QMessageBox.warning(self, "Clock In", r.get("message", "Error"))

    def _on_clock_out(self) -> None:
        r = self.controller.clock_out()
        self._update_sync_status()
        if r.get("success"):
            QMessageBox.information(self, "Clock Out", r.get("message", "OK"))
        else:
            QMessageBox.warning(self, "Clock Out", r.get("message", "Error"))

    def _update_sync_status(self) -> None:
        label = getattr(self, "sync_status_label", None)
        if label is None:
            return

        status_fn = getattr(self.controller.attendance, "sync_status", None)
        if not callable(status_fn):
            label.setText("Chưa đọc được trạng thái đồng bộ web.")
            return

        status = status_fn()
        waiting = int(status.get("waiting", 0))
        permanent_failed = int(status.get("permanent_failed", 0))
        synced = int(status.get("synced", 0))

        if not self.controller.attendance.urls_configured():
            label.setText("Đồng bộ web chưa bật: thiếu URL check-in/check-out.")
        elif permanent_failed:
            label.setText(
                f"Đồng bộ web cần kiểm tra. Đang chờ: {waiting} | "
                f"Lỗi cần xử lý: {permanent_failed} | Đã đồng bộ: {synced}"
            )
        elif waiting:
            label.setText(
                f"Đang chờ đồng bộ web: {waiting} | Đã đồng bộ: {synced}"
            )
        else:
            label.setText(
                f"Đồng bộ web sẵn sàng. Đang chờ: 0 | Đã đồng bộ: {synced}"
            )

    def closeEvent(self, event) -> None:  # noqa: N802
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
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.controller.close()
        super().closeEvent(event)
