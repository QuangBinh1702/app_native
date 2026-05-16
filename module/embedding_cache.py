"""
Embedding Cache - In-memory NumPy matrix for fast face matching.
Loads all embeddings from SQLite → NumPy matrix, matches via dot product.
"""

import numpy as np
from typing import Optional

from config.settings import EMBEDDING_SIZE
from module.database.models import session_scope
from module.database.repository import FaceRepository, normalize_embedding


class EmbeddingCache:
    """
    In-memory cache of all face embeddings for fast matching.
    Source of truth is SQLite — this is a read-only cache that rebuilds on demand.
    """

    def __init__(self, repository: FaceRepository, model_name: Optional[str] = None):
        self.repository = repository
        self.model_name = model_name
        self._clear()

    def _clear(self):
        """Reset cache to empty state."""
        self.matrix = np.empty((0, EMBEDDING_SIZE), dtype=np.float32)
        self.member_ids = np.empty((0,), dtype=np.int32)
        self.member_names: list[str] = []
        self.embedding_ids = np.empty((0,), dtype=np.int32)

    def rebuild(self) -> int:
        """
        Reload all embeddings from DB into memory.
        Returns number of embeddings loaded.
        """
        with session_scope() as session:
            rows = self.repository.fetch_all_embeddings(
                session, model_name=self.model_name, active_only=True,
            )

        if not rows:
            self._clear()
            return 0

        valid_rows = []
        for row in rows:
            try:
                embedding = normalize_embedding(row["embedding"])
            except ValueError as exc:
                print(
                    f"[EmbeddingCache] Skipping invalid embedding "
                    f"id={row['embedding_id']} member_id={row['member_id']}: {exc}"
                )
                continue
            valid_rows.append({**row, "embedding": embedding})

        if not valid_rows:
            self._clear()
            return 0

        self.matrix = np.vstack([r["embedding"] for r in valid_rows]).astype(np.float32)
        self.member_ids = np.array([r["member_id"] for r in valid_rows], dtype=np.int32)
        self.member_names = [r["full_name"] for r in valid_rows]
        self.embedding_ids = np.array([r["embedding_id"] for r in valid_rows], dtype=np.int32)

        return len(valid_rows)

    @property
    def is_empty(self) -> bool:
        return self.matrix.shape[0] == 0

    @property
    def size(self) -> int:
        return self.matrix.shape[0]

    def _empty_match_details(self) -> dict:
        return {
            "name": "Người lạ",
            "confidence": 0.0,
            "member_id": None,
            "ambiguous": False,
            "debug_best_name": None,
            "debug_best_score": 0.0,
            "debug_second_name": None,
            "debug_second_score": 0.0,
            "debug_margin": 0.0,
        }

    def match_with_details(
        self,
        query_embedding: np.ndarray,
        threshold: float,
        margin: float = 0.0,
    ) -> dict:
        """
        Match query embedding and include best/second-best diagnostics.
        """
        if self.is_empty:
            return self._empty_match_details()

        try:
            query = normalize_embedding(query_embedding)
        except ValueError:
            return self._empty_match_details()

        scores = self.matrix @ query
        if not np.all(np.isfinite(scores)):
            return self._empty_match_details()

        best_idx = int(np.argmax(scores))
        best_score = float(scores[best_idx])
        best_member_id = int(self.member_ids[best_idx])
        best_name = self.member_names[best_idx]

        second_score = 0.0
        second_name = None
        other_member_mask = self.member_ids != best_member_id
        if np.any(other_member_mask):
            other_indices = np.flatnonzero(other_member_mask)
            second_relative_idx = int(np.argmax(scores[other_member_mask]))
            second_idx = int(other_indices[second_relative_idx])
            second_score = float(scores[second_idx])
            second_name = self.member_names[second_idx]

        score_margin = best_score - second_score
        if best_score >= threshold and margin > 0.0 and second_score > 0.0 and score_margin < margin:
            return {
                "name": "Người lạ",
                "confidence": best_score,
                "member_id": None,
                "ambiguous": True,
                "debug_best_name": best_name,
                "debug_best_score": best_score,
                "debug_second_name": second_name,
                "debug_second_score": second_score,
                "debug_margin": score_margin,
            }

        if best_score < threshold:
            return {
                "name": "Người lạ",
                "confidence": best_score,
                "member_id": None,
                "ambiguous": False,
                "debug_best_name": best_name,
                "debug_best_score": best_score,
                "debug_second_name": second_name,
                "debug_second_score": second_score,
                "debug_margin": score_margin,
            }

        return {
            "name": best_name,
            "confidence": best_score,
            "member_id": best_member_id,
            "ambiguous": False,
            "debug_best_name": best_name,
            "debug_best_score": best_score,
            "debug_second_score": second_score,
            "debug_margin": score_margin,
        }

    def match(
        self,
        query_embedding: np.ndarray,
        threshold: float,
        margin: float = 0.0,
    ) -> tuple[str, float, Optional[int]]:
        """
        Match query embedding against cache using dot product.
        (Embeddings are L2-normalized, so dot product == cosine similarity.)

        Returns:
            (name, score, member_id) or ("Người lạ", best_score, None)
        """
        details = self.match_with_details(query_embedding, threshold, margin=margin)
        return (details["name"], details["confidence"], details["member_id"])
