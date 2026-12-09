import logging
import os

from dotenv import load_dotenv
import requests

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_MODEL = 'gpt-oss:20b'
CHAT_CONTEXT_TOKENS = 16384
CHAT_OUTPUT_TOKENS = 2048
CHAT_RETRY_OUTPUT_TOKENS = 4096
# Reserve room for Ollama's chat template and runner behavior. GPT-OSS uses a
# byte-level tokenizer, so UTF-8 bytes are a conservative bound for source text.
MAX_SUMMARY_PROMPT_BYTES = CHAT_CONTEXT_TOKENS // 2 - 1024
DEFAULT_EMBEDDING_MODEL = os.getenv("BOOKMARK_EMBEDDING_MODEL", "embeddinggemma")
OLLAMA_API_ENDPOINT = os.environ.get("OLLAMA_API_ENDPOINT")

def chat(prompt):
    endpoint = (os.getenv('OLLAMA_API_ENDPOINT') or os.getenv('OLLAMA_HOST') or 'http://localhost:11434')
    if '://' not in endpoint:
        endpoint = f'http://{endpoint}'
    timeout = float(os.getenv('OLLAMA_CHAT_TIMEOUT_SECONDS', '300'))
    # The pinned Ollama Python client does not expose GPT-OSS's think setting.
    # num_predict counts reasoning as well as the visible summary.
    for limit in (CHAT_OUTPUT_TOKENS, CHAT_RETRY_OUTPUT_TOKENS):
        response = requests.post(
            f"{endpoint.rstrip('/')}/api/chat",
            json={
                'model': DEFAULT_MODEL,
                'messages': [{'role': 'user', 'content': prompt}],
                'think': 'low',
                'stream': False,
                'options': {'num_ctx': CHAT_CONTEXT_TOKENS, 'num_predict': limit, 'temperature': 0.2},
            },
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
        reason = data.get('done_reason')
        logger.info(
            'Ollama chat completed: prompt_tokens=%s output_tokens=%s limit=%s reason=%s',
            data.get('prompt_eval_count'), data.get('eval_count'), limit, reason,
        )
        if reason != 'length':
            return data['message']['content']
        if limit == CHAT_OUTPUT_TOKENS:
            logger.warning('Ollama hit its generation limit; retrying with %s tokens', CHAT_RETRY_OUTPUT_TOKENS)
    raise ValueError(f'Ollama chat stopped at its output limit after retry ({CHAT_RETRY_OUTPUT_TOKENS} tokens)')

def embed(prompt, model=DEFAULT_EMBEDDING_MODEL):
    endpoint = os.environ.get("OLLAMA_API_ENDPOINT") or OLLAMA_API_ENDPOINT
    if not endpoint:
        raise ValueError("OLLAMA_API_ENDPOINT is not configured")

    response = requests.post(
        f"{endpoint.rstrip('/')}/api/embed",
        json={"model": model, "input": prompt, "truncate": False},
        timeout=120,
    )
    if not response.ok:
        raise RuntimeError(f"Ollama embed failed ({response.status_code}): {response.text}")

    data = response.json()
    embeddings = data.get("embeddings") or []
    if not embeddings or not isinstance(embeddings[0], list):
        raise ValueError(f"Ollama returned invalid embeddings payload: {data}")
    return embeddings[0]