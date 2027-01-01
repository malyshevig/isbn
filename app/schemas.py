"""API data models."""

from typing import Literal

from pydantic import BaseModel, Field


class BookInfo(BaseModel):
    """Book metadata returned by the service."""

    isbn: str = Field(description="Canonical ISBN-13")
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    publisher: str | None = None
    year: int | None = None
    description: str | None = None
    cover_url: str | None = None
    language: str | None = None
    source: Literal["isbnlib", "llm"] = Field(
        description="Where the data came from: isbnlib or the LLM fallback"
    )


class HealthResponse(BaseModel):
    status: str = "ok"