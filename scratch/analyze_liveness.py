"""Đọc bộ dữ liệu liveness đã thu và tính ra ngưỡng nên đặt.

Chạy sau khi đã thu đủ mẫu bằng ``LIVENESS_CAPTURE_DIR`` (xem
``module/face_liveness/liveness_capture.py``)::

    python scratch/analyze_liveness.py data/liveness_ds

Cần ít nhất một ít mẫu nhãn ``real`` và một ít nhãn ``spoof`` thì mới tính được
đánh đổi. Có mỗi một nhãn thì script chỉ in phân phối.

Hai loại lỗi, và chúng KHÔNG ngang giá nhau với một hệ thống chấm công:

* **FRR** — mặt thật bị từ chối. Phiền, nhưng bấm lại là xong.
* **FAR** — giả mạo được cho qua. Đây là lỗi thật sự: một lượt chấm công gian.

Nên script ưu tiên đè FAR xuống 0 rồi mới xét FRR, chứ không đi tìm điểm cân
bằng EER như bài toán phân loại thông thường.
"""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

REAL_LABELS = {"real", "that", "live"}
SPOOF_LABELS = {"spoof", "fake", "gia", "attack"}


def load(root: Path) -> dict[str, list[dict]]:
    csv_path = root / "liveness_log.csv"
    if not csv_path.exists():
        sys.exit(f"Không thấy {csv_path}. Đã chạy với LIVENESS_CAPTURE_DIR chưa?")
    rows = defaultdict(list)
    with csv_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                row["_score"] = float(row["real_score"])
                row["_pad"] = float(row.get("pad_percent") or "nan")
            except (TypeError, ValueError):
                continue
            rows[(row.get("label") or "unlabeled").strip().lower()].append(row)
    return rows


def quantile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def describe(name: str, rows: list[dict]) -> None:
    scores = [r["_score"] for r in rows]
    pads = [r["_pad"] for r in rows if r["_pad"] == r["_pad"]]
    print(f"\n  {name}  (n={len(scores)})")
    if not scores:
        return
    print(
        f"    điểm 'thật' : min={min(scores)*100:6.2f}%  p05={quantile(scores,0.05)*100:6.2f}%"
        f"  trung vị={quantile(scores,0.5)*100:6.2f}%  p95={quantile(scores,0.95)*100:6.2f}%"
        f"  max={max(scores)*100:6.2f}%"
    )
    if pads:
        print(
            f"    % crop bịa  : trung vị={quantile(pads,0.5):5.1f}%  max={max(pads):5.1f}%"
        )
    by_source = defaultdict(int)
    for r in rows:
        by_source[r.get("source") or "?"] += 1
    print(f"    nguồn       : {dict(by_source)}")


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "data/liveness_ds")
    groups = load(root)

    print(f"Bộ dữ liệu: {root.resolve()}")
    for label in sorted(groups):
        describe(f"nhãn {label!r}", groups[label])

    real = [r["_score"] for lab, rs in groups.items() if lab in REAL_LABELS for r in rs]
    spoof = [r["_score"] for lab, rs in groups.items() if lab in SPOOF_LABELS for r in rs]

    if not real or not spoof:
        print(
            "\nCần cả mẫu 'real' lẫn 'spoof' mới tính được ngưỡng.\n"
            "Chạy một phiên với LIVENESS_CAPTURE_LABEL=real và một phiên với =spoof."
        )
        return 0

    print(f"\n{'='*66}\nĐÁNH ĐỔI THEO NGƯỠNG   (real n={len(real)}, spoof n={len(spoof)})\n{'='*66}")
    print(f"  {'ngưỡng':>8}  {'FRR (thật bị chặn)':>22}  {'FAR (giả lọt)':>20}")

    best = None
    for i in range(1, 20):
        th = i / 20.0
        frr = sum(1 for s in real if s < th) / len(real)
        far = sum(1 for s in spoof if s >= th) / len(spoof)
        mark = "   <-- đang dùng" if abs(th - 0.5) < 1e-9 else ""
        print(
            f"  {th:8.2f}  {frr*100:9.1f}% ({sum(1 for s in real if s < th):3d}/{len(real):3d})"
            f"  {far*100:9.1f}% ({sum(1 for s in spoof if s >= th):3d}/{len(spoof):3d}){mark}"
        )
        # Ngưỡng thấp nhất chặn sạch giả mạo — thấp nhất để đỡ làm phiền người thật.
        if far == 0.0 and best is None:
            best = (th, frr)

    print()
    if best is None:
        worst_spoof = max(spoof)
        print(
            "  ⚠ KHÔNG có ngưỡng nào chặn hết mẫu giả mạo: mẫu giả cao điểm nhất đạt "
            f"{worst_spoof*100:.2f}%, chồng lấn hoàn toàn với mặt thật.\n"
            "    Nghĩa là chỉnh ngưỡng KHÔNG cứu được — phải thêm tín hiệu khác\n"
            "    (kiểm tra chuyển động/thị sai, hoặc liveness chủ động: nháy mắt, quay đầu)."
        )
    else:
        th, frr = best
        print(
            f"  → Ngưỡng thấp nhất chặn sạch giả mạo trong bộ này: {th:.2f} "
            f"(khi đó {frr*100:.1f}% mặt thật bị bắt thử lại).\n"
            f"    Đặt vào .env:  LIVENESS_THRESHOLD={th:.2f}\n"
            "    Lưu ý: con số chỉ đúng trong phạm vi kiểu tấn công bạn đã thu.\n"
            "    Nhớ thu cả kiểu nghiêng điện thoại, vì đó là kiểu đang lọt."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
