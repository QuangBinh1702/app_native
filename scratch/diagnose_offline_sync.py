"""Chẩn đoán chức năng điểm danh offline trên RK3588S.

Chạy trên board:

    cd ~/app_native
    python scratch/diagnose_offline_sync.py

Rồi rút Wi-Fi và chạy lại để so sánh. Script chỉ đọc/ghi thử, không gửi
điểm danh thật lên web.
"""

from __future__ import annotations

import os
import platform
import socket
import sqlite3
import ssl
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from attendance_sync import (  # noqa: E402
    SYNC_DB_PATH,
    AttendanceSyncQueue,
    configured_timezone,
    local_now,
    utc_now_iso,
)
from env import NativeAppConfig  # noqa: E402

OK = "  [OK]  "
WARN = "  [CẢNH BÁO] "
BAD = "  [LỖI] "


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def check_platform() -> None:
    section("1. Môi trường")
    print(f"  Python      : {platform.python_version()} ({sys.executable})")
    print(f"  Hệ điều hành: {platform.platform()}")
    print(f"  Máy         : {platform.machine()}")
    if hasattr(os, "geteuid"):
        print(f"  UID hiện tại: {os.geteuid()} (0 = root)")


def check_clock() -> None:
    section("2. Đồng hồ hệ thống")
    os_now = datetime.now().astimezone()
    print(f"  Giờ theo OS : {os_now.isoformat()}")
    print(f"  Múi giờ OS  : {os_now.tzname()} (offset {os_now.utcoffset()})")

    forced = configured_timezone()
    if forced is not None:
        print(f"  Ép múi giờ  : APP_NATIVE_TZ_OFFSET_HOURS -> {forced}")
    now = local_now()
    print(f"  Sẽ gửi lên web (occurred_at): {utc_now_iso()}")

    if os_now.utcoffset() is not None and os_now.utcoffset().total_seconds() == 0:
        if forced is None:
            print(
                BAD
                + "Múi giờ đang là UTC+00:00. Điểm danh lúc 17:02 sẽ được ghi\n"
                "         thành 10:02 nếu web bỏ qua phần offset."
            )
            print("         Sửa: sudo timedatectl set-timezone Asia/Ho_Chi_Minh")
            print("         Hoặc: thêm APP_NATIVE_TZ_OFFSET_HOURS=7 vào .env")
        else:
            print(
                OK
                + f"OS đang ở UTC nhưng đã được ép về {forced} — giờ gửi đi sẽ đúng."
            )
    else:
        print(OK + "Múi giờ hợp lệ.")

    if now.year < 2024:
        print(
            BAD
            + "Đồng hồ sai (trước 2024). RK3588S không có pin RTC nên khi khởi "
            "động lúc mất mạng sẽ không đồng bộ được NTP."
        )
        print(
            "         Hậu quả: occurred_at của bản ghi offline bị sai, và TLS "
            "sẽ báo lỗi certificate not yet valid."
        )
        print("         Khắc phục: gắn pin RTC, hoặc `sudo hwclock -w` sau khi có mạng.")
    else:
        print(OK + "Đồng hồ hợp lệ.")

    if now.utcoffset() is not None and now.utcoffset().total_seconds() == 0:
        print(
            WARN
            + "Offset = UTC+00:00. Nếu Windows đang chạy UTC+07:00 thì hai máy "
            "sẽ ghi lệch ngày. Đặt: `sudo timedatectl set-timezone Asia/Ho_Chi_Minh`."
        )


def check_dns_and_tcp(url: str, label: str) -> None:
    section(f"3. Mạng tới {label}")
    if not url:
        print(BAD + "URL chưa cấu hình trong .env")
        return

    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    print(f"  URL         : {url}")
    print(f"  Host / port : {host} : {port}")

    started = time.monotonic()
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        dns_ms = (time.monotonic() - started) * 1000
        addrs = sorted({info[4][0] for info in infos})
        print(f"  DNS         : {dns_ms:.0f} ms -> {', '.join(addrs)}")
        if dns_ms > 2000:
            print(
                WARN
                + f"DNS mất {dns_ms / 1000:.1f}s. Trên Linux, timeout của requests "
                "KHÔNG bao gồm getaddrinfo, nên mỗi lần bấm điểm danh sẽ treo "
                "đúng chừng đó giây."
            )
        else:
            print(OK + "DNS nhanh.")
    except Exception as exc:
        dns_ms = (time.monotonic() - started) * 1000
        print(f"  DNS         : thất bại sau {dns_ms:.0f} ms — {type(exc).__name__}: {exc}")
        if dns_ms > 2000:
            print(
                BAD
                + "DNS thất bại CHẬM. Đây là nguyên nhân chính khiến app đứng "
                "hình trên RK3588S khi mất Wi-Fi (trên Windows lỗi này trả về "
                "gần như tức thì)."
            )
            print(
                "         Khắc phục: bản vá đã thêm pre-flight có timeout cứng "
                "(APP_NATIVE_DNS_TIMEOUT_SEC, mặc định 2.5s)."
            )
        else:
            print(OK + "Thất bại nhanh — hàng đợi offline sẽ nhận bản ghi ngay.")
        return

    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=5.0) as raw:
            tcp_ms = (time.monotonic() - started) * 1000
            print(f"  TCP connect : {tcp_ms:.0f} ms")
            if parts.scheme == "https":
                started = time.monotonic()
                ctx = ssl.create_default_context()
                with ctx.wrap_socket(raw, server_hostname=host):
                    print(f"  TLS         : {(time.monotonic() - started) * 1000:.0f} ms")
                print(OK + "Kết nối HTTPS bình thường.")
    except ssl.SSLCertVerificationError as exc:
        print(BAD + f"TLS lỗi chứng chỉ: {exc}")
        print(
            "         Gần như chắc chắn do đồng hồ sai (xem mục 2). Lỗi này bị "
            "xếp là 'tạm thời' nên bản ghi sẽ nằm mãi trong hàng đợi mà không "
            "bao giờ đồng bộ."
        )
    except Exception as exc:
        print(f"  TCP/TLS     : thất bại — {type(exc).__name__}: {exc}")


