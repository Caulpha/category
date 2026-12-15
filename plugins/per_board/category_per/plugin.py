"""Category plugin entry point for the full per planner."""

from __future__ import annotations

from .runtime import shutdown_server


def activate(context) -> None:
    """Register per's page; the embedded server is created lazily on open."""

    def build_page(page_context):
        from .ui import build_page as build

        return build(page_context)

    context.register_page("board", "per", build_page, on_close=None)


def deactivate() -> None:
    shutdown_server()


__all__ = ["activate", "deactivate"]
