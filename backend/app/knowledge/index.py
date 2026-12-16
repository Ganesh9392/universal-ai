"""Chunking, tokenization, embeddings and vector stores.

Embeddings: ``HashingEmbedder`` is a deterministic feature-hashing embedder. It is *lexical*, not semantic, and
is labelled as such everywhere it is reported. A semantic embedding model can be plugged in through the
``Embedder`` protocol without touching retrieval code.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol

STOPWORDS = set("""a an and are as at be been but by can could did do does for from had has have how i in into is it
its me my of on or our please show tell than that the their them then there these they this to was we were what when
where which who whom why will with would you your about all any also give find get list provide summarise summarize
summary documents document records record use uses used using""".split())

_WORD = re.compile(r"[a-z0-9][a-z0-9\-/.]*[a-z0-9]|[a-z0-9]")


def tokenize(text: str) -> list[str]:
    return [t for t in _WORD.findall(text.lower()) if t not in STOPWORDS]


# ------------------------------------------------------------------ chunking
_HEADING = re.compile(r"^(#{1,4})\s+(.+)$|^([A-Z][A-Z0-9 ,&/()\-]{3,60}):?$|^(Section\s+\d+[.:]?.*)$")


@dataclass
class Chunk:
    ordinal: int
    section: str | None
    page: int | None
    text: str


def chunk_text(text: str, max_chars: int = 700, pages: list[dict] | None = None) -> list[Chunk]:
    """Structure-aware chunking: split on headings, then pack paragraphs up to ``max_chars``."""
    sections: list[tuple[str | None, list[tuple[str, int]]]] = [(None, [])]
    pos = 0
    para: list[str] = []
    para_start = 0

    def flush_para():
        nonlocal para
        if para:
            sections[-1][1].append((" ".join(para).strip(), para_start))
            para = []

    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        m = _HEADING.match(stripped)
        if m and len(stripped) < 80:
            flush_para()
            title = (m.group(2) or m.group(3) or m.group(4) or stripped).strip(" :#")
            sections.append((title, []))
        elif not stripped:
            flush_para()
        else:
            if not para:
                para_start = pos
            para.append(stripped)
        pos += len(line)
    flush_para()

    def page_of(offset: int) -> int | None:
        for p in pages or []:
            if p["start"] <= offset <= p["end"] + 2:
                return p["page"]
        return None

    chunks: list[Chunk] = []
    for title, paras in sections:
        buf, buf_start = "", None
        for ptxt, pstart in paras:
            if buf and len(buf) + len(ptxt) + 1 > max_chars:
                chunks.append(Chunk(len(chunks), title, page_of(buf_start or 0), buf))
                buf, buf_start = "", None
            if buf_start is None:
                buf_start = pstart
            buf = f"{buf}\n{ptxt}".strip()
        if buf:
            chunks.append(Chunk(len(chunks), title, page_of(buf_start or 0), buf))
    return chunks


# ------------------------------------------------------------------ embeddings
class Embedder(Protocol):
    name: str
    semantic: bool

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    name = "hashing-256 (deterministic, lexical; development embedder)"
    semantic = False

    def __init__(self, dim: int = 256):
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            vec = [0.0] * self.dim
            toks = tokenize(t)
            feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
            for f in feats:
                h = int(hashlib.md5(f.encode()).hexdigest(), 16)
                vec[h % self.dim] += -1.0 if (h >> 64) & 1 else 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([round(v / norm, 6) for v in vec])
        return out


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


_embedder: Embedder = HashingEmbedder()


def get_embedder() -> Embedder:
    return _embedder


# ------------------------------------------------------------------ BM25
def bm25_scores(query_tokens: list[str], docs: list[list[str]], k1: float = 1.4, b: float = 0.75) -> list[float]:
    n = len(docs)
    if n == 0:
        return []
    avgdl = sum(len(d) for d in docs) / n or 1.0
    df: dict[str, int] = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    scores = []
    for d in docs:
        tf: dict[str, int] = {}
        for t in d:
            tf[t] = tf.get(t, 0) + 1
        s = 0.0
        for q in set(query_tokens):
            if q not in tf:
                continue
            idf = math.log(1 + (n - df[q] + 0.5) / (df[q] + 0.5))
            s += idf * tf[q] * (k1 + 1) / (tf[q] + k1 * (1 - b + b * len(d) / avgdl))
        scores.append(s)
    return scores


# ------------------------------------------------------------------ vector stores
class VectorStore(Protocol):
    name: str

    def upsert(self, items: list[dict]) -> None: ...  # {chunk_id, vector, payload}
    def search(self, vector: list[float], allowed_chunk_ids: list[str], k: int) -> list[tuple[str, float]]: ...
    def health(self) -> dict: ...


class SqlVectorStore:
    """Vectors live in the knowledge_chunks table; search scans only the already-authorized candidate set."""

    name = "sql"

    def __init__(self, loader):  # loader(chunk_ids) -> {chunk_id: vector}
        self._loader = loader

    def upsert(self, items: list[dict]) -> None:  # vectors are persisted with the chunk rows
        return None

    def search(self, vector: list[float], allowed_chunk_ids: list[str], k: int) -> list[tuple[str, float]]:
        vecs = self._loader(allowed_chunk_ids)
        scored = sorted(((cid, cosine(vector, v)) for cid, v in vecs.items()), key=lambda x: -x[1])
        return scored[:k]

    def health(self) -> dict:
        return {"backend": "sql", "ok": True}


class QdrantVectorStore:
    """Qdrant adapter. Authorization is enforced by restricting the search to the authorized chunk ids."""

    name = "qdrant"
    collection = "meridian_chunks"

    def __init__(self, url: str, dim: int = 256):
        from qdrant_client import QdrantClient
        from qdrant_client.models import Distance, VectorParams

        self.client = QdrantClient(url=url, timeout=10)
        names = {c.name for c in self.client.get_collections().collections}
        if self.collection not in names:
            self.client.create_collection(self.collection, vectors_config=VectorParams(size=dim, distance=Distance.COSINE))

    @staticmethod
    def _pid(chunk_id: str) -> str:
        import uuid
        return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))

    def upsert(self, items: list[dict]) -> None:
        from qdrant_client.models import PointStruct

        if items:
            self.client.upsert(self.collection, points=[
                PointStruct(id=self._pid(i["chunk_id"]), vector=i["vector"],
                            payload={**i["payload"], "chunk_id": i["chunk_id"]}) for i in items])

    def search(self, vector: list[float], allowed_chunk_ids: list[str], k: int) -> list[tuple[str, float]]:
        from qdrant_client.models import FieldCondition, Filter, MatchAny

        if not allowed_chunk_ids:
            return []
        res = self.client.query_points(self.collection, query=vector, limit=k, query_filter=Filter(
            must=[FieldCondition(key="chunk_id", match=MatchAny(any=allowed_chunk_ids))]))
        return [(p.payload["chunk_id"], float(p.score)) for p in res.points]

    def health(self) -> dict:
        self.client.get_collections()
        return {"backend": "qdrant", "ok": True}
