import logging
import os
import time

from ollama_apis.run_prompt import MAX_SUMMARY_PROMPT_BYTES, chat
from ollama_apis.prompts import (
    FINAL_SUMMARIZATION_PROMPT,
    PARTIAL_SUMMARIZATION_PROMPT,
    REDUCE_SUMMARIZATION_PROMPT,
    SUMMARIZATION_PROMPT,
)


# This budget counts the entire formatted prompt, not just article text.
DEFAULT_MAX_CHUNKS = 256
DEFAULT_MAX_REDUCTION_ROUNDS = 4
DEFAULT_MAX_CALLS = 512
DEFAULT_TIMEOUT_SECONDS = 1200

logger = logging.getLogger(__name__)


def _positive_setting(name, default):
    value = os.environ.get(name, str(default))
    try:
        number = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if number <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _byte_length(text):
    return len(text.encode("utf-8"))


def _capacity(template, prompt_bytes):
    # Each template contains exactly one text field. Count all instructions and
    # delimiters, not just the source text.
    capacity = prompt_bytes - _byte_length(template.format(text=""))
    if capacity < 4:
        raise ValueError("BOOKMARK_SUMMARY_PROMPT_BYTES is too small for the summarization prompts")
    return capacity


def _chunks(text, max_bytes, max_chunks):
    """Split without overlap or loss, preferring paragraph/word boundaries.

    A long word or paragraph is split at a Unicode character boundary instead.
    Joining the returned chunks exactly reconstructs the input.
    """
    chunks = []
    start = 0
    while start < len(text):
        # At most max_bytes Unicode code points can fit, and binary search finds
        # the largest prefix whose UTF-8 encoding actually fits.
        low, high = start, min(len(text), start + max_bytes)
        while low < high:
            mid = (low + high + 1) // 2
            if _byte_length(text[start:mid]) <= max_bytes:
                low = mid
            else:
                high = mid - 1
        end = low
        if end == start:
            raise ValueError("Chunk budget cannot fit a Unicode character")
        if end < len(text):
            # Avoid tiny chunks: prefer a break in the latter half only.
            halfway = start + (end - start) // 2
            window = text[halfway:end]
            for separator in ("\n\n", "\n"):
                pos = window.rfind(separator)
                if pos >= 0:
                    end = halfway + pos + len(separator)
                    break
            else:
                for i in range(end - 1, halfway - 1, -1):
                    if text[i].isspace():
                        end = i + 1
                        break
        chunks.append(text[start:end])
        if len(chunks) > max_chunks:
            raise ValueError(f"Summarization exceeds the {max_chunks}-chunk limit")
        start = end
    return chunks


class _WorkBudget:
    def __init__(self, prompt_bytes, max_calls, timeout_seconds):
        self.prompt_bytes = prompt_bytes
        self.max_calls = max_calls
        self.calls = 0
        self.deadline = time.monotonic() + timeout_seconds

    def check_time(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Summarization exceeded its total time budget")

    def summarize(self, prompt):
        self.check_time()
        if self.calls >= self.max_calls:
            raise ValueError("Summarization exceeded its total chat call limit")
        if _byte_length(prompt) > self.prompt_bytes:
            raise ValueError("Summarization prompt exceeds its byte budget")
        self.calls += 1
        summary = chat(prompt)
        # An in-flight call cannot be interrupted here, but a late result must
        # not be accepted as if it had met the overall deadline.
        self.check_time()
        if not summary or not summary.strip():
            raise ValueError("Summarization returned empty output")
        return summary.strip()


def get_summary(text):
    if not text or not text.strip():
        raise ValueError("Cannot summarize empty page text")

    prompt_bytes = _positive_setting("BOOKMARK_SUMMARY_PROMPT_BYTES", MAX_SUMMARY_PROMPT_BYTES)
    if prompt_bytes > MAX_SUMMARY_PROMPT_BYTES:
        raise ValueError(f"BOOKMARK_SUMMARY_PROMPT_BYTES must not exceed {MAX_SUMMARY_PROMPT_BYTES}")
    max_chunks = _positive_setting("BOOKMARK_SUMMARY_MAX_CHUNKS", DEFAULT_MAX_CHUNKS)
    max_rounds = _positive_setting("BOOKMARK_SUMMARY_MAX_REDUCTION_ROUNDS", DEFAULT_MAX_REDUCTION_ROUNDS)
    max_calls = _positive_setting("BOOKMARK_SUMMARY_MAX_CALLS", DEFAULT_MAX_CALLS)
    timeout_seconds = _positive_setting("BOOKMARK_SUMMARY_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
    work = _WorkBudget(prompt_bytes, max_calls, timeout_seconds)
    # Validate every template before issuing any requests.
    short_capacity = _capacity(SUMMARIZATION_PROMPT, prompt_bytes)
    map_capacity = _capacity(PARTIAL_SUMMARIZATION_PROMPT, prompt_bytes)
    reduce_capacity = _capacity(REDUCE_SUMMARIZATION_PROMPT, prompt_bytes)
    final_capacity = _capacity(FINAL_SUMMARIZATION_PROMPT, prompt_bytes)

    source_bytes = _byte_length(text)
    if source_bytes <= short_capacity:
        return work.summarize(SUMMARIZATION_PROMPT.format(text=text))

    parts = _chunks(text, map_capacity, max_chunks)
    logger.info("Summarizing %s source bytes in %s chunks", source_bytes, len(parts))
    summaries = [
        work.summarize(PARTIAL_SUMMARIZATION_PROMPT.format(text=part))
        for part in parts if part.strip()
    ]
    combined = "\n\n".join(summaries)

    for round_number in range(1, max_rounds + 1):
        if _byte_length(combined) <= final_capacity:
            return work.summarize(FINAL_SUMMARIZATION_PROMPT.format(text=combined))
        parts = _chunks(combined, reduce_capacity, max_chunks)
        logger.info("Reducing partial summaries in %s chunks (round %s)", len(parts), round_number)
        reduced = "\n\n".join(
            work.summarize(REDUCE_SUMMARIZATION_PROMPT.format(text=part))
            for part in parts if part.strip()
        )
        if _byte_length(reduced) >= _byte_length(combined) and _byte_length(reduced) > final_capacity:
            raise ValueError("Summarization reduction did not converge")
        combined = reduced

    if _byte_length(combined) <= final_capacity:
        return work.summarize(FINAL_SUMMARIZATION_PROMPT.format(text=combined))
    raise ValueError("Summarization exceeded the reduction round limit")
