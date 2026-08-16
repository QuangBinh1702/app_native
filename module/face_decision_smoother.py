from __future__ import annotations

from collections import Counter, deque
from copy import deepcopy


def bbox_iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, ax2, ay2 = [float(v) for v in a]
    bx1, by1, bx2, by2 = [float(v) for v in b]
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    if union <= 0.0:
        return 0.0
    return inter / union


class FaceDecisionSmoother:
    def __init__(
        self,
        window_size: int = 5,
        known_min_hits: int = 3,
        known_min_known: int = 2,
        known_min_confidence: float = 0.75,
        fake_window: int = 3,
        fake_min_hits: int = 2,
        fake_immediate_threshold: float = 0.90,
        track_iou_threshold: float = 0.30,
        max_missed_frames: int = 3,
    ):
        self.window_size = window_size
        self.known_min_hits = known_min_hits
        self.known_min_known = known_min_known
        self.known_min_confidence = known_min_confidence
        self.fake_window = fake_window
        self.fake_min_hits = fake_min_hits
        self.fake_immediate_threshold = fake_immediate_threshold
        self.track_iou_threshold = track_iou_threshold
        self.max_missed_frames = max_missed_frames
        self._next_track_id = 1
        self._tracks: dict[int, dict] = {}

    def smooth(self, face_results: list[dict]) -> list[dict]:
        matched_track_ids = set()
        smoothed = []
        for result in face_results:
            track_id = self._match_track(result)
            if track_id is None:
                track_id = self._next_track_id
                self._next_track_id += 1
                self._tracks[track_id] = {
                    "bbox": result["bbox"],
                    "history": deque(maxlen=self.window_size),
                    "missed": 0,
                }

            track = self._tracks[track_id]
            track["bbox"] = result["bbox"]
            track["missed"] = 0
            track["history"].append(deepcopy(result))
            matched_track_ids.add(track_id)

            current = deepcopy(result)
            current["debug_track_id"] = track_id
            smoothed.append(self._smooth_track(current, list(track["history"])))

        self._age_unmatched_tracks(matched_track_ids)
        return smoothed

    def _match_track(self, result: dict) -> int | None:
        best_track_id = None
        best_iou = 0.0
        for track_id, track in self._tracks.items():
            iou = bbox_iou(result["bbox"], track["bbox"])
            if iou > best_iou:
                best_iou = iou
                best_track_id = track_id
        if best_iou < self.track_iou_threshold:
            return None
        return best_track_id

    def _age_unmatched_tracks(self, matched_track_ids: set[int]) -> None:
        stale = []
        for track_id, track in self._tracks.items():
            if track_id in matched_track_ids:
                continue
            track["missed"] += 1
            if track["missed"] > self.max_missed_frames:
                stale.append(track_id)
        for track_id in stale:
            del self._tracks[track_id]

    def _smooth_track(self, current: dict, history: list[dict]) -> dict:
        if current.get("decision") == "FAKE":
            return self._smooth_fake(current, history)
        known = self._stable_known(history)
        if known is not None:
            known["bbox"] = current["bbox"]
            known["debug_track_id"] = current["debug_track_id"]
            return known
        return current

    def _smooth_fake(self, current: dict, history: list[dict]) -> dict:
        if float(current.get("fake_score", 0.0)) >= self.fake_immediate_threshold:
            current["display_label"] = f"GIẢ MẠO {int(round(float(current.get('fake_score', 0.0)) * 100))}%"
            return current
        recent = history[-self.fake_window:]
        fake_hits = sum(1 for item in recent if item.get("decision") == "FAKE")
        if fake_hits >= self.fake_min_hits:
            return current
        downgraded = deepcopy(current)
        downgraded["decision"] = "AMBIGUOUS"
        downgraded["status"] = "REAL"
        downgraded["name"] = "Unknown"
        downgraded["member_id"] = None
        downgraded["confidence"] = float(current.get("debug_best_score", current.get("confidence", 0.0)) or 0.0)
        downgraded["display_label"] = f"Cần xác minh {int(round(downgraded['confidence'] * 100))}%"
        return downgraded

    def _stable_known(self, history: list[dict]) -> dict | None:
        candidates = [item for item in history if item.get("debug_best_name")]
        if not candidates:
            return None
        names = Counter(item["debug_best_name"] for item in candidates)
        best_name, hits = names.most_common(1)[0]
        if hits < self.known_min_hits:
            return None
        matching = [item for item in candidates if item.get("debug_best_name") == best_name]
        known_hits = sum(1 for item in matching if item.get("decision") == "KNOWN")
        if known_hits < self.known_min_known:
            return None
        avg_confidence = sum(
            float(item.get("debug_best_score", item.get("confidence", 0.0)) or 0.0)
            for item in matching
        ) / len(matching)
        if avg_confidence < self.known_min_confidence:
            return None
        member_ids = [item.get("member_id") for item in matching if item.get("member_id") is not None]
        member_id = member_ids[-1] if member_ids else None
        if member_id is None:
            return None
        result = deepcopy(matching[-1])
        result["decision"] = "KNOWN"
        result["status"] = "REAL"
        result["name"] = best_name
        result["member_id"] = member_id
        result["confidence"] = avg_confidence
        result["display_label"] = f"{best_name} {int(round(avg_confidence * 100))}%"
        return result