def check_outbox() -> None:
    section("4. Hàng đợi offline (SQLite)")
    path = Path(SYNC_DB_PATH)
    print(f"  File        : {path}")
    print(f"  Thư mục ghi được: {os.access(path.parent, os.W_OK)}")

    if path.exists():
        stat = path.stat()
        print(f"  Kích thước  : {stat.st_size} bytes")
        if hasattr(os, "geteuid"):
            print(f"  Chủ sở hữu  : uid={stat.st_uid} gid={stat.st_gid}")
            if stat.st_uid == 0 and os.geteuid() != 0:
                print(
                    BAD
                    + "File thuộc về root nhưng app đang chạy bằng user thường. "
                    "Mọi lần ghi sẽ báo 'attempt to write a readonly database'."
                )
                print(
                    "         Khắc phục: "
                    f"sudo chown -R $USER:$USER {path.parent}"
                )
        print(f"  Ghi được    : {os.access(path, os.W_OK)}")
    else:
        print("  File chưa tồn tại — sẽ được tạo ở lần điểm danh đầu tiên.")

    try:
        queue = AttendanceSyncQueue()
    except Exception as exc:
        print(BAD + f"Không mở được hàng đợi: {type(exc).__name__}: {exc}")
        return

    try:
        with sqlite3.connect(queue.db_path, timeout=5.0) as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        print(f"  Journal mode: {mode}")
        if str(mode).lower() != "wal":
            print(
                WARN
                + "Không dùng được WAL (thường gặp khi project nằm trên thẻ nhớ "
                "vfat/exFAT hoặc thư mục mount qua mạng). Vẫn chạy được nhưng chậm hơn."
            )
    except Exception as exc:
        print(WARN + f"Không đọc được journal_mode: {exc}")

    # Ghi thử rồi xoá, để chắc chắn hàng đợi thực sự ghi được.
    probe_id = "diagnose-probe"
    try:
        queue.enqueue(
            event_type="check_in",
            user_id=-999,
            user_name="__diagnose__",
            image_jpeg=None,
            event_id=probe_id,
        )
        with sqlite3.connect(queue.db_path, timeout=5.0) as conn:
            conn.execute(
                "DELETE FROM attendance_sync_events WHERE user_id = -999"
            )
            conn.commit()
        print(OK + "Ghi và xoá thử thành công — hàng đợi offline hoạt động.")
    except Exception as exc:
        print(BAD + f"Không ghi được hàng đợi: {type(exc).__name__}: {exc}")
        return

    section("5. Thống kê hiện tại")
    day = queue.day_report()
    print(f"  {day['label']}:")
    print(f"    Số lượt mất mạng      : {day['outages']} (đang mất: {day['outages_open']})")
    print(f"    Điểm danh lưu offline : {day['offline_events']}")
    print(f"    Đã đồng bộ            : {day['offline_synced']}")
    print(f"    Còn chờ đồng bộ       : {day['offline_waiting']}")
    print(f"    Lỗi cần xử lý         : {day['offline_permanent_failed']}")
    print(f"    Gửi thẳng lên web     : {day['online_events']}")

    outages = queue.list_outages()
    if outages:
        print("\n  Chi tiết các lượt mất mạng hôm nay:")
        for row in outages:
            ended = row["ended_at"] or "chưa khôi phục"
            print(
                f"    - {row['started_at']} -> {ended} | "
                f"{row['queued_events']} bản ghi | {row['last_error'] or ''}"
            )

    total = queue.counts()
    print(f"\n  Tổng tích luỹ toàn thiết bị: {total}")


def main() -> int:
    print("Chẩn đoán điểm danh offline — app_native")
    check_platform()
    check_clock()

    try:
        cfg = NativeAppConfig()
    except Exception as exc:
        print(BAD + f"Không đọc được cấu hình .env: {exc}")
        return 1

    check_dns_and_tcp(cfg.checkin_url, "check-in")
    check_dns_and_tcp(cfg.checkout_url, "check-out")
    check_outbox()
    print("\nXong.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
