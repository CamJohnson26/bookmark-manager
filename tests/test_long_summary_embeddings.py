import math
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import psycopg2.pool

with patch.object(psycopg2.pool, "ThreadedConnectionPool"):
    from bookmark_library.embeddings import sync
    from bookmark_library.vector_db.db_actions import compute_summary_hash


OVERFLOW = 'Ollama embed failed (400): {"error":"the input length exceeds the context length"}'


class LongSummaryTests(unittest.TestCase):
    def test_split_prefers_boundaries_without_losing_text(self):
        text = "First paragraph.\nSecond paragraph."
        left, right = sync._split_summary(text)
        self.assertEqual(left + right, text)
        self.assertTrue(left.endswith("\n"))
        left, right = sync._split_summary("firstword secondword")
        self.assertEqual(left, "firstword ")
        self.assertEqual(left + right, "firstword secondword")
        self.assertEqual(sync._split_summary("abcd"), ("ab", "cd"))

    def test_single_vector_is_unchanged(self):
        with patch.object(sync, "embed", return_value=[2.0, 3.0]) as embed:
            self.assertEqual(sync._embed_full_summary("short", "m"), ([2.0, 3.0], sync.SINGLE_EMBEDDING_POLICY))
        embed.assert_called_once_with("short", model="m")

    def test_recursive_chunks_cover_unicode_and_use_character_weights(self):
        calls = []
        leaves = []

        def embed(text, model):
            calls.append(text)
            if len(text) > 2:
                raise RuntimeError(OVERFLOW)
            leaves.append(text)
            return [1.0, 0.0] if text[0] in "a😀" else [0.0, 1.0]

        with patch.object(sync, "embed", side_effect=embed):
            result, policy = sync._embed_full_summary("a😀bcdef", "custom")
        self.assertEqual(policy, sync.CHUNKED_EMBEDDING_POLICY)
        self.assertEqual(calls[0], "a😀bcdef")
        self.assertEqual("".join(leaves), "a😀bcdef")
        self.assertEqual(leaves, ["a", "😀b", "cd", "ef"])
        self.assertAlmostEqual(result[0], 3 / math.sqrt(25))
        self.assertAlmostEqual(result[1], 4 / math.sqrt(25))
        self.assertAlmostEqual(math.hypot(*result), 1.0)

    def test_shared_wrapper_requests_truncate_false_on_every_chunk(self):
        from ollama_apis import run_prompt
        class Response:
            def __init__(self, text):
                self.ok = len(text) <= 2
                self.status_code = 200 if self.ok else 400
                self.text = '{"error":"the input length exceeds the context length"}'

            def json(self):
                return {"embeddings": [[1.0, 2.0]]}

        def post(url, json, timeout):
            self.assertFalse(json["truncate"])
            self.assertEqual(json["model"], "m")
            return Response(json["input"])

        with patch.object(run_prompt.requests, "post", side_effect=post) as post_mock, \
                patch.dict(run_prompt.os.environ, {"OLLAMA_API_ENDPOINT": "http://example"}):
            result, _ = sync._embed_full_summary("abcdef", "m")
        self.assertEqual(post_mock.call_count, 7)
        self.assertAlmostEqual(math.hypot(*result), 1.0)

    def test_real_overflow_only(self):
        self.assertTrue(sync._is_context_overflow(RuntimeError(OVERFLOW)))
        self.assertTrue(sync._is_context_overflow(RuntimeError(
            "Ollama embed failed (400): the input length exceeds the context length")))
        for error in [
            RuntimeError("Ollama down"),
            RuntimeError('Ollama embed failed (500): {"error":"the input length exceeds the context length"}'),
            RuntimeError('Ollama embed failed (400): {"error":"another failure"}'),
            RuntimeError('Ollama embed failed (400): {"error":"not the input length exceeds the context length"}'),
            ValueError(OVERFLOW),
        ]:
            with self.subTest(error=error), patch.object(sync, "embed", side_effect=error) as embed:
                with self.assertRaises(type(error)):
                    sync._embed_full_summary("abcdef", "m")
                self.assertEqual(embed.call_count, 1)

    def test_request_and_depth_limits(self):
        with patch.object(sync, "embed", side_effect=RuntimeError(OVERFLOW)) as embed, \
                patch.object(sync, "MAX_EMBED_REQUESTS", 3):
            with self.assertRaisesRegex(RuntimeError, "request limit"):
                sync._embed_full_summary("abcdefgh", "m")
            self.assertEqual(embed.call_count, 3)
        with patch.object(sync, "embed", side_effect=RuntimeError(OVERFLOW)) as embed, \
                patch.object(sync, "MAX_SPLIT_DEPTH", 1):
            with self.assertRaisesRegex(RuntimeError, "split depth"):
                sync._embed_full_summary("abcdefgh", "m")
            self.assertEqual(embed.call_count, 2)
        with patch.object(sync, "embed", side_effect=RuntimeError(OVERFLOW)):
            with self.assertRaisesRegex(RuntimeError, "cannot be split"):
                sync._embed_full_summary("a", "m")

    def test_rejects_result_after_total_deadline(self):
        with patch.object(sync, "EMBED_TIME_BUDGET_SECONDS", 2), \
                patch.object(sync.time, "monotonic", side_effect=[0, 1, 3]), \
                patch.object(sync, "embed", return_value=[1, 0]):
            with self.assertRaisesRegex(TimeoutError, "time budget"):
                sync._embed_full_summary("text", "m")

    def test_invalid_leaves_and_aggregate_fail(self):
        for invalid in ([], [0, 0], [math.nan], [math.inf], [True], ["1"], [10**1000]):
            with self.subTest(invalid=invalid), patch.object(sync, "embed", return_value=invalid):
                with self.assertRaises(ValueError):
                    sync._embed_full_summary("text", "m")
        for leaves in (([1, 0], [1]), ([1, 0], [-1, 0])):
            with self.subTest(leaves=leaves), patch.object(sync, "embed", side_effect=[RuntimeError(OVERFLOW), *leaves]):
                with self.assertRaises(ValueError):
                    sync._embed_full_summary("abcd", "m")

    def test_chunked_save_uses_full_hash_model_and_lock(self):
        summary = "abcdefg"
        def embed(text, model):
            if len(text) > 4:
                raise RuntimeError(OVERFLOW)
            return [1.0, 0.0] if text == "abc" else [0.0, 1.0]
        with patch.object(sync, "bookmark_embedding_lock", return_value=nullcontext()) as lock, \
                patch.object(sync, "get_url_by_id", return_value={"id": 3, "summary": summary}), \
                patch.object(sync, "get_vector_state", return_value=None), \
                patch.object(sync, "embed", side_effect=embed), \
                patch.object(sync, "upsert_ready_vector") as save:
            self.assertEqual(sync.embed_bookmark_by_id(3, model="custom"), "embedded")
        lock.assert_called_once_with(3)
        args = save.call_args.args
        self.assertEqual(args[:3], (3, compute_summary_hash(summary), "custom"))
        self.assertEqual(save.call_args.kwargs, {"embedding_policy": sync.CHUNKED_EMBEDDING_POLICY})
        self.assertAlmostEqual(args[3][0], 3 / 5)
        self.assertAlmostEqual(args[3][1], 4 / 5)

    def test_changed_summary_discards_chunked_result_and_error(self):
        with patch.object(sync, "get_vector_state", return_value=None), \
                patch.object(sync, "get_url_by_id", return_value={"summary": "new"}), \
                patch.object(sync, "embed", side_effect=[RuntimeError(OVERFLOW), [1, 0], [0, 1]]), \
                patch.object(sync, "upsert_ready_vector") as save, \
                patch.object(sync, "upsert_error_vector") as error:
            self.assertEqual(sync.embed_bookmark_summary(1, "old!"), "stale")
            save.assert_not_called()
            error.assert_not_called()
        with patch.object(sync, "get_vector_state", return_value=None), \
                patch.object(sync, "get_url_by_id", return_value={"summary": "new"}), \
                patch.object(sync, "embed", side_effect=RuntimeError("unavailable")), \
                patch.object(sync, "upsert_error_vector") as error:
            self.assertEqual(sync.embed_bookmark_summary(1, "old!"), "stale")
            error.assert_not_called()

    def test_failure_is_recorded_without_partial_write(self):
        with patch.object(sync, "get_vector_state", return_value=None), \
                patch.object(sync, "get_url_by_id", return_value={"summary": "abcd"}), \
                patch.object(sync, "embed", side_effect=[RuntimeError(OVERFLOW), [1, 0], RuntimeError("down")]), \
                patch.object(sync, "upsert_ready_vector") as save, \
                patch.object(sync, "upsert_error_vector") as error:
            with self.assertRaisesRegex(RuntimeError, "down"):
                sync.embed_bookmark_summary(1, "abcd", model="m")
            save.assert_not_called()
            error.assert_called_once_with(1, "m", "down")

    def test_legacy_fresh_rows_are_compatible_and_force_refreshes(self):
        summary = "abcdef"
        state = {"summary_hash": compute_summary_hash(summary), "model": "m",
                 "status": "ready", "has_embedding": True}
        with patch.object(sync, "get_vector_state", return_value=state), \
                patch.object(sync, "get_url_by_id", return_value={"summary": summary}), \
                patch.object(sync, "embed", return_value=[1, 2]) as embed, \
                patch.object(sync, "upsert_ready_vector") as save:
            self.assertEqual(sync.embed_bookmark_summary(1, summary, model="m"), "skipped")
            embed.assert_not_called()
            self.assertEqual(sync.embed_bookmark_summary(1, summary, force=True, model="m"), "embedded")
            save.assert_called_once_with(
                1, compute_summary_hash(summary), "m", [1, 2], embedding_policy=sync.SINGLE_EMBEDDING_POLICY
            )

    def test_bulk_candidates_include_obsolete_policy(self):
        summary = "summary"
        matching = {"summary_hash": compute_summary_hash(summary), "model": "m",
                    "status": "ready", "has_embedding": True}
        policies = [None, sync.SINGLE_EMBEDDING_POLICY, sync.CHUNKED_EMBEDDING_POLICY, "chunked-obsolete"]
        bookmarks = [{"id": index, "summary": summary} for index in range(len(policies))]
        states = {index: {**matching, "embedding_policy": policy} for index, policy in enumerate(policies)}
        with patch.object(sync, "get_all_urls_for_embedding", return_value=bookmarks), \
                patch.object(sync, "get_vector_states", return_value=states):
            self.assertEqual(sync.get_embedding_candidate_ids(model="m"), [3])
            self.assertEqual(sync.sync_bookmark_embeddings(model="m", dry_run=True)["would_embed"], 1)


if __name__ == "__main__":
    unittest.main()
