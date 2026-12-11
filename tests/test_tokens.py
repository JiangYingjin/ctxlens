from ctxlens.tokens import TokenCounter, estimate_text, estimate_text_heuristic, tokenizer_available


def test_heuristic_cjk_vs_ascii():
    assert estimate_text_heuristic("hello world") > 0
    assert estimate_text_heuristic("你好世界") > 0
    # CJK is denser than ASCII in tokens per character.
    assert estimate_text_heuristic("你好世界") >= estimate_text_heuristic("abcd")


def test_token_counter_consistency():
    counter = TokenCounter("test-model")
    text = "hello " * 200
    assert counter.text(text) == counter.text(text)
    assert counter.text("") == 0


def test_estimate_text_never_raises():
    assert estimate_text("") == 0
    assert estimate_text("a" * 1000) > 0
    assert isinstance(tokenizer_available(), bool)
