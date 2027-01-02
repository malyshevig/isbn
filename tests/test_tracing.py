"""Tests for Langfuse tracing setup."""

import os

import pytest

from app.config import Settings
from app.tracing import setup_tracing

LANGFUSE_VARS = (
    "LANGFUSE_HOST",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_TRACING_ENABLED",
)


@pytest.fixture(autouse=True)
def clean_langfuse_env(monkeypatch):
    for var in LANGFUSE_VARS:
        monkeypatch.delenv(var, raising=False)


def test_tracing_disabled_without_keys(monkeypatch):
    # Empty values (e.g. "LANGFUSE_PUBLIC_KEY=" in an env_file) must not
    # leave the SDK client initialized with empty credentials: it would
    # fail every span export with 401 Unauthorized.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    setup_tracing(Settings())
    assert "LANGFUSE_PUBLIC_KEY" not in os.environ
    assert "LANGFUSE_SECRET_KEY" not in os.environ
    assert os.environ["LANGFUSE_TRACING_ENABLED"] == "false"


def test_tracing_enabled_with_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
    settings = Settings(
        langfuse_host="http://langfuse:3000",
        langfuse_public_key="pk-test",
        langfuse_secret_key="sk-test",
    )
    setup_tracing(settings)
    assert os.environ["LANGFUSE_HOST"] == "http://langfuse:3000"
    assert os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-test"
    assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-test"
    assert "LANGFUSE_TRACING_ENABLED" not in os.environ