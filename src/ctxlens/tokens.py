"""Token estimation.

DeepSeek's tokenizer is the best available local approximation for the traffic
this tool inspects. When it is not installed (or the asset is missing) we use a
CJK-aware character heuristic. Every number exposed by the tool is labelled as
an estimate in the UI.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from functools import lru_cache

from .config import TOKENIZER_PATH

_CJK = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\uf900-\ufaff]"
)

_tokenizer = None
_tokenizer_checked = False


def _load_tokenizer():
    global _tokenizer, _tokenizer_checked
    if _tokenizer_checked:
        return _tokenizer
    _tokenizer_checked = True
    path = os.path.expanduser(TOKENIZER_PATH)
    if not os.path.exists(path):
        return None
    try:
        from tokenizers import Tokenizer

        _tokenizer = Tokenizer.from_file(path)
    except Exception:
        _tokenizer = None
    return _tokenizer


@lru_cache(maxsize=1)
def tokenizer_available() -> bool:
    return _load_tokenizer() is not None


def estimate_text_heuristic(text: str) -> int:
    """Fast, allocation-free estimate used for small nodes and list summaries."""
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    other = max(0, len(text) - cjk)
    return max(1, math.ceil(cjk / 1.5 + other / 3.8))


def estimate_text(text: str, model: str = "") -> int:
    """Estimate tokens for a string. Never raises."""
    if not text:
        return 0
    tk = _load_tokenizer()
    if tk is not None:
        try:
            return len(tk.encode(text, add_special_tokens=False).ids)
        except Exception:
            pass
    return estimate_text_heuristic(text)


def estimate_obj(value, model: str = "") -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return estimate_text(value, model)
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        text = str(value)
    return estimate_text(text, model)


class TokenCounter:
    """Per-tree counter with a content-addressed cache.

    A single request can contain hundreds of nodes; hashing the text avoids
    re-running the tokenizer over the same large block more than once.
    """

    def __init__(self, model: str = ""):
        self.model = model
        self._cache: dict[tuple[int, bytes], int] = {}

    def text(self, text: str) -> int:
        if not text:
            return 0
        # The tokenizer has a noticeable per-call overhead; 2,000+ small nodes
        # would dominate request latency. Large blocks carry the token budget,
        # so use the exact tokenizer there and the heuristic for small strings.
        if len(text) < 800:
            return estimate_text_heuristic(text)
        digest = hashlib.blake2b(
            text.encode("utf-8", "replace"), digest_size=8
        ).digest()
        key = (len(text), digest)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        value = estimate_text(text, self.model)
        self._cache[key] = value
        return value

    def obj(self, value) -> int:
        if isinstance(value, str):
            return self.text(value)
        try:
            return self.text(json.dumps(value, ensure_ascii=False, default=str))
        except Exception:
            return self.text(str(value))
