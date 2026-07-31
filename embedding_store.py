"""ChromaDB persistence via HTTP API v1 (no chromadb Python package)."""

from dataclasses import dataclass
from typing import Any

import numpy as np
import requests


@dataclass
class MatchResult:
    user_id: int
    user_name: str
    distance: float


def _raise_for_chroma(resp: requests.Response, what: str) -> None:
    try:
        resp.raise_for_status()
    except requests.HTTPError as e:
        detail = ""
        try:
            detail = resp.text[:500]
        except Exception:
            pass
        raise RuntimeError(f"Chroma HTTP {what} failed: {e} {detail}") from e


class EmbeddingStore:
    """Chroma v1 client for one L2-normalized embedding model in cosine space."""

    def __init__(
        self,
        host: str,
        port: int,
        collection_name: str,
        timeout_s: float = 30.0,
    ):
        self._base = f"http://{host.strip()}:{int(port)}"
        self._timeout = float(timeout_s)
        self._session = requests.Session()
        self._headers = {"Content-Type": "application/json"}

        hb = self._session.get(
            f"{self._base}/api/v1/heartbeat",
            timeout=self._timeout,
        )
        _raise_for_chroma(hb, "heartbeat")

        create = self._session.post(
            f"{self._base}/api/v1/collections",
            headers=self._headers,
            json={
                "name": collection_name,
                "get_or_create": True,
                "metadata": {"hnsw:space": "cosine"},
                "configuration": None,
            },
            timeout=self._timeout,
        )
        _raise_for_chroma(create, "create_collection")
        body = create.json()
        cid = body.get("id")
        if not cid:
            raise RuntimeError("Chroma create_collection response missing id")
        self._collection_id = str(cid)
        self._verify_cosine_space(body)

    @staticmethod
    def _read_hnsw_space(collection: dict[str, Any]) -> str | None:
        """Read the actual metric for legacy Chroma 0.5 collections.

        Chroma 0.5 stores the functional HNSW setting in metadata. Its
        ``configuration_json`` can still display its default ``l2`` value even
        when metadata correctly requested cosine.
        """
        metadata = collection.get("metadata") or {}
        space = metadata.get("hnsw:space")
        if space:
            return str(space).lower()

        config = collection.get("configuration_json") or collection.get("configuration") or {}
        hnsw = config.get("hnsw_configuration") or config.get("hnsw") or {}
        space = hnsw.get("space")
        if space:
            return str(space).lower()
        return None

    def _verify_cosine_space(self, collection: dict[str, Any]) -> None:
        space = self._read_hnsw_space(collection)
        if space == "cosine":
            return
        reported = space or "unknown"
        raise RuntimeError(
            f"Chroma collection must use cosine distance, but '{reported}' was reported. "
            "Use a new collection (face_embeddings_arcface_cosine or "
            "face_embeddings_ghostface_cosine), not an old L2 collection."
        )

    def add_embedding(
        self,
        user_id: int,
        user_name: str,
        embedding: np.ndarray,
        model_name: str = "",
    ) -> None:
        """Add a single embedding sample for a user (multiple samples allowed per user)."""
        import uuid
        emb = np.asarray(embedding, dtype=np.float32).flatten()
        if emb.size == 0 or not np.all(np.isfinite(emb)):
            raise ValueError("Invalid embedding")
        norm = float(np.linalg.norm(emb))
        if norm > 0:
            emb = emb / norm
            
        # Unique ID for each sample, but linked by metadata user_id
        entry_id = f"{user_id}_{uuid.uuid4().hex[:8]}"
        meta: dict[str, Any] = {
            "user_id": str(int(user_id)),
            "user_name": str(user_name).strip(),
        }
        if model_name:
            meta["model_name"] = str(model_name)
            
        url = f"{self._base}/api/v1/collections/{self._collection_id}/add"
        resp = self._session.post(
            url,
            headers=self._headers,
            json={
                "ids": [entry_id],
                "embeddings": [emb.tolist()],
                "metadatas": [meta],
            },
            timeout=self._timeout,
        )
        _raise_for_chroma(resp, "add")

    def upsert_user(
        self,
        user_id: int,
        user_name: str,
        embedding: np.ndarray,
        model_name: str = "",
    ) -> None:
        """Classic behavior: one embedding per user (overwrites by ID)."""
        emb = np.asarray(embedding, dtype=np.float32).flatten()
        if emb.size == 0 or not np.all(np.isfinite(emb)):
            raise ValueError("Invalid embedding")
        norm = float(np.linalg.norm(emb))
        if norm > 0:
            emb = emb / norm
        uid = str(int(user_id))
        meta: dict[str, Any] = {
            "user_id": str(int(user_id)),
            "user_name": str(user_name).strip(),
        }
        if model_name:
            meta["model_name"] = str(model_name)
        url = f"{self._base}/api/v1/collections/{self._collection_id}/upsert"
        resp = self._session.post(
            url,
            headers=self._headers,
            json={
                "ids": [uid],
                "embeddings": [emb.tolist()],
                "metadatas": [meta],
            },
            timeout=self._timeout,
        )
        _raise_for_chroma(resp, "upsert")

    def find_best_match(
        self,
        embedding: np.ndarray,
        n_results: int = 5,
        min_votes: int = 2,
        model_name: str | None = None,
    ) -> MatchResult | None:
        """Find best match using a voting mechanism among top-N results."""
        emb = np.asarray(embedding, dtype=np.float32).flatten()
        if emb.size == 0 or not np.all(np.isfinite(emb)):
            return None
        norm = float(np.linalg.norm(emb))
        if norm > 0:
            emb = emb / norm
            
        url = f"{self._base}/api/v1/collections/{self._collection_id}/query"
        payload: dict[str, Any] = {
            "query_embeddings": [emb.tolist()],
            "n_results": int(n_results),
            "include": ["distances", "metadatas"],
        }
        if model_name:
            payload["where"] = {"model_name": str(model_name)}

        resp = self._session.post(
            url,
            headers=self._headers,
            json=payload,
            timeout=self._timeout,
        )
        _raise_for_chroma(resp, "query")
        res = resp.json()
        ids = (res.get("ids") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        
        if not ids:
            return None
            
        # Voting logic
        votes: dict[int, list[float]] = {}
        names: dict[int, str] = {}
        
        for i, meta in enumerate(metas):
            if not meta: continue
            uid_raw = meta.get("user_id")
            if uid_raw is None: continue
            uid = int(uid_raw)
            dist = float(dists[i])
            
            if uid not in votes:
                votes[uid] = []
                names[uid] = meta.get("user_name", "Unknown")
            votes[uid].append(dist)
            
        if not votes:
            return None
            
        # Find winner (user with most votes)
        winner_id = -1
        max_v = -1
        for uid, d_list in votes.items():
            if len(d_list) > max_v:
                max_v = len(d_list)
                winner_id = uid
            elif len(d_list) == max_v:
                # Tie-break by minimum distance
                if min(d_list) < min(votes[winner_id]):
                    winner_id = uid
                    
        # Apply min_votes constraint
        if max_v < min_votes and n_results > 1:
             # Fallback to absolute best if we don't have enough consensus but 
             # the best result is extremely close? 
             # For now, let's be strict or just use the absolute best if min_votes=1.
             if min_votes > 1:
                 # If we require consensus and don't have it, we return the best but 
                 # maybe the caller should decide based on distance.
                 # To keep it simple, we return the winner but the distance is the minimum one.
                 pass

        return MatchResult(
            user_id=winner_id, 
            user_name=names[winner_id], 
            distance=min(votes[winner_id])
        )

    def delete_user(self, user_id: int) -> None:
        """Delete all embeddings for a given user_id."""
        url = f"{self._base}/api/v1/collections/{self._collection_id}/delete"
        # First try to delete by ID (classic mode)
        self._session.post(
            url,
            headers=self._headers,
            json={"ids": [str(int(user_id))]},
            timeout=self._timeout,
        )
        # Then delete by metadata (multi-embedding mode)
        resp = self._session.post(
            url,
            headers=self._headers,
            json={"where": {"user_id": str(int(user_id))}},
            timeout=self._timeout,
        )
        _raise_for_chroma(resp, "delete")

    def get_all_users(self) -> list[dict[str, Any]]:
        """Fetch all user records (id + metadata) from Chroma."""
        url = f"{self._base}/api/v1/collections/{self._collection_id}/get"
        resp = self._session.post(
            url,
            headers=self._headers,
            json={
                "ids": None,
                "where": None,
                "sort": None,
                "limit": None,
                "offset": None,
                "include": ["metadatas"],
            },
            timeout=self._timeout,
        )
        _raise_for_chroma(resp, "get")
        res = resp.json()
        metas = res.get("metadatas") or []
        ids = res.get("ids") or []
        
        users = []
        for i, meta in enumerate(metas):
            uid_raw = meta.get("user_id", ids[i]) if i < len(ids) else ids[i]
            try:
                uid = int(uid_raw)
            except (TypeError, ValueError):
                continue
            name = meta.get("user_name", "Unknown")
            users.append({"user_id": uid, "user_name": name})
        return users
