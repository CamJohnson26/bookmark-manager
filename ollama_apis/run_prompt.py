import os

from dotenv import load_dotenv
from ollama import Client
import requests

load_dotenv()

DEFAULT_MODEL = 'gpt-oss:20b'  # Change to your preferred model
DEFAULT_EMBEDDING_MODEL = os.getenv("BOOKMARK_EMBEDDING_MODEL", "embeddinggemma")
OLLAMA_API_ENDPOINT = os.environ.get("OLLAMA_API_ENDPOINT")

client = Client(
  host=OLLAMA_API_ENDPOINT,
)

def chat(prompt):
    try:
        response = client.chat(model=DEFAULT_MODEL, messages=[
          {
            'role': 'user',
            'content': prompt,
          },
        ])
        return response['message']['content']
    except Exception as e:
        print('Error during chat:', e)
        raise e

def embed(prompt, model=DEFAULT_EMBEDDING_MODEL):
    try:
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
    except Exception as e:
        print('Error calculating embeddings:', e)
        raise e