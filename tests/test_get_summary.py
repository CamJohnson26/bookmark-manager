import os
import unittest
from unittest.mock import patch

from bookmark_library.page_parser.get_summary import _chunks, get_summary
from ollama_apis.prompts import (
    FINAL_SUMMARIZATION_PROMPT,
    PARTIAL_SUMMARIZATION_PROMPT,
    REDUCE_SUMMARIZATION_PROMPT,
    SUMMARIZATION_PROMPT,
)


def contents(prompt, template):
    before, after = template.split("{text}")
    if not prompt.startswith(before) or not prompt.endswith(after):
        return None
    return prompt[len(before):len(prompt) - len(after)]


class ChunkTests(unittest.TestCase):
    def test_round_trip_and_utf8_byte_bounds(self):
        for text in (
            "αβ🌍" * 200,
            "word " * 100 + "\n\n" + "finish",
            "a" * 1000,
            "\n" * 500,
            "one short paragraph",
        ):
            with self.subTest(text=text[:20]):
                parts = _chunks(text, 37, 100)
                self.assertEqual("".join(parts), text)
                self.assertTrue(all(len(part.encode("utf-8")) <= 37 for part in parts))
                self.assertTrue(all(parts))

    def test_prefers_paragraph_before_a_later_space(self):
        first = "a paragraph here\n"
        text = first + "more words in a second paragraph"
        self.assertEqual(_chunks(text, 24, 10)[0], first)

    def test_chunk_limit_rejected(self):
        with self.assertRaisesRegex(ValueError, "chunk limit"):
            _chunks("a" * 100, 10, 9)


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "BOOKMARK_SUMMARY_PROMPT_BYTES": "1400",
            "BOOKMARK_SUMMARY_MAX_CHUNKS": "256",
            "BOOKMARK_SUMMARY_MAX_REDUCTION_ROUNDS": "4",
            "BOOKMARK_SUMMARY_MAX_CALLS": "512",
            "BOOKMARK_SUMMARY_TIMEOUT_SECONDS": "1200",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    @patch("bookmark_library.page_parser.get_summary.chat", return_value="  Summary  \n")
    def test_short_path_uses_original_prompt_once(self, chat):
        self.assertEqual(get_summary("A short article."), "Summary")
        chat.assert_called_once_with(SUMMARIZATION_PROMPT.format(text="A short article."))

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_long_article_is_covered_in_order_and_prompts_bounded(self, chat):
        source = " ".join(f"Paragraph-{i}-🌍" for i in range(500))
        seen = []

        def respond(prompt):
            self.assertLessEqual(len(prompt.encode("utf-8")), 1400)
            part = contents(prompt, PARTIAL_SUMMARIZATION_PROMPT)
            if part is not None:
                seen.append(part)
                return f"partial-{len(seen)}"
            self.assertIsNotNone(contents(prompt, FINAL_SUMMARIZATION_PROMPT))
            return "final summary"

        chat.side_effect = respond
        self.assertEqual(get_summary(source), "final summary")
        self.assertGreater(len(seen), 1)
        self.assertEqual("".join(seen), source)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_multi_round_reduction_covers_all_partial_outputs(self, chat):
        source = "x" * 20000
        mapped = []
        reduced_inputs = []
        finalized = []

        def respond(prompt):
            self.assertLessEqual(len(prompt.encode("utf-8")), 1400)
            if contents(prompt, PARTIAL_SUMMARIZATION_PROMPT) is not None:
                result = f"M{len(mapped):03}" + "m" * 300
                mapped.append(result)
                return result
            part = contents(prompt, REDUCE_SUMMARIZATION_PROMPT)
            if part is not None:
                reduced_inputs.append(part)
                return "R" * 200
            part = contents(prompt, FINAL_SUMMARIZATION_PROMPT)
            self.assertIsNotNone(part)
            finalized.append(part)
            return "result"

        chat.side_effect = respond
        self.assertEqual(get_summary(source), "result")
        self.assertGreater(len(reduced_inputs), 1)
        # Each round processes every byte, even when a summary crosses a boundary.
        expected = "\n\n".join(mapped)
        position = 0
        calls_in_round = 0
        rounds = 0
        for part in reduced_inputs:
            self.assertTrue(expected.startswith(part, position))
            position += len(part)
            calls_in_round += 1
            if position == len(expected):
                expected = "\n\n".join("R" * 200 for _ in range(calls_in_round))
                position = 0
                calls_in_round = 0
                rounds += 1
        self.assertGreaterEqual(rounds, 2)
        self.assertEqual(position, 0)
        self.assertEqual(finalized[0], expected)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_no_convergence_fails_instead_of_truncating(self, chat):
        def respond(prompt):
            if contents(prompt, PARTIAL_SUMMARIZATION_PROMPT) is not None:
                return "M" * 1000
            part = contents(prompt, REDUCE_SUMMARIZATION_PROMPT)
            if part is not None:
                return part
            self.fail("Should not finalize an oversized reduction")
        chat.side_effect = respond
        with self.assertRaisesRegex(ValueError, "did not converge"):
            get_summary("x" * 5000)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_reduction_round_limit_fails(self, chat):
        os.environ["BOOKMARK_SUMMARY_MAX_REDUCTION_ROUNDS"] = "1"
        def respond(prompt):
            if contents(prompt, PARTIAL_SUMMARIZATION_PROMPT) is not None:
                return "m" * 800
            if contents(prompt, REDUCE_SUMMARIZATION_PROMPT) is not None:
                return "r" * 500
            self.fail("Should not finalize an oversized reduction")
        chat.side_effect = respond
        with self.assertRaisesRegex(ValueError, "round limit"):
            get_summary("x" * 10000)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_chunk_limit_checked_before_any_chat(self, chat):
        os.environ["BOOKMARK_SUMMARY_MAX_CHUNKS"] = "2"
        with self.assertRaisesRegex(ValueError, "chunk limit"):
            get_summary("x" * 10000)
        chat.assert_not_called()

    @patch("bookmark_library.page_parser.get_summary.chat", return_value="partial")
    def test_call_limit_cannot_save_partial_summary(self, chat):
        with patch.dict(os.environ, {"BOOKMARK_SUMMARY_MAX_CALLS": "1"}):
            with self.assertRaisesRegex(ValueError, "chat call limit"):
                get_summary("x" * 5000)
        chat.assert_called_once()

    @patch("bookmark_library.page_parser.get_summary.chat", return_value="late response")
    def test_rejects_result_after_total_deadline(self, chat):
        with patch.dict(os.environ, {"BOOKMARK_SUMMARY_TIMEOUT_SECONDS": "2"}), \
                patch("bookmark_library.page_parser.get_summary.time.monotonic", side_effect=[0, 1, 3]):
            with self.assertRaisesRegex(TimeoutError, "time budget"):
                get_summary("Some text.")
        chat.assert_called_once()

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_invalid_settings_fail_before_chat(self, chat):
        for name, value in (("BOOKMARK_SUMMARY_PROMPT_BYTES", "300"),
                            ("BOOKMARK_SUMMARY_PROMPT_BYTES", "999999"),
                            ("BOOKMARK_SUMMARY_MAX_CHUNKS", "0"),
                            ("BOOKMARK_SUMMARY_MAX_REDUCTION_ROUNDS", "no")):
            with self.subTest(name=name), patch.dict(os.environ, {name: value}):
                with self.assertRaises(ValueError):
                    get_summary("text")
        chat.assert_not_called()

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_empty_source_and_outputs_fail(self, chat):
        for text in (None, "", "  \n"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "empty page"):
                get_summary(text)
        chat.return_value = " \n "
        with self.assertRaisesRegex(ValueError, "empty output"):
            get_summary("article")
        chat.return_value = None
        with self.assertRaisesRegex(ValueError, "empty output"):
            get_summary("x" * 5000)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_chat_errors_propagate(self, chat):
        chat.side_effect = RuntimeError("server failure")
        with self.assertRaisesRegex(RuntimeError, "server failure"):
            get_summary("x" * 5000)

    @patch("bookmark_library.page_parser.get_summary.chat")
    def test_whitespace_only_chunks_are_not_sent(self, chat):
        seen = []
        def respond(prompt):
            part = contents(prompt, PARTIAL_SUMMARIZATION_PROMPT)
            if part is not None:
                self.assertTrue(part.strip())
                seen.append(part)
                return "partial"
            return "final"
        chat.side_effect = respond
        self.assertEqual(get_summary("a" + " " * 6000 + "z"), "final")
        self.assertEqual("".join(seen).replace(" ", ""), "az")
        self.assertIn("a", seen[0])
        self.assertIn("z", seen[-1])


if __name__ == "__main__":
    unittest.main()
