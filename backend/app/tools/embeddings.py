"""Turns text into vectors ("embeddings") so texts can be compared by meaning."""
import logging
import math
import os
import re
import threading
import zlib
from abc import ABC, abstractmethod
from functools import lru_cache

import numpy as np

from app.core.config import settings
from app.core.exceptions import AppError

logger = logging.getLogger(__name__)

WORDS_PER_CHUNK = 150  # the model reads about 200 words at a time
MAX_CHUNKS = 8


def split_chunks(text: str) -> list[str]:
    words = text.split()
    chunks = [
        " ".join(words[i:i + WORDS_PER_CHUNK]) for i in range(0, len(words), WORDS_PER_CHUNK)
    ]
    return chunks[:MAX_CHUNKS] or [""]


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return (matrix / np.where(norms == 0, 1, norms)).astype(np.float32)


def vector_to_bytes(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def bytes_to_vector(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float32)


class Embedder(ABC):
    name: str
    backend: str
    # Cosine values are mapped from this range onto 0..1 (a heuristic, see docs)
    score_range: tuple[float, float]

    @abstractmethod
    def encode(self, texts: list[str]) -> np.ndarray:
        """Return one L2-normalised vector per text."""

    def embed_documents(self, documents: list[str]) -> np.ndarray:
        """Long texts are cut into chunks; the chunk vectors are averaged."""
        chunks, owners = [], []
        for index, document in enumerate(documents):
            for chunk in split_chunks(document):
                chunks.append(chunk)
                owners.append(index)
        vectors = self.encode(chunks)
        owners = np.array(owners)
        pooled = np.vstack([vectors[owners == i].mean(axis=0) for i in range(len(documents))])
        return _normalize(pooled)

    def embed_document(self, document: str) -> np.ndarray:
        return self.embed_documents([document])[0]


class SentenceTransformerEmbedder(Embedder):
    backend = "sentence-transformers"
    score_range = (0.15, 0.65)

    def __init__(self, model_name: str):
        self.name = model_name
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                os.environ.setdefault("HF_HOME", str(settings.model_cache_dir))
                try:
                    from sentence_transformers import SentenceTransformer

                    model = SentenceTransformer(self.name, device="cpu")
                    model.max_seq_length = 256
                    self._model = model
                except Exception as exc:  # missing package, DLL problem, no internet...
                    logger.error("Embedding model unavailable (%s)", type(exc).__name__)
                    raise AppError(
                        503, "embedding_unavailable",
                        "The embedding model could not be loaded. Check the installation "
                        "and internet access, or set EMBEDDING_BACKEND=lexical.",
                    )
        return self._model

    def encode(self, texts: list[str]) -> np.ndarray:
        model = self._load()
        with self._lock:
            vectors = model.encode(
                texts, batch_size=16, normalize_embeddings=True,
                convert_to_numpy=True, show_progress_bar=False,
            )
        return _normalize(np.asarray(vectors, dtype=np.float32))


_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "with", "on", "at", "by",
    "is", "are", "be", "as", "we", "you", "our", "your", "will", "this", "that", "it",
}


class LexicalEmbedder(Embedder):
    """Keyword-overlap fallback (hashed word counts). NOT semantic: it only sees
    shared words. Used for tests and when the neural model cannot be installed."""

    backend = "lexical"
    name = "lexical-hash-1024"
    score_range = (0.02, 0.35)
    DIM = 1024

    def encode(self, texts: list[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.DIM), dtype=np.float32)
        for row, text in enumerate(texts):
            words = [w for w in re.findall(r"[a-z0-9+#]+", text.lower()) if w not in _STOPWORDS]
            features = words + [f"{a} {b}" for a, b in zip(words, words[1:])]
            counts: dict[int, int] = {}
            for feature in features:
                slot = zlib.crc32(feature.encode()) % self.DIM
                counts[slot] = counts.get(slot, 0) + 1
            for slot, count in counts.items():
                matrix[row, slot] = 1 + math.log(count)
        return _normalize(matrix)


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    if settings.embedding_backend == "lexical":
        return LexicalEmbedder()
    return SentenceTransformerEmbedder(settings.embedding_model)