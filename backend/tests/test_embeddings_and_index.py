import sys
import types

import numpy as np
import pytest

from app.core.exceptions import AppError
from app.tools.embeddings import (
    LexicalEmbedder, SentenceTransformerEmbedder, bytes_to_vector, split_chunks, vector_to_bytes,
)
from app.tools.vector_index import FaissIndex, NumpyIndex


def test_lexical_embedder_ranks_overlapping_text_higher():
    e = LexicalEmbedder()
    a, b, c = e.embed_documents([
        "python fastapi machine learning engineer",
        "we need a python engineer with fastapi and machine learning",
        "head chef for a busy restaurant kitchen",
    ])
    assert float(a @ b) > float(a @ c)
    assert abs(float(np.linalg.norm(a)) - 1.0) < 1e-5


def test_long_documents_are_chunked_and_pooled():
    long_text = "python " * 1000
    assert 1 < len(split_chunks(long_text)) <= 8
    vector = LexicalEmbedder().embed_document(long_text)
    assert abs(float(np.linalg.norm(vector)) - 1.0) < 1e-5


def test_vector_bytes_round_trip():
    v = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    assert np.allclose(bytes_to_vector(vector_to_bytes(v)), v)


def test_numpy_index_returns_best_first():
    matrix = np.eye(3, dtype=np.float32)
    top = NumpyIndex([10, 20, 30], matrix).search(np.array([0, 1, 0], dtype=np.float32), 2)
    assert top[0] == (20, 1.0) and len(top) == 2


def test_faiss_matches_numpy():
    pytest.importorskip("faiss")
    rng = np.random.default_rng(0)
    matrix = rng.normal(size=(50, 16)).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    ids, query = list(range(100, 150)), matrix[7]
    expected = [i for i, _ in NumpyIndex(ids, matrix).search(query, 5)]
    assert [i for i, _ in FaissIndex(ids, matrix).search(query, 5)] == expected


def test_sentence_transformer_adapter_with_fake_library(monkeypatch):
    class FakeModel:
        def __init__(self, name, device=None):
            self.max_seq_length = 0

        def encode(self, texts, **kwargs):
            return np.array([[3.0, 4.0] for _ in texts])

    fake = types.ModuleType("sentence_transformers")
    fake.SentenceTransformer = FakeModel
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake)
    monkeypatch.setenv("HF_HOME", "unused")
    vectors = SentenceTransformerEmbedder("fake-model").encode(["a", "b"])
    assert vectors.shape == (2, 2) and np.allclose(vectors[0], [0.6, 0.8])


def test_missing_model_gives_a_clean_error(monkeypatch):
    broken = types.ModuleType("sentence_transformers")

    def boom(*args, **kwargs):
        raise OSError("no internet")

    broken.SentenceTransformer = boom
    monkeypatch.setitem(sys.modules, "sentence_transformers", broken)
    monkeypatch.setenv("HF_HOME", "unused")
    with pytest.raises(AppError) as error:
        SentenceTransformerEmbedder("x").encode(["a"])
    assert error.value.status_code == 503 and error.value.code == "embedding_unavailable"