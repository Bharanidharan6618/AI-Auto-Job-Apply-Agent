"""Finds the stored vectors closest to a query vector (nearest-neighbour search)."""
from abc import ABC, abstractmethod

import numpy as np

from app.core.config import settings


class VectorIndex(ABC):
    @abstractmethod
    def search(self, query: np.ndarray, k: int) -> list[tuple[int, float]]:
        """Return up to k (id, cosine similarity) pairs, best first."""


class NumpyIndex(VectorIndex):
    """Exact search with plain numpy. Plenty fast for thousands of jobs."""

    def __init__(self, ids: list[int], matrix: np.ndarray):
        self.ids, self.matrix = ids, matrix

    def search(self, query, k):
        if not self.ids:
            return []
        scores = self.matrix @ query  # normalised vectors: dot product = cosine
        top = np.argsort(-scores)[:k]
        return [(self.ids[i], float(scores[i])) for i in top]


class FaissIndex(VectorIndex):
    """Same search using FAISS. Only worthwhile for very large collections."""

    def __init__(self, ids: list[int], matrix: np.ndarray):
        import faiss

        self.ids = ids
        self.index = faiss.IndexFlatIP(matrix.shape[1])
        self.index.add(np.ascontiguousarray(matrix, dtype=np.float32))

    def search(self, query, k):
        if not self.ids:
            return []
        scores, positions = self.index.search(
            np.ascontiguousarray(query, dtype=np.float32).reshape(1, -1), min(k, len(self.ids))
        )
        return [(self.ids[p], float(s)) for p, s in zip(positions[0], scores[0]) if p >= 0]


def build_index(ids: list[int], matrix: np.ndarray) -> VectorIndex:
    if settings.use_faiss and ids:
        try:
            return FaissIndex(ids, matrix)
        except ImportError:
            pass  # FAISS not installed: use numpy
    return NumpyIndex(ids, matrix)