# Bookmark Manager agent context

## Services and important paths

- Backend/queue worker: `/home/cameron/Git/Personal/bookmark-manager`.
- Frontend: `/home/cameron/Git/Personal/bookmark-manager-frontend`.
- Worker API: `/home/cameron/Git/Personal/worker-api`.
- The vector database is **not** the bookmark database. Apply migrations only after confirming `VECTOR_DATABASE_URL`; do not apply migrations or change production queues without explicit approval.
- The standard deployment script is `deploy.sh`. It transfers code and the systemd unit, reloads systemd, and restarts the service.
- Tests: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -q` from this repository. Preserve unrelated user changes and do not blindly reset or delete files.

## Recent implemented changes

### Long summaries

- `bookmark_library/page_parser/get_summary.py` uses bounded map/reduce chunks with call, round, and overall time limits. Short summaries retain the one-call path. Defaults include a conservative 7,168-byte formatted-prompt limit, not a claimed token count.
- `ollama_apis/run_prompt.py` requests GPT-OSS low reasoning, a 16,384-token context, and a 2,048-token generation budget. It retries one capped response at 4,096 tokens, discarding the incomplete first result. A second capped response still fails.
- `bookmark_library/page_parser/get_text_from_html.py` prefers semantic article/main content while retaining safe fallbacks.
- Fetching/summarizing runs off the RabbitMQ event loop; failed forced regeneration preserves the old saved summary.
- Live synthetic tests: a 234,829-byte article was summarized across 35 chunks, retaining beginning/middle/end facts. Output-limit retry and smaller multi-chunk cases were also tested live. This is not proof of quality on every real article.

### Embeddings

- `bookmark_library/embeddings/sync.py` preserves the existing one-vector path when it fits. A confirmed HTTP 400 context-length response triggers recursive paragraph/word-boundary splitting. Every chunk is embedded with `truncate: false`, validated, character-weighted, averaged, and L2-normalized into one vector per bookmark.
- The full original summary SHA-256 remains the source hash. Single and chunked policies are versioned independently; existing valid single-vector rows remain fresh. `002_bookmark_embedding_policy.sql` adds `embedding_policy` to the **vector database**.
- Chunked aggregation is a heuristic that may change similarity ranking. Test retrieval quality on a small real sample before a broad backfill.
- Live tests successfully converted a previously oversized input into a normalized 768-dimensional vector without database writes.

### Bulk embedding queue replay

- Original flood cause: the bulk `sync` callback published thousands of jobs synchronously on the RabbitMQ event loop and acknowledged only afterward. Heartbeats failed, the connection dropped, and RabbitMQ redelivered the unacknowledged sync. The log showed two complete 5,214-job passes in about five minutes each, matching ~17 publishes/second. One click was sufficient.
- `bookmark_library/queue/embedding_bulk.py` now uses a separate Pika connection, publisher confirms, persistent messages, and batches of 25.
- `claim_bulk_embedding_jobs` commits confirmed batches. Pending confirmed jobs are skipped on redelivery. The worker API and frontend remain unchanged for this fix.
- `003_bookmark_bulk_jobs.sql` adds `bulk_job_enqueued` to the **vector database**. It tracks queue claims, not computation completion. `ready` and `error` clear it.
- Migration order for this deployment: `001`, then `002`, then `003`. User already purged the embedding queue and truncated the vector table during recovery.
- Outstanding reliability caveat: confirmation followed by an ambiguous connection/DB failure can still duplicate a few jobs within the current batch. A real broker/database integration test remains valuable.

### Known issue immediately before compaction

- Bulk publishing can fill the embedding queue without any jobs being consumed until publishing finishes. `setup_rabbitmq` uses per-consumer `prefetch_count=1`; the sync callback waits for the entire publisher and does not ACK until completion, so RabbitMQ withholds further deliveries from that consumer.
- This is consumer head-of-line blocking. Individual embedding jobs can process when the consumer is not held by a bulk sync.
- Proposed robust fix: move `action=sync` to a separate queue (requires coordinated worker-api publisher change) or otherwise decouple scheduling from the embed consumer. Merely increasing prefetch permits some concurrency but does not remove the structural problem.
- No fix for this last issue has been implemented yet.

### Shutdown

- `main.py` now lets SIGTERM/SIGINT set the same stop event used by the service. The old code stopped only background work and then waited forever, causing systemd's 90-second kill timeout.
- `bookmark_library/queue/background_job.py` stops new work, gives active jobs 10 seconds, closes RabbitMQ, and cancels overdue callbacks. Python cannot forcibly kill a blocking network/browser thread; the service unit caps stop at 30 seconds with `KillMode=mixed`.
- `bookmark-manager.service` and `deploy.sh` install the updated unit. No production deployment was performed by the agent.
- Local mocked-broker SIGTERM smoke test exited in about 20 ms; tests passed.

## Validation state

- The last full suite run had **63 passing tests** before the latest investigation of bulk publishing head-of-line blocking.
- Earlier suites were expanded for summarization, embeddings, queue replay, and shutdown; rerun the full suite after changes rather than relying on this historical count.
- Earlier temporary subagents failed due to a provider max-token limit; do not treat their partial changes as independently reviewed.

## Active task

Fix the mobile layout of the **similar bookmarks** drawer in `/home/cameron/Git/Personal/bookmark-manager-frontend/src/SimilarBookmarksDrawer.tsx`. It is cut off on the left on mobile. Use the frontend's existing MUI patterns and add/adjust focused tests, then run the frontend checks. The similar pane uses `width: {xs: "100vw", sm: 480}` and default drawer padding, which are initial suspects, not a confirmed root cause.
