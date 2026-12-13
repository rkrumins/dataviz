"""``python -m backend.ai_service`` — run the AI service.

Listens on ``AI_SERVICE_PORT`` (8093). Behind the web tier, which is its only
caller in a deployment: set ``AI_INTERNAL_TOKEN`` on both (required with
``ENV=production``).
"""
from __future__ import annotations

import logging
import os

import uvicorn

from backend.app.common import activity_context

from .app import create_app
from .config import get_config


class _RequestId(logging.Filter):
    """Each log line names the request it belongs to (the web tier's X-Request-ID), or "-"."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = activity_context.current().correlation_id or "-"
        return True


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(_RequestId())
    os.environ.setdefault("SYNODIC_ROLE", "ai")
    config = get_config()
    uvicorn.run(create_app(), host=os.getenv("AI_SERVICE_HOST", "0.0.0.0"), port=config.port,
                proxy_headers=False, log_level=os.getenv("LOG_LEVEL", "info").lower(),
                timeout_keep_alive=75)


if __name__ == "__main__":
    main()
