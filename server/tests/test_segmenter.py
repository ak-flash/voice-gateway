from server.providers.segmenter import SentenceSegmenter


def test_segmenter_splits_stream_by_sentences():
    seg = SentenceSegmenter()
    assert seg.feed("Привет") == []
    assert seg.feed(", мир! Как") == ["Привет, мир!"]
    assert seg.feed(" дела?") == []
    assert seg.flush() == ["Как дела?"]


def test_segmenter_flush_tail_and_newlines():
    seg = SentenceSegmenter()
    assert seg.feed("Первая строка\nвторая") == ["Первая строка"]
    assert seg.flush() == ["вторая"]


def test_segmenter_long_chunk_splits_by_comma_or_space():
    seg = SentenceSegmenter(max_chars=40)
    out = seg.feed("очень длинная фраза, " + "слово " * 20)
    assert out and all(len(x) <= 40 for x in out)
    assert seg.flush()
