import os
import unittest
from unittest.mock import patch

import numpy as np

from embedding_store import EmbeddingStore
from env import NativeAppConfig


class NativeConfigTests(unittest.TestCase):
    def test_recognizer_and_default_collection_come_from_environment(self):
        with patch.dict(os.environ, {"APP_NATIVE_RECOGNIZER": "ghostface"}, clear=False):
            os.environ.pop("CHROMA_COLLECTION", None)
            cfg = NativeAppConfig()
        self.assertEqual(cfg.recognizer, "ghostface")
        self.assertEqual(cfg.chroma_collection, "face_embeddings_ghostface_cosine")

    def test_recognizer_can_be_switched_to_arcface_from_environment(self):
        with patch.dict(os.environ, {"APP_NATIVE_RECOGNIZER": "arcface"}, clear=False):
            os.environ.pop("CHROMA_COLLECTION", None)
            cfg = NativeAppConfig()
        self.assertEqual(cfg.recognizer, "arcface")
        self.assertEqual(cfg.chroma_collection, "face_embeddings_arcface_cosine")


class ChromaMetricTests(unittest.TestCase):
    def test_cosine_metric_is_accepted(self):
        store = EmbeddingStore.__new__(EmbeddingStore)
        store._verify_cosine_space(
            {"configuration_json": {"hnsw_configuration": {"space": "cosine"}}}
        )

    def test_l2_metric_is_rejected(self):
        store = EmbeddingStore.__new__(EmbeddingStore)
        with self.assertRaisesRegex(RuntimeError, "cosine distance"):
            store._verify_cosine_space(
                {"configuration_json": {"hnsw_configuration": {"space": "l2"}}}
            )

    def test_query_is_filtered_to_the_active_embedding_model(self):
        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"ids": [[]], "distances": [[]], "metadatas": [[]]}

        class Session:
            def __init__(self):
                self.payload = None

            def post(self, _url, **kwargs):
                self.payload = kwargs["json"]
                return Response()

        store = EmbeddingStore.__new__(EmbeddingStore)
        store._base = "http://example.test"
        store._collection_id = "collection-id"
        store._timeout = 1.0
        store._headers = {"Content-Type": "application/json"}
        store._session = Session()

        result = store.find_best_match(np.ones(512), model_name="ghostfacenet")

        self.assertIsNone(result)
        self.assertEqual(store._session.payload["where"], {"model_name": "ghostfacenet"})


if __name__ == "__main__":
    unittest.main()
