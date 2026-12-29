"""Local loopback Windows desktop UI for ATLAS Personal Assistant."""

from .app import create_app, run_server
from .service import DesktopService

__all__ = ["DesktopService", "create_app", "run_server"]
