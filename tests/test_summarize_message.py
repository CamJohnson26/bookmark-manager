import json
import unittest

from bookmark_library.queue.messages import parse_summarize_message


class ParseSummarizeMessageTests(unittest.TestCase):
    def test_plain_url(self):
        self.assertEqual(
            parse_summarize_message(b"https://example.com"),
            {"url": "https://example.com", "force": False},
        )

    def test_json_url_without_force(self):
        self.assertEqual(
            parse_summarize_message(json.dumps({"url": "https://example.com"}).encode()),
            {"url": "https://example.com", "force": False},
        )

    def test_json_url_with_force(self):
        self.assertEqual(
            parse_summarize_message(
                json.dumps({"url": "https://example.com", "force": True}).encode()
            ),
            {"url": "https://example.com", "force": True},
        )

    def test_json_string(self):
        self.assertEqual(
            parse_summarize_message(json.dumps("https://example.com").encode()),
            {"url": "https://example.com", "force": False},
        )

    def test_malformed_json_object_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_summarize_message(b"{not json")

    def test_missing_url_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_summarize_message(b'{"force": true}')

    def test_non_object_json_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_summarize_message(b'["https://example.com"]')


if __name__ == "__main__":
    unittest.main()
