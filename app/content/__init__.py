"""Runtime content loading (local directory or S3)."""

from .loader import Bundle, load_content

__all__ = ["Bundle", "load_content"]
