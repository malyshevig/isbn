"""Langfuse observability setup.

Langfuse reads its configuration from environment variables, so we export the
settings there before any traced call happens. Tracing is best-effort: it is
enabled only when both a public and a secret key are configured; otherwise the
Langfuse client disables itself and the service runs unaffected.
"""

import logging
import os

from .config import Settings

logger = logging.getLogger(__name__)


def setup_tracing(settings: Settings) -> None:
    """Configure Langfuse from settings (no-op without API keys)."""
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        os.environ["LANGFUSE_HOST"] = settings.langfuse_host
        os.environ["LANGFUSE_PUBLIC_KEY"] = settings.langfuse_public_key
        os.environ["LANGFUSE_SECRET_KEY"] = settings.langfuse_secret_key
        os.environ.pop("LANGFUSE_TRACING_ENABLED", None)
        logger.info("Langfuse tracing enabled (host=%s)", settings.langfuse_host)
    else:
        # The Langfuse SDK only disables itself when the key variables are
        # unset; empty values (e.g. "LANGFUSE_PUBLIC_KEY=" in an env_file)
        # would initialize the client with empty credentials and every span
        # export would fail with 401 Unauthorized.
        os.environ.pop("LANGFUSE_PUBLIC_KEY", None)
        os.environ.pop("LANGFUSE_SECRET_KEY", None)
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
        logger.info("Langfuse tracing disabled (no API keys configured)")