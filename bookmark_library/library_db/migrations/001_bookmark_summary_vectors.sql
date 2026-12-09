-- Apply against VECTOR_DATABASE_URL (/text_vectors)
CREATE TABLE IF NOT EXISTS bookmark_summary_vectors (
    url_id integer PRIMARY KEY,
    summary_hash text,
    model text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    embedding vector,
    last_error text,
    requested_at timestamptz,
    embedded_at timestamptz
);

CREATE INDEX IF NOT EXISTS bookmark_summary_vectors_status_model_idx
    ON bookmark_summary_vectors (status, model);
