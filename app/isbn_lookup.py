"""Book metadata lookup via isbnlib (Google Books and other registries)."""

import asyncio
import logging

import isbnlib

logger = logging.getLogger(__name__)

# isbnlib web services to try, in order. OpenLibrary is reliable;
# Google Books ("goob") is richer but rate-limits aggressively.
ISBNLIB_SERVICES = ("openl", "goob")


def normalize_isbn(raw: str) -> str | None:
    """Validate and normalize an ISBN to canonical ISBN-13 form."""
    cleaned = isbnlib.clean(raw)
    if isbnlib.is_isbn10(cleaned) or isbnlib.is_isbn13(cleaned):
        return isbnlib.to_isbn13(cleaned)
    return None


def _fetch(isbn: str) -> dict | None:
    """Blocking isbnlib lookup; tries services in order, returns metadata or None."""
    for service in ISBNLIB_SERVICES:
        try:
            meta = isbnlib.meta(isbn, service=service)
        except Exception:  # network errors, rate limits, registry failures, ...
            logger.warning("isbnlib service %r failed for %s", service, isbn, exc_info=True)
            continue
        if meta:
            return meta
    return None


def _cover_url(isbn: str) -> str | None:
    try:
        return isbnlib.cover(isbn)
    except Exception:
        return None


def _to_book_info(isbn: str, meta: dict) -> dict:
    authors_raw = meta.get("Authors") or ""
    if isinstance(authors_raw, list):
        authors = [str(a).strip() for a in authors_raw if str(a).strip()]
    else:
        authors = [a.strip() for a in str(authors_raw).split(",") if a.strip()]
    year_raw = str(meta.get("Year") or "").strip()
    year = int(year_raw) if year_raw.isdigit() else None
    return {
        "isbn": isbn,
        "title": meta.get("Title") or None,
        "authors": authors,
        "publisher": meta.get("Publisher") or None,
        "year": year,
        "language": meta.get("Language") or None,
        "source": "isbnlib",
    }


async def lookup(isbn: str, timeout: float) -> dict | None:
    """Look up a book by canonical ISBN-13. Returns a BookInfo dict or None."""
    try:
        meta = await asyncio.wait_for(asyncio.to_thread(_fetch, isbn), timeout)
    except asyncio.TimeoutError:
        logger.warning("isbnlib lookup timed out for %s", isbn)
        return None
    if meta is None:
        return None
    book = _to_book_info(isbn, meta)
    try:
        cover = await asyncio.wait_for(asyncio.to_thread(_cover_url, isbn), timeout)
    except asyncio.TimeoutError:
        cover = None
    if cover:
        book["cover_url"] = cover
    return book