"""Local loopback Windows desktop UI for Freefall Personal Assistant (ATLAS)."""

from .app import create_app, run_server
from .service import DesktopService

__all__ = ["DesktopService", "create_app", "run_server"]
