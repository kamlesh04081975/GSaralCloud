-- Bootstrap for the local Postgres container.
--
-- The application creates its own tables on first connect (see
-- core/memory/store.py), so this file only has to guarantee the pgvector
-- extension exists before the app starts.

CREATE EXTENSION IF NOT EXISTS vector;

-- Namespaced agent memory. Recreated idempotently by the app; declared
-- here so a fresh volume is queryable before the first run.
CREATE TABLE IF NOT EXISTS agent_memory (
    id          TEXT PRIMARY KEY,
    namespace   TEXT NOT NULL,
    text        TEXT NOT NULL,
    embedding   vector(384),
    metadata    JSONB DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_agent_memory_ns ON agent_memory(namespace);

-- Completed-run precedents.
CREATE TABLE IF NOT EXISTS episodes (
    id         TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL,
    client_id  TEXT NOT NULL,
    summary    TEXT NOT NULL,
    outcome    TEXT,
    importance REAL DEFAULT 0.5,
    detail     JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_episodes_client ON episodes(client_id, created_at DESC);
