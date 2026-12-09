-- Apply against VECTOR_DATABASE_URL (/text_vectors) after migration 001.
-- NULL represents a pre-migration single-vector embedding.
ALTER TABLE bookmark_summary_vectors
    ADD COLUMN IF NOT EXISTS embedding_policy text;
