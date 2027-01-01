"""FastAPI application: book metadata lookup by ISBN."""

import logging
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, Path

from .config import get_settings
from .resilience import CircuitOpenError
from .schemas import BookInfo, HealthResponse
from .service import (
    BookNotFoundError,
    BookService,
    InvalidIsbnError,
    LookupUnavailableError,
)
from .tracing import setup_tracing

logging.basicConfig(level=logging.INFO)

# Configure Langfuse before the app serves any request.
setup_tracing(get_settings())

app = FastAPI(
    title="ISBN Book Lookup Service",
    version="0.1.0",
    description=(
        "Search book metadata by ISBN. Uses isbnlib first; "
        "if nothing is found, an LLM agent with DuckDuckGo web search takes over."
    ),
)


@lru_cache
def get_service() -> BookService:
    return BookService(get_settings())


@app.get("/health", response_model=HealthResponse, tags=["service"])
async def health() -> HealthResponse:
    return HealthResponse()


@app.get(
    "/api/v1/books/{isbn}",
    response_model=BookInfo,
    tags=["books"],
    summary="Get book metadata by ISBN",
)
async def get_book(
    isbn: str = Path(description="ISBN-10 or ISBN-13, with or without dashes"),
    service: BookService = Depends(get_service),
) -> BookInfo:
    try:
        return await service.find_book(isbn)
    except InvalidIsbnError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LookupUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except CircuitOpenError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc