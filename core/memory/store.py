"""
core/memory/store.py
--------------------
Three memory types, each with a distinct job:

  VectorMemory   - semantic recall over prior engagement findings, in a
                   pgvector store NAMESPACED PER AGENT. Namespacing is the
                   point: a shared store lets the dependency agent's
                   retrieval pollute the cost agent's context, which
                   measurably flattens accuracy. Each spoke reads only its
                   own namespace.

  ContextStore   - the Redis-backed shared run context. Short-lived, TTL'd,
                   holds the hub's working state between waves.

  EpisodicMemory - completed run summaries in Postgres. This is how the
                   platform gets better across engagements: each finished
                   assessment becomes a retrievable precedent.

Every backend degrades gracefully to an in-process implementation when
Postgres or Redis is unreachable, so the platform still runs on a laptop
with nothing but Python.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.config import settings

logger = logging.getLogger(__name__)


# ── Embeddings ─────────────────────────────────────────────────────────


def hash_embed(text: str, dim: int = None) -> List[float]:
    """
    Deterministic, dependency-free embedding.

    A hashed bag-of-tokens projection. Not competitive with a trained
    encoder, but it is stable, needs no model download, and is good enough
    for the retrieval-precedent use case here. Swap for Bedrock Titan or
    Cohere in production by changing EMBEDDING_BACKEND.
    """
    dim = dim or settings.embedding_dim
    vec = [0.0] * dim
    tokens = [t for t in text.lower().replace("\n", " ").split() if t]
    for tok in tokens:
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        vec[h % dim] += 1.0
        vec[(h >> 8) % dim] += 0.5
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


# ── Vector memory ──────────────────────────────────────────────────────


@dataclass
class MemoryHit:
    id: str
    namespace: str
    text: str
    score: float
    metadata: Dict[str, Any]


class VectorMemory:
    """
    Namespaced semantic store.

    Namespace convention: "{client_id}:{agent_type}". An agent may read its
    own namespace and the shared "{client_id}:corpus" namespace, never
    another agent's.
    """

    # The degraded (no-Postgres) store is CLASS level, not instance level.
    # Every VectorMemory() in the process must see the same data, otherwise
    # the API's memory endpoint reports an empty store while the agents are
    # happily reading and writing their own private copies. Sharing it keeps
    # the degraded path behaviourally identical to the pgvector path.
    _fallback: Dict[str, List[Tuple[str, str, List[float], Dict]]] = {}
    _lock = threading.Lock()

    def __init__(self, dsn: Optional[str] = None) -> None:
        self._dsn = dsn or settings.postgres_dsn
        self._pg = None
        self._connect()

    def _connect(self) -> None:
        try:
            import psycopg
            from pgvector.psycopg import register_vector

            self._pg = psycopg.connect(self._dsn, autocommit=True)
            register_vector(self._pg)
            with self._pg.cursor() as cur:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS agent_memory (
                        id          TEXT PRIMARY KEY,
                        namespace   TEXT NOT NULL,
                        text        TEXT NOT NULL,
                        embedding   vector({settings.embedding_dim}),
                        metadata    JSONB DEFAULT '{{}}'::jsonb,
                        created_at  TIMESTAMPTZ DEFAULT NOW()
                    )
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_agent_memory_ns ON agent_memory(namespace)"
                )
            logger.info("VectorMemory: pgvector backend ready")
        except Exception as exc:
            logger.warning("VectorMemory: pgvector unavailable (%s); using in-process store", exc)
            self._pg = None

    @staticmethod
    def namespace(client_id: str, agent_type: str) -> str:
        return f"{client_id}:{agent_type}"

    def write(
        self, namespace: str, text: str, metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        meta = metadata or {}
        mid = hashlib.sha256(f"{namespace}|{text}".encode()).hexdigest()[:32]
        emb = hash_embed(text)

        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO agent_memory (id, namespace, text, embedding, metadata)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO UPDATE SET metadata = EXCLUDED.metadata
                        """,
                        (mid, namespace, text, emb, json.dumps(meta)),
                    )
                return mid
            except Exception as exc:
                logger.warning("VectorMemory write failed (%s); falling back", exc)

        with self._lock:
            self._fallback.setdefault(namespace, []).append((mid, text, emb, meta))
        return mid

    def search(self, namespace: str, query: str, k: int = 5) -> List[MemoryHit]:
        """Retrieval is namespace-scoped. There is no cross-namespace read."""
        qemb = hash_embed(query)

        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, namespace, text, metadata,
                               1 - (embedding <=> %s::vector) AS score
                        FROM agent_memory
                        WHERE namespace = %s
                        ORDER BY embedding <=> %s::vector
                        LIMIT %s
                        """,
                        (qemb, namespace, qemb, k),
                    )
                    return [
                        MemoryHit(r[0], r[1], r[2], float(r[4]), r[3] or {})
                        for r in cur.fetchall()
                    ]
            except Exception as exc:
                logger.warning("VectorMemory search failed (%s); falling back", exc)

        with self._lock:
            rows = list(self._fallback.get(namespace, []))
        scored = [
            MemoryHit(mid, namespace, text, cosine(qemb, emb), meta)
            for mid, text, emb, meta in rows
        ]
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:k]

    def stats(self) -> Dict[str, int]:
        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute("SELECT namespace, COUNT(*) FROM agent_memory GROUP BY namespace")
                    return {r[0]: r[1] for r in cur.fetchall()}
            except Exception:
                pass
        with self._lock:
            return {ns: len(v) for ns, v in self._fallback.items()}


# ── Context store ──────────────────────────────────────────────────────


class ContextStore:
    """Redis-backed shared run context with in-process fallback."""

    def __init__(self, run_id: str, client_id: str) -> None:
        self.run_id = run_id
        self.client_id = client_id
        self._redis = None
        self._mem: Dict[str, Any] = {}
        try:
            import redis

            self._redis = redis.Redis.from_url(settings.redis_url, decode_responses=True)
            self._redis.ping()
            logger.info("ContextStore: Redis backend ready")
        except Exception as exc:
            logger.warning("ContextStore: Redis unavailable (%s); using in-process store", exc)
            self._redis = None

    def _key(self, k: str) -> str:
        return f"mra:{self.client_id}:{self.run_id}:{k}"

    def set(self, key: str, value: Any) -> None:
        payload = json.dumps(value, default=str)
        if self._redis:
            try:
                self._redis.setex(self._key(key), settings.redis_ttl_seconds, payload)
                return
            except Exception as exc:
                logger.warning("ContextStore set failed (%s)", exc)
        self._mem[key] = payload

    def get(self, key: str, default: Any = None) -> Any:
        raw = None
        if self._redis:
            try:
                raw = self._redis.get(self._key(key))
            except Exception:
                raw = None
        if raw is None:
            raw = self._mem.get(key)
        return json.loads(raw) if raw else default

    def keys(self) -> List[str]:
        if self._redis:
            try:
                prefix = f"mra:{self.client_id}:{self.run_id}:"
                return [k.replace(prefix, "") for k in self._redis.scan_iter(f"{prefix}*")]
            except Exception:
                pass
        return list(self._mem.keys())


# ── Episodic memory ────────────────────────────────────────────────────


class EpisodicMemory:
    """
    Completed-run precedents.

    After a run finishes, its headline findings are written here and also
    indexed into the shared vector corpus. The next engagement's agents can
    then retrieve "how did we classify a similar workload last time", which
    is the mechanism that makes the platform improve with use rather than
    restarting cold on every client.
    """

    # Shared for the same reason as VectorMemory._fallback: the API and the
    # agents must observe one store, not one each.
    _episodes: List[Dict[str, Any]] = []

    def __init__(self, vector: Optional[VectorMemory] = None) -> None:
        self.vector = vector or VectorMemory()
        self._pg = self.vector._pg
        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS episodes (
                            id         TEXT PRIMARY KEY,
                            run_id     TEXT NOT NULL,
                            client_id  TEXT NOT NULL,
                            summary    TEXT NOT NULL,
                            outcome    TEXT,
                            importance REAL DEFAULT 0.5,
                            detail     JSONB DEFAULT '{}'::jsonb,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        )
                        """
                    )
            except Exception as exc:
                logger.warning("EpisodicMemory table init failed (%s)", exc)
                self._pg = None

    def record(
        self,
        run_id: str,
        client_id: str,
        summary: str,
        outcome: str = "",
        importance: float = 0.6,
        detail: Optional[Dict[str, Any]] = None,
    ) -> str:
        eid = hashlib.sha256(f"{run_id}|{summary}".encode()).hexdigest()[:32]
        row = {
            "id": eid,
            "run_id": run_id,
            "client_id": client_id,
            "summary": summary,
            "outcome": outcome,
            "importance": importance,
            "detail": detail or {},
            "created_at": time.time(),
        }
        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO episodes (id, run_id, client_id, summary, outcome, importance, detail)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (eid, run_id, client_id, summary, outcome, importance,
                         json.dumps(detail or {}, default=str)),
                    )
            except Exception as exc:
                logger.warning("EpisodicMemory record failed (%s)", exc)
                self._episodes.append(row)
        else:
            self._episodes.append(row)

        # Index into the shared corpus so future runs can retrieve it.
        self.vector.write(
            namespace=f"{client_id}:corpus",
            text=f"{summary} | outcome: {outcome}",
            metadata={"run_id": run_id, "importance": importance, "kind": "episode"},
        )
        return eid

    def recall(self, client_id: str, query: str, k: int = 5) -> List[MemoryHit]:
        return self.vector.search(f"{client_id}:corpus", query, k=k)

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        if self._pg:
            try:
                with self._pg.cursor() as cur:
                    cur.execute(
                        """
                        SELECT run_id, client_id, summary, outcome, importance, created_at
                        FROM episodes ORDER BY created_at DESC LIMIT %s
                        """,
                        (limit,),
                    )
                    return [
                        {
                            "run_id": r[0], "client_id": r[1], "summary": r[2],
                            "outcome": r[3], "importance": r[4],
                            "created_at": str(r[5]),
                        }
                        for r in cur.fetchall()
                    ]
            except Exception:
                pass
        return sorted(self._episodes, key=lambda e: e["created_at"], reverse=True)[:limit]
