-- Apply to VECTOR_DATABASE_URL after migrations 001 and 002.
-- Distinguish confirmed bulk jobs from legacy/single-request pending rows.
ALTER TABLE bookmark_summary_vectors
    ADD COLUMN IF NOT EXISTS bulk_job_enqueued boolean NOT NULL DEFAULT FALSE;
