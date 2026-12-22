"""One log line per report stage: how many model calls it made, their tokens, and how long it took."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from time import perf_counter
from typing import Any

logger = logging.getLogger("sports_analyst.model_usage")


@contextmanager
def model_stage(stage: str) -> Iterator[list[Any]]:
    """Yields LangChain callbacks that count this stage's model calls, helper agents included.

    Token counts are those the provider reports; ``cached`` is the part of the input it had already processed.
    """
    from langchain_core.callbacks import BaseCallbackHandler

    totals = {"calls": 0, "input": 0, "cached": 0, "output": 0, "reasoning": 0}
    lock = Lock()  # Helper agents and claim groups finish on their own threads.

    class Usage(BaseCallbackHandler):
        def on_llm_end(self, response: Any, **_kwargs: Any) -> None:
            generations = getattr(response, "generations", None) or [[]]
            message = getattr(generations[0][0], "message", None) if generations[0] else None
            usage = getattr(message, "usage_metadata", None) or {}
            with lock:
                totals["calls"] += 1
                totals["input"] += usage.get("input_tokens") or 0
                totals["output"] += usage.get("output_tokens") or 0
                totals["cached"] += (usage.get("input_token_details") or {}).get("cache_read") or 0
                totals["reasoning"] += (usage.get("output_token_details") or {}).get("reasoning") or 0

    started = perf_counter()
    try:
        yield [Usage()]
    finally:
        logger.info("model_stage stage=%s duration_ms=%d %s", stage, round((perf_counter() - started) * 1000),
                    " ".join(f"{name}={value}" for name, value in totals.items()))
