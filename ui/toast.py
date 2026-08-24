"""Toast notifications — thông báo nổi cho màn hình kiosk.

Trước đây mọi phản hồi của hệ thống đi qua một khối banner cố định nằm trong
cột phải của màn hình check-in, cộng thêm vài hộp thoại QDialog chặn màn hình.
Cả hai đều xấu và khó thấy: banner bị kẹp giữa các widget khác, còn hộp thoại
thì bắt người đứng trước máy phải bấm "Đã hiểu" mới đi tiếp được.

Ở đây thay bằng một lớp toast nổi lên trên mọi thứ, tự tắt, có hiệu ứng trượt
vào — và quan trọng nhất là **mang theo ảnh minh chứng**: đúng khung hình đã
được gửi kèm lên web khi check-in, cắt quanh khuôn mặt.

Ghi chú hiệu năng (máy chạy thật là RK3588S, không phải máy phát triển):

* Toàn bộ phần tĩnh của thẻ (bóng đổ, nền, chữ, ảnh) được vẽ **một lần** vào
  một QPixmap đệm. Mỗi khung hình động chỉ còn ``drawPixmap`` cộng vài nét vẽ
  cho vòng xoay, vệt sáng và thanh đếm ngược.
* Đồng hồ động chỉ chạy khi thật sự có thứ cần nhúc nhích, và tự dừng ngay khi
  toast đứng yên. Không có toast nào trên màn hình = không có timer nào chạy.
* ``UI_TOAST_ANIMATIONS=false`` tắt sạch hoạt ảnh nếu board quá yếu; toast vẫn
  hiện, chỉ là hiện thẳng ra.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QRadialGradient,
    QPen,
    QPixmap,
    QTextDocument,
)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from ui.robot_theme import current_theme, get_robot_pixmap

try:  # settings là tuỳ chọn — module này phải chạy được cả khi đứng một mình
    import config.settings as _settings

    ANIMATIONS_ENABLED = bool(getattr(_settings, "UI_TOAST_ANIMATIONS", True))
except Exception:  # pragma: no cover - chỉ xảy ra khi chạy tách khỏi app
    ANIMATIONS_ENABLED = True


# --------------------------------------------------------------------- kiểu
@dataclass(frozen=True)
class ToastKind:
    token: str  # tên trường màu trong Theme — màu lấy theo giao diện đang dùng
    heading: str  # tiêu đề mặc định
    icon: str  # tên icon trong robot_theme.ICONS_SVG
    timeout_ms: int  # 0 = ở lại tới khi bị thay thế


# Tiêu đề cố tình ngắn: nó nằm cùng dòng với giờ, dài ra là hai thứ chen nhau
# và thẻ trông chật. Chi tiết (check-in hay check-out, của ai) thuộc về phần
# thân bên dưới.
TOAST_KINDS: dict[str, ToastKind] = {
    "pending": ToastKind("primary", "ĐANG XỬ LÝ", "sending", 0),
    "ok": ToastKind("ok", "THÀNH CÔNG", "check", 6000),
    "offline": ToastKind("warn", "LƯU OFFLINE", "offline", 10000),
    "warn": ToastKind("warn", "CHÚ Ý", "alert", 8000),
    "error": ToastKind("error", "LỖI", "error", 10000),
    "spoof": ToastKind("error", "NGHI GIẢ MẠO", "alert", 10000),
    "info": ToastKind("info", "THÔNG TIN", "info", 7000),
}

# Kích thước — cố định để hai toast chồng nhau không so le bề ngang.
_SHADOW = 18  # lề dành cho bóng đổ, nằm ngoài thẻ
_CARD_W = 424
_RADIUS = 16
_RAIL = 3  # thanh màu bên trái, dạng viên thuốc thụt vào
_PAD_X = 15
_PAD_TOP = 14
_PAD_BOTTOM = 13
_AVATAR = 52  # ảnh minh chứng
_BADGE = 42  # huy hiệu icon khi lượt đó không có ảnh — nhỏ hơn ảnh, vì nó
# chỉ là ký hiệu chứ không mang thông tin
_GAP = 13
_PROGRESS_H = 2
_RAIL_INSET = 7  # khoảng cách từ mép thẻ tới thanh màu
_LEFT = _RAIL_INSET + _RAIL + _PAD_X  # mép trái của khối nội dung

_FONT_FAMILIES = ["Outfit", "Inter", "Segoe UI", "Noto Sans", "sans-serif"]


def _rgba(hex_color: str, alpha: float) -> QColor:
    colour = QColor(hex_color)
    colour.setAlphaF(alpha)
    return colour


def _font(size: int, weight: QFont.Weight, spacing: float = 0.0) -> QFont:
    font = QFont()
    font.setFamilies(_FONT_FAMILIES)
    font.setPixelSize(size)
    font.setWeight(weight)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def pixmap_from_jpeg(data: bytes | None) -> QPixmap | None:
    """JPEG thô (ảnh minh chứng gửi kèm lên web) -> QPixmap."""
    if not data:
        return None
    image = QImage()
    if not image.loadFromData(data, "JPG"):
        return None
    return QPixmap.fromImage(image)


class Toast(QWidget):
    """Một thẻ thông báo nổi, tự vẽ.

    Không dùng QLabel/QSS cho phần thân: thẻ có bóng đổ mềm, viền gradient,
    vòng sáng quanh icon và thanh đếm ngược — dựng bằng stylesheet thì vừa
    không ra được, vừa bắt Qt dựng lại layout mỗi khung hình.
    """

    dismissed = Signal(object)

    def __init__(
        self,
        parent: QWidget,
        kind: str,
        text: str,
        *,
        title: str | None = None,
        caption: str | None = None,
        image: QPixmap | None = None,
        timeout_ms: int | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

        self._cache: QPixmap | None = None
        self._hovered = False
        self._closing = False
        self._phase = 0.0  # 0..1, dùng cho vòng xoay "đang xử lý"
        self._sheen = 0.0  # 0..1, vệt sáng quét ngang một lần khi thành công
        self._sheen_active = False
        self._elapsed = QElapsedTimer()
        self._remaining_ms = 0
        self._frozen: tuple[float, float] | None = None  # (progress, phase) khi chụp ảnh

        self._anim: QPropertyAnimation | None = None
        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity)

        self._ticker = QTimer(self)
        self._ticker.setInterval(40)  # 25 fps là đủ mượt cho một thẻ nhỏ
        self._ticker.timeout.connect(self._on_tick)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.dismiss)

        self.set_content(
            kind, text, title=title, caption=caption, image=image, timeout_ms=timeout_ms
        )

    # ------------------------------------------------------------- nội dung
    def set_content(
        self,
        kind: str,
        text: str,
        *,
        title: str | None = None,
        caption: str | None = None,
        image: QPixmap | None = None,
        timeout_ms: int | None = None,
    ) -> None:
        """Đổi nội dung tại chỗ.

        Một lượt check-in đi qua hai trạng thái ("đang gửi" rồi "thành công").
        Đổi ngay trên thẻ đang hiện giữ được mạch nhìn của người dùng, thay vì
        cho một thẻ biến mất rồi một thẻ khác nhảy ra đúng chỗ đó.
        """
        self.kind_name = kind if kind in TOAST_KINDS else "info"
        self.kind = TOAST_KINDS[self.kind_name]
        self.title = (title or self.kind.heading).upper()
        self.text = text or ""
        self.caption = caption
        self.image = image
        self.stamp = time.strftime("%H:%M:%S")
        self.timeout_ms = self.kind.timeout_ms if timeout_ms is None else timeout_ms

        self._cache = None
        self._rebuild_geometry()
        self._start_life()
        self.update()

    def accent(self) -> str:
        """Màu nhấn của loại thông báo này, theo giao diện đang dùng."""
        theme = current_theme()
        return getattr(theme, self.kind.token, theme.primary)

    def _document(self, width: int) -> QTextDocument:
        theme = current_theme()
        doc = QTextDocument()
        doc.setDefaultFont(_font(13, QFont.Weight.Normal))
        doc.setDocumentMargin(0)
        doc.setDefaultStyleSheet(
            f"p {{ color: {theme.toast_ink}; line-height: 146%; margin: 0px; }}"
            f" b, strong {{ color: {theme.text}; }}"
        )
        doc.setHtml(f"<p>{self.text}</p>")
        doc.setTextWidth(width)
        return doc

    def _rebuild_geometry(self) -> None:
        text_w = _CARD_W - (_LEFT + _AVATAR + _GAP + _PAD_X)
        self._text_w = text_w
        doc = self._document(text_w)
        body_h = int(doc.size().height())
        caption_h = 16 if self.caption else 0

        self._title_h = QFontMetrics(_font(10, QFont.Weight.Black, 1.3)).height()
        text_block = self._title_h + 5 + body_h + caption_h
        self._slot = _AVATAR if self._has_image() else _BADGE
        # Thông báo ngắn (một dòng) mà chữ vẫn dính lên mép trên trong khi ảnh
        # cao hơn hẳn thì thẻ trông lệch — canh cả hai vào giữa khối cao nhất.
        block = max(self._slot, text_block)
        self._text_top = (block - text_block) // 2
        self._slot_top = (block - self._slot) // 2
        card_h = _PAD_TOP + block + _PAD_BOTTOM + _PROGRESS_H
        self._card_h = card_h
        self.resize(_CARD_W + 2 * _SHADOW, card_h + 2 * _SHADOW)

    def _has_image(self) -> bool:
        return self.image is not None and not self.image.isNull()

    def _slot_rect(self) -> QRectF:
        """Ô vuông chứa ảnh minh chứng hoặc huy hiệu icon."""
        return QRectF(
            _SHADOW + _LEFT + (_AVATAR - self._slot) / 2,
            _SHADOW + _PAD_TOP + self._slot_top,
            self._slot,
            self._slot,
        )

    # -------------------------------------------------------------- vòng đời
    def _start_life(self) -> None:
        self._dismiss_timer.stop()
        self._remaining_ms = self.timeout_ms
        self._elapsed.restart()
        if self.timeout_ms and not self._hovered:
            self._dismiss_timer.start(self.timeout_ms)
        if ANIMATIONS_ENABLED and self.kind_name in ("ok", "offline"):
            self._sheen = 0.0
            self._sheen_active = True
        self._sync_ticker()

    def _sync_ticker(self) -> None:
        """Chỉ chạy timer khi có thứ đang chuyển động."""
        needs = ANIMATIONS_ENABLED and (
            self._sheen_active
            or self.kind_name == "pending"
            or (self.timeout_ms > 0 and not self._closing)
        )
        if needs and not self._ticker.isActive():
            self._ticker.start()
        elif not needs and self._ticker.isActive():
            self._ticker.stop()

    def _on_tick(self) -> None:
        if self._sheen_active:
            self._sheen += 0.055
            if self._sheen >= 1.0:
                self._sheen_active = False
        if self.kind_name == "pending":
            self._phase = (self._phase + 0.022) % 1.0
        self._sync_ticker()
        self.update()

    def _progress(self) -> float:
        """Phần thời gian còn lại, 1.0 -> 0.0. Trả 1.0 nếu toast không tự tắt."""
        if self._frozen is not None:
            return self._frozen[0]
        if not self.timeout_ms:
            return 1.0
        if self._hovered:
            return max(0.0, min(1.0, self._remaining_ms / self.timeout_ms))
        left = self._remaining_ms - self._elapsed.elapsed()
        return max(0.0, min(1.0, left / self.timeout_ms))

    def invalidate_cache(self) -> None:
        """Bỏ pixmap đệm — gọi khi đổi giao diện, màu thẻ phải vẽ lại từ đầu."""
        self._cache = None
        self.update()

    def capture_pose(self, progress: float = 0.62, phase: float = 0.18) -> None:
        """Ghim thẻ ở một khoảnh khắc cố định để chụp ảnh minh hoạ."""
        self._frozen = (progress, phase)
        self._phase = phase
        self._sheen_active = False
        self._ticker.stop()
        self._dismiss_timer.stop()
        self.update()

    # ------------------------------------------------------------- tương tác
    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        # Dừng đồng hồ khi người dùng đang đọc: rê chuột/chạm vào toast nghĩa là
        # họ chưa đọc xong, tắt lúc đó là mất thông tin.
        self._remaining_ms = max(0, self._remaining_ms - self._elapsed.elapsed())
        self._dismiss_timer.stop()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._elapsed.restart()
        if self._remaining_ms > 0:
            self._dismiss_timer.start(self._remaining_ms)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.dismiss()
        event.accept()

    # ---------------------------------------------------------------- hoạt ảnh
    def slide_in(self, target: QPoint) -> None:
        if not ANIMATIONS_ENABLED:
            self.move(target)
            self.show()
            self.raise_()
            return
        start = QPoint(target.x() + 56, target.y())
        self.move(start)
        self.show()
        self.raise_()
        self._opacity.setOpacity(0.0)
        self._animate_pos(target, 340, QEasingCurve.Type.OutCubic)
        self._animate_opacity(1.0, 260)

    def slide_to(self, target: QPoint) -> None:
        """Trượt về chỗ mới khi một toast phía trên biến mất."""
        if not ANIMATIONS_ENABLED or not self.isVisible():
            self.move(target)
            return
        if self.pos() == target:
            return
        self._animate_pos(target, 220, QEasingCurve.Type.OutCubic)

    def _animate_pos(self, target: QPoint, ms: int, easing) -> None:
        # Dùng lại đúng một đối tượng animation cho vị trí. Nếu tạo mới mỗi
        # lần, hai animation có thể cùng chạy và giành nhau thuộc tính `pos`,
        # và cũng không còn cách nào dừng cái đang chạy khi cần đặt thẳng vị
        # trí (xem snap_to).
        if self._anim is None:
            self._anim = QPropertyAnimation(self, b"pos", self)
        anim = self._anim
        anim.stop()
        anim.setDuration(ms)
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.setEasingCurve(easing)
        anim.start()

    def snap_to(self, target: QPoint) -> None:
        """Đặt thẳng vị trí, huỷ hoạt ảnh đang chạy.

        Dùng khi cửa sổ đổi kích thước: nếu chỉ ``move()`` mà không dừng hoạt
        ảnh, animation đang chạy sẽ kéo thẻ về đúng chỗ cũ ngay sau đó và thẻ
        nằm lệch ra ngoài mép cửa sổ.
        """
        if self._anim is not None:
            self._anim.stop()
        self.move(target)

    def _animate_opacity(self, target: float, ms: int, on_done=None) -> None:
        anim = QPropertyAnimation(self._opacity, b"opacity", self)
        anim.setDuration(ms)
        anim.setStartValue(self._opacity.opacity())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        if on_done is not None:
            anim.finished.connect(on_done)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._dismiss_timer.stop()
        self._ticker.stop()
        if not ANIMATIONS_ENABLED or not self.isVisible():
            self._finish_dismiss()
            return
        self._animate_pos(
            QPoint(self.x() + 48, self.y()), 220, QEasingCurve.Type.InCubic
        )
        self._animate_opacity(0.0, 200, self._finish_dismiss)

    def _finish_dismiss(self) -> None:
        self.dismissed.emit(self)
        self.hide()
        self.deleteLater()

    # ------------------------------------------------------------------- vẽ
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._cache is None:
            self._cache = self._render_static()
        painter.drawPixmap(0, 0, self._cache)

        card = QRectF(_SHADOW, _SHADOW, _CARD_W, self._card_h)
        path = QPainterPath()
        path.addRoundedRect(card, _RADIUS, _RADIUS)

        accent_hex = self.accent()
        accent = QColor(accent_hex)

        # Vệt sáng quét ngang một lần — dấu hiệu "vừa có chuyện tốt xảy ra".
        if self._sheen_active and self._sheen > 0.0:
            painter.save()
            painter.setClipPath(path)
            span = _CARD_W * 0.45
            x = card.left() - span + (_CARD_W + span * 2) * self._sheen
            grad = QLinearGradient(x - span / 2, 0, x + span / 2, 0)
            grad.setColorAt(0.0, _rgba("#ffffff", 0.0))
            grad.setColorAt(0.5, _rgba("#ffffff", 0.10))
            grad.setColorAt(1.0, _rgba("#ffffff", 0.0))
            painter.fillRect(card, grad)
            painter.restore()

        # Vòng sáng quay quanh icon khi đang xử lý.
        if self.kind_name == "pending" and not self._has_image():
            ring = self._slot_rect().adjusted(-4, -4, 4, 4)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(_rgba(accent_hex, 0.18), 2.0)
            painter.setPen(pen)
            painter.drawEllipse(ring)
            pen = QPen(accent, 2.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(ring, int(-self._phase * 360 * 16), 100 * 16)

        # Nút đóng, chỉ hiện khi rê chuột vào — lúc bình thường thẻ phải sạch.
        if self._hovered:
            painter.setPen(QPen(_rgba("#e2e8f0", 0.5), 1.4))
            cx = card.right() - 14
            cy = card.top() + 13
            painter.drawLine(cx - 3.5, cy - 3.5, cx + 3.5, cy + 3.5)
            painter.drawLine(cx + 3.5, cy - 3.5, cx - 3.5, cy + 3.5)

        # Thanh đếm ngược ở đáy thẻ.
        progress = self._progress()
        if self.timeout_ms and progress > 0.0:
            painter.save()
            painter.setClipPath(path)
            bar = QRectF(
                card.left(),
                card.bottom() - _PROGRESS_H,
                card.width() * progress,
                _PROGRESS_H,
            )
            grad = QLinearGradient(bar.left(), 0, card.right(), 0)
            grad.setColorAt(0.0, _rgba(accent_hex, 0.35))
            grad.setColorAt(1.0, accent)
            painter.fillRect(bar, grad)
            painter.restore()

        if self._hovered:
            painter.setBrush(_rgba("#ffffff", 0.035))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(path)

        painter.end()

    def _render_static(self) -> QPixmap:
        """Vẽ toàn bộ phần không đổi vào một pixmap đệm."""
        ratio = self.devicePixelRatioF()
        pix = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        card = QRectF(_SHADOW, _SHADOW, _CARD_W, self._card_h)
        theme = current_theme()
        accent_hex = self.accent()
        accent = QColor(accent_hex)

        # Bóng đổ: vài lớp bo tròn nhoè dần. Rẻ hơn hẳn QGraphicsDropShadowEffect
        # (thứ bắt Qt dựng lại cả widget qua một bộ đệm mờ mỗi khung hình).
        painter.setPen(Qt.PenStyle.NoPen)
        # Đậm dần vào sát mép thẻ: hai toast xếp chồng trên một nền lắm chữ thì
        # chính vùng tối này tách chúng ra khỏi nhau và khỏi nền.
        for i in range(8, 0, -1):
            spread = i * 1.8
            painter.setBrush(_rgba("#000000", 0.035 if i > 3 else 0.075))
            painter.drawRoundedRect(
                card.adjusted(-spread, -spread + 3, spread, spread + 4),
                _RADIUS + spread * 0.6,
                _RADIUS + spread * 0.6,
            )
        # Quầng màu nhấn hắt ra sau thẻ. Rất nhạt: đủ để thẻ không như dán lên
        # nền, chưa tới mức thành một vệt sáng loè.
        for i in range(4, 0, -1):
            spread = i * 2.2
            painter.setBrush(_rgba(accent_hex, 0.016))
            painter.drawRoundedRect(
                card.adjusted(-spread, -spread + 2, spread, spread + 3),
                _RADIUS + spread * 0.6,
                _RADIUS + spread * 0.6,
            )

        path = QPainterPath()
        path.addRoundedRect(card, _RADIUS, _RADIUS)

        # Nền thẻ: gradient xanh đen, pha nhẹ màu nhấn ở góc trên trái.
        # Đục hoàn toàn: thẻ hay nằm đè lên bảng đồng bộ và ô camera, chỉ cần
        # hở vài phần trăm là chữ phía sau lộ ra sau chữ của thẻ, đọc rất rối.
        body = QLinearGradient(card.topLeft(), card.bottomRight())
        body.setColorAt(0.0, QColor(theme.toast_top))
        body.setColorAt(0.6, QColor(theme.toast_bottom).lighter(108))
        body.setColorAt(1.0, QColor(theme.toast_bottom))
        painter.setBrush(body)
        painter.drawPath(path)

        tint = QLinearGradient(card.topLeft(), card.bottomLeft())
        tint.setColorAt(0.0, _rgba(accent_hex, 0.085))
        tint.setColorAt(0.75, _rgba(accent_hex, 0.0))
        painter.setBrush(tint)
        painter.drawPath(path)

        # Vệt sáng mỏng chạy dọc mép trên — thẻ trông như có bề dày, bắt sáng
        # từ trên xuống thay vì là một hình chữ nhật phẳng dán lên nền.
        painter.save()
        painter.setClipPath(path)
        gloss = QLinearGradient(card.topLeft(), QPointF(card.left(), card.top() + 22))
        gloss.setColorAt(0.0, _rgba("#ffffff", 0.07))
        gloss.setColorAt(1.0, _rgba("#ffffff", 0.0))
        painter.setBrush(gloss)
        painter.drawRect(QRectF(card.left(), card.top(), card.width(), 22))
        painter.restore()

        # Viền: sáng ở trên (bắt sáng), nhạt dần xuống dưới.
        border = QLinearGradient(card.topLeft(), card.bottomLeft())
        border.setColorAt(0.0, _rgba("#ffffff", 0.13))
        border.setColorAt(0.5, _rgba(accent_hex, 0.16))
        border.setColorAt(1.0, _rgba("#ffffff", 0.04))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 1.1))
        painter.drawPath(path)

        # Thanh màu bên trái: viên thuốc thụt vào hai đầu. Bản cũ là một dải
        # đặc chạy hết chiều cao kèm quầng loang sang 90px — nó chiếm chỗ và
        # làm thẻ trông nặng nề hơn nội dung thật sự có.
        painter.setPen(Qt.PenStyle.NoPen)
        rail = QLinearGradient(card.left(), card.top(), card.left(), card.bottom())
        rail.setColorAt(0.0, accent.lighter(120))
        rail.setColorAt(1.0, accent.darker(112))
        painter.setBrush(rail)
        painter.drawRoundedRect(
            QRectF(
                card.left() + _RAIL_INSET,
                card.top() + 13,
                _RAIL,
                card.height() - 26 - _PROGRESS_H,
            ),
            _RAIL / 2,
            _RAIL / 2,
        )

        slot = self._slot_rect()

        # Quầng sáng toả ra sau ảnh/icon: mắt rơi vào ảnh minh chứng trước,
        # chữ sau — đúng thứ tự người ta cần đọc một thông báo điểm danh.
        painter.save()
        painter.setClipPath(path)
        spot = QRadialGradient(slot.center(), _AVATAR * 1.5)
        spot.setColorAt(0.0, _rgba(accent_hex, 0.10))
        spot.setColorAt(1.0, _rgba(accent_hex, 0.0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(spot)
        painter.drawPath(path)
        painter.restore()

        if self._has_image():
            self._paint_evidence(painter, slot)
        else:
            self._paint_icon_badge(painter, slot)

        text_x = _SHADOW + _LEFT + _AVATAR + _GAP
        y = _SHADOW + _PAD_TOP + self._text_top

        # Dòng tiêu đề: chữ nhỏ, giãn, in hoa — nhìn là biết loại thông báo.
        title_font = _font(10, QFont.Weight.Black, 1.3)
        painter.setFont(title_font)
        painter.setPen(accent)
        title_h = QFontMetrics(title_font).height()
        painter.drawText(
            QRectF(text_x, y, self._text_w, title_h),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.title,
        )

        # Giờ, canh phải cùng dòng với tiêu đề.
        painter.setFont(_font(10, QFont.Weight.Medium, 0.2))
        painter.setPen(_rgba(theme.text_faint, 1.0))
        painter.drawText(
            QRectF(text_x, y, self._text_w, title_h),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            self.stamp,
        )

        y += title_h + 5

        # Thân thông báo — nhận HTML vì các chỗ gọi cũ vẫn gửi <br>, <span>.
        doc = self._document(self._text_w)
        painter.save()
        painter.translate(text_x, y)
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.palette.setColor(QPalette.ColorRole.Text, QColor(theme.toast_ink))
        doc.documentLayout().draw(painter, ctx)
        painter.restore()
        y += int(doc.size().height())

        if self.caption:
            painter.setFont(_font(10, QFont.Weight.Medium, 0.4))
            painter.setPen(_rgba(theme.text_faint, 0.95))
            painter.drawText(
                QRectF(text_x, y + 2, self._text_w, 14),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self.caption,
            )

        # Rãnh của thanh đếm ngược.
        painter.save()
        painter.setClipPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_rgba("#ffffff", 0.05))
        painter.drawRect(
            QRectF(
                card.left(), card.bottom() - _PROGRESS_H, card.width(), _PROGRESS_H
            )
        )
        painter.restore()

        painter.end()
        return pix

    def _paint_icon_badge(self, painter: QPainter, rect: QRectF) -> None:
        accent_hex = self.accent()
        painter.setPen(Qt.PenStyle.NoPen)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, _rgba(accent_hex, 0.24))
        grad.setColorAt(1.0, _rgba(accent_hex, 0.08))
        painter.setBrush(grad)
        painter.drawEllipse(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_rgba(accent_hex, 0.40), 1.2))
        painter.drawEllipse(rect.adjusted(0.6, 0.6, -0.6, -0.6))

        size = 20
        icon = get_robot_pixmap(self.kind.icon, size, accent_hex)
        painter.drawPixmap(
            int(rect.center().x() - size / 2), int(rect.center().y() - size / 2), icon
        )

    def _paint_evidence(self, painter: QPainter, rect: QRectF) -> None:
        """Ảnh minh chứng: đúng khung hình đã gửi kèm lên web.

        Bo góc, viền màu nhấn, kèm một huy hiệu nhỏ ở góc dưới cho biết kết quả
        — nhìn một cái là biết ai vừa được ghi nhận, không cần đọc chữ.
        """
        accent_hex = self.accent()
        clip = QPainterPath()
        clip.addRoundedRect(rect, 14, 14)

        side = int(rect.width())
        scaled = self.image.scaled(
            side,
            side,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.save()
        painter.setClipPath(clip)
        painter.drawPixmap(
            int(rect.left() - (scaled.width() - side) / 2),
            int(rect.top() - (scaled.height() - side) / 2),
            scaled,
        )
        # Tối nhẹ mép dưới để huy hiệu không chìm vào ảnh sáng.
        shade = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        shade.setColorAt(0.55, _rgba("#000000", 0.0))
        shade.setColorAt(1.0, _rgba("#000000", 0.45))
        painter.fillRect(rect, shade)
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_rgba(accent_hex, 0.65), 1.3))
        painter.drawPath(clip)

        badge = 19
        glyph = 11
        bx = rect.right() - badge + 4
        by = rect.bottom() - badge + 4
        badge_rect = QRectF(bx, by, badge, badge)
        theme = current_theme()
        painter.setPen(QPen(QColor(theme.toast_bottom), 1.8))
        painter.setBrush(QColor(accent_hex))
        painter.drawEllipse(badge_rect)
        icon = get_robot_pixmap(self.kind.icon, glyph, theme.bg)
        painter.drawPixmap(
            int(bx + (badge - glyph) / 2), int(by + (badge - glyph) / 2), icon
        )


class ToastManager(QObject):
    """Xếp toast ở góc trên–phải của cửa sổ và giữ chúng không đè lên nhau."""

    def __init__(
        self,
        host: QWidget,
        *,
        margin: int = 24,
        margin_top: int = 26,
        spacing: int = 13,
        max_visible: int = 3,
    ) -> None:
        super().__init__(host)
        self.host = host
        self.margin = margin
        # Lề trên tách riêng khỏi lề phải: cột toast chiếm nguyên góc trên–phải
        # nên mọi nút bấm phải tránh chỗ này ra (xem thanh tiêu đề của các trang
        # trong main_window — nút đổi giao diện nằm bên trái, cạnh tiêu đề).
        self.margin_top = margin_top
        self.spacing = spacing
        self.max_visible = max_visible
        self._toasts: list[Toast] = []
        host.installEventFilter(self)

    # ------------------------------------------------------------------ API
    def show(
        self,
        kind: str,
        text: str,
        *,
        title: str | None = None,
        caption: str | None = None,
        image: QPixmap | None = None,
        image_jpeg: bytes | None = None,
        timeout_ms: int | None = None,
        key: str | None = None,
    ) -> Toast:
        """Hiện một toast. ``key`` trùng nhau thì thay tại chỗ, không xếp chồng."""
        if image is None and image_jpeg is not None:
            image = pixmap_from_jpeg(image_jpeg)

        if key is not None:
            for toast in self._toasts:
                if toast.key == key and not toast._closing:
                    toast.set_content(
                        kind,
                        text,
                        title=title,
                        caption=caption,
                        image=image,
                        timeout_ms=timeout_ms,
                    )
                    self._relayout()
                    return toast

        toast = Toast(
            self.host,
            kind,
            text,
            title=title,
            caption=caption,
            image=image,
            timeout_ms=timeout_ms,
            key=key,
        )
        toast.dismissed.connect(self._on_dismissed)
        self._toasts.append(toast)

        # Quá nhiều thẻ cùng lúc thì màn hình thành một bức tường chữ; đẩy thẻ
        # cũ nhất đi thay vì để chúng tràn xuống dưới. Chỉ đếm thẻ còn sống:
        # thẻ đang chạy hoạt ảnh biến mất vẫn nằm trong danh sách thêm vài trăm
        # mili-giây nữa, đếm cả nó thì lần dọn sau thành vô hiệu.
        alive = self.visible_toasts()
        while len(alive) > self.max_visible:
            alive.pop(0).dismiss()

        toast.slide_in(self._slot_pos(self._visible_index(toast)))
        self._relayout()
        return toast

    def dismiss(self, key: str) -> None:
        for toast in list(self._toasts):
            if toast.key == key:
                toast.dismiss()

    def dismiss_all(self) -> None:
        for toast in list(self._toasts):
            toast.dismiss()

    def refresh_theme(self) -> None:
        """Vẽ lại các thẻ đang hiện bằng bảng màu mới."""
        for toast in self._toasts:
            toast.invalidate_cache()

    def visible_toasts(self) -> list[Toast]:
        """Các thẻ còn sống, theo thứ tự từ trên xuống."""
        return [t for t in self._toasts if not t._closing]

    # -------------------------------------------------------------- nội bộ
    def _visible_index(self, toast: Toast) -> int:
        alive = self.visible_toasts()
        return alive.index(toast) if toast in alive else 0

    def _slot_pos(self, index: int) -> QPoint:
        # Toạ độ tính theo widget (đã gồm lề bóng đổ), nên phải trừ _SHADOW để
        # mép *thẻ* — chứ không phải mép bóng — cách viền cửa sổ đúng `margin`.
        x = self.host.width() - _CARD_W - self.margin - _SHADOW
        y = self.margin_top - _SHADOW
        for toast in self.visible_toasts()[:index]:
            y += toast._card_h + self.spacing
        return QPoint(x, y)

    def _relayout(self) -> None:
        for i, toast in enumerate(self.visible_toasts()):
            toast.raise_()
            toast.slide_to(self._slot_pos(i))

    def _on_dismissed(self, toast: Toast) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
        self._relayout()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.host and event.type() == QEvent.Type.Resize:
            for i, toast in enumerate(self.visible_toasts()):
                toast.snap_to(self._slot_pos(i))
        return False
