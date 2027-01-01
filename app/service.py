"""Orchestration: isbnlib first, LLM fallback, caching."""

import logging

from langfuse import observe

from . import isbn_lookup, llm_lookup
from .cache import TTLCache
from .config import Settings
from .schemas import BookInfo

logger = logging.getLogger(__name__)


class InvalidIsbnError(Exception):
    def __init__(self, raw: str) -> None:
        super().__init__(f"'{raw}' is not a valid ISBN-10 or ISBN-13")
        self.raw = raw


class BookNotFoundError(Exception):
    def __init__(self, isbn: str) -> None:
        super().__init__(f"No book found for ISBN {isbn}")
        self.isbn = isbn


class LookupUnavailableError(Exception):
    """Both isbnlib and the LLM fallback failed (network/provider issues)."""


class BookService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cache = TTLCache(settings.cache_ttl_seconds, settings.cache_max_size)

    @observe()
    async def find_book(self, raw_isbn: str) -> BookInfo:
        isbn = isbn_lookup.normalize_isbn(raw_isbn)
        if isbn is None:
            raise InvalidIsbnError(raw_isbn)

        cached = self._cache.get(isbn)
        if cached is not None:
            return cached

        book = await isbn_lookup.lookup(isbn, self._settings.isbnlib_timeout)
        if book is None:
            logger.info("isbnlib found nothing for %s, falling back to LLM", isbn)
            try:
                book = await llm_lookup.lookup(isbn, self._settings)
            except LookupError as exc:
                raise LookupUnavailableError(str(exc)) from exc

        if book is None:
            raise BookNotFoundError(isbn)

        result = BookInfo(**book)
        self._cache.set(isbn, result)
        return result