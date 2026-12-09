import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bookmark_library.embeddings.sync import sync_bookmark_embeddings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)


def main():
    parser = argparse.ArgumentParser(
        description="Backfill and recalculate bookmark summary embeddings in pgvector."
    )
    parser.add_argument("--dry-run", action="store_true", help="Report counts without writing.")
    parser.add_argument("--limit", type=int, default=None, help="Max bookmarks to embed in this run.")
    parser.add_argument("--batch-size", type=int, default=50, help="Progress log and delete batch size.")
    parser.add_argument("--force", action="store_true", help="Recompute all non-empty summaries.")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be greater than zero")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be greater than zero")

    counts = sync_bookmark_embeddings(
        force=args.force,
        limit=args.limit,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
    )
    print(
        f"embedded={counts['embedded']} skipped={counts['skipped']} "
        f"failed={counts['failed']} pruned={counts['pruned']} "
        f"would_embed={counts['would_embed']}"
    )
    if counts["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
