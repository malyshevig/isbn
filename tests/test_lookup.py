"""Unit tests for ISBN normalization, JSON extraction and cache."""

import time

from app.cache import TTLCache
from app.isbn_lookup import normalize_isbn
from app.llm_lookup import _extract_json, _to_book_info


def test_normalize_isbn():
    assert normalize_isbn("978-0-306-40615-7") == "9780306406157"
    assert normalize_isbn("0306406152") == "9780306406157"
    assert normalize_isbn("12345") is None
    assert normalize_isbn("hello") is None


def test_extract_json_plain():
    assert _extract_json('{"found": true}') == {"found": True}


def test_extract_json_fenced():
    text = 'Here you go:\n```json\n{"found": true, "title": "X"}\n```'
    assert _extract_json(text) == {"found": True, "title": "X"}


def test_extract_json_with_surrounding_text():
    text = 'Sure! {"found": true, "title": "X"} Hope that helps.'
    assert _extract_json(text) == {"found": True, "title": "X"}


def test_extract_json_none():
    assert _extract_json("no json here") is None


def test_to_book_info_not_found():
    assert _to_book_info("9780306406157", {"found": False}) is None


def test_to_book_info_requires_title():
    assert _to_book_info("9780306406157", {"found": True}) is None


def test_to_book_info_normalizes():
    data = {
        "found": True,
        "title": "Book",
        "authors": "Author One",
        "year": "2001",
        "publisher": " Pub ",
    }
    book = _to_book_info("9780306406157", data)
    assert book["authors"] == ["Author One"]
    assert book["year"] == 2001
    assert book["publisher"] == "Pub"
    assert book["source"] == "llm"


def test_ttl_cache_basic():
    cache = TTLCache(60, 2)
    cache.set("a", 1)
    assert cache.get("a") == 1
    cache.set("b", 2)
    cache.set("c", 3)  # evicts oldest ("a")
    assert cache.get("a") is None
    assert cache.get("c") == 3


def test_ttl_cache_expiry():
    cache = TTLCache(0.01, 10)
    cache.set("x", 42)
    assert cache.get("x") == 42
    time.sleep(0.02)
    assert cache.get("x") is None