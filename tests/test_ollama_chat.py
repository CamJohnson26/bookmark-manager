import unittest
from unittest.mock import Mock, patch

import requests

from ollama_apis import run_prompt


def response(reason, content):
    return Mock(**{'json.return_value': {'message': {'content': content}, 'done_reason': reason}})


class OllamaChatTests(unittest.TestCase):
    def test_returns_completed_response_with_low_reasoning(self):
        with patch.object(run_prompt.requests, 'post', return_value=response('stop', 'A summary')) as post:
            self.assertEqual(run_prompt.chat('Prompt'), 'A summary')
        post.assert_called_once()
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['model'], run_prompt.DEFAULT_MODEL)
        self.assertEqual(payload['messages'], [{'role': 'user', 'content': 'Prompt'}])
        self.assertEqual(payload['think'], 'low')
        self.assertFalse(payload['stream'])
        self.assertEqual(payload['options'], {'num_ctx': 16384, 'num_predict': 2048, 'temperature': 0.2})

    def test_retries_capped_response_with_more_tokens(self):
        with patch.object(run_prompt.requests, 'post', side_effect=[
            response('length', 'Discard this'), response('stop', 'Complete summary'),
        ]) as post:
            self.assertEqual(run_prompt.chat('Prompt'), 'Complete summary')
        self.assertEqual(post.call_count, 2)
        retry = post.call_args.kwargs['json']
        self.assertEqual(retry['options']['num_predict'], 4096)
        self.assertEqual(retry['think'], 'low')

    def test_rejects_still_incomplete_response_after_one_retry(self):
        with patch.object(run_prompt.requests, 'post', return_value=response('length', 'Incomplete')) as post:
            with self.assertRaisesRegex(ValueError, 'output limit after retry'):
                run_prompt.chat('Prompt')
        self.assertEqual(post.call_count, 2)

    def test_http_error_is_not_retried_as_length(self):
        failed = Mock(**{'raise_for_status.side_effect': requests.HTTPError('server error')})
        with patch.object(run_prompt.requests, 'post', return_value=failed) as post:
            with self.assertRaises(requests.HTTPError):
                run_prompt.chat('Prompt')
        post.assert_called_once()
        failed.json.assert_not_called()


if __name__ == '__main__':
    unittest.main()
