"""Explicit teardown for embedded WebKit views.

GTK/PyGObject signal handlers frequently close over the widget that installed
them.  Those references can keep a detached page (and its WebView) alive even
after Gtk dropped it from the window, which in turn keeps a
WebKitWebProcess running.  Pages call :func:`cleanup_widget_tree` before they
discard child widgets; WebView owners expose ``cleanup_webviews()`` for the
views they hold outside the visible widget tree (for example a pending
preview).
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("WebKit", "6.0")
from gi.repository import WebKit  # noqa: E402

from . import diagnostics  # noqa: E402


def dispose_webview(view: Any) -> None:
    """Detach and dispose one WebView, keeping explicitly shared views alive.

    A WebView that still has a parent must be unparented before
    ``run_dispose()``; disposing a parented widget makes GTK complain and can
    leave the WebKit process attached.  The operation is idempotent because a
    page and its owner hook may both reach the same view.
    """

    if view is None:
        return
    if getattr(view, "_category_keep_webview", False):
        return
    if getattr(view, "_category_webview_disposed", False):
        return
    try:
        setattr(view, "_category_webview_disposed", True)
    except Exception as exc:
        diagnostics.report_exception("dispose_webview.mark", exc, level="debug")
    try:
        get_parent = getattr(view, "get_parent", None)
        if callable(get_parent) and get_parent() is not None:
            view.unparent()
    except Exception as exc:
        diagnostics.report_exception("dispose_webview.unparent", exc, level="warning")
    try:
        run_dispose = getattr(view, "run_dispose", None)
        if callable(run_dispose):
            run_dispose()
    except Exception as exc:
        diagnostics.report_exception("dispose_webview.dispose", exc, level="warning")


def cleanup_widget_tree(root: Any) -> None:
    """Invoke owner hooks and dispose WebViews in a widget subtree.

    Children are snapshotted before hooks run so a hook that unparents a view
    cannot disrupt the traversal.  Hooks use the optional
    ``cleanup_webviews()`` protocol and are invoked top-down; a second,
    generic pass catches any WebView the hooks did not release.
    """

    if root is None:
        return
    nodes: list[Any] = []
    stack = [root]
    while stack:
        widget = stack.pop()
        nodes.append(widget)
        try:
            get_first_child = getattr(widget, "get_first_child", None)
            child = get_first_child() if callable(get_first_child) else None
            while child is not None:
                stack.append(child)
                get_next_sibling = getattr(child, "get_next_sibling", None)
                child = get_next_sibling() if callable(get_next_sibling) else None
        except Exception as exc:
            diagnostics.report_exception("cleanup_widget_tree.walk", exc, level="warning")
    for widget in nodes:
        hook = getattr(widget, "cleanup_webviews", None)
        if not callable(hook):
            continue
        try:
            hook()
        except Exception as exc:
            diagnostics.report_exception(
                f"cleanup_widget_tree.{type(widget).__name__}.cleanup_webviews",
                exc,
                level="warning",
            )
    for widget in nodes:
        if isinstance(widget, WebKit.WebView):
            dispose_webview(widget)
