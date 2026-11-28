"""Document-level state for one ``.multae`` editing session.

The view owns GTK widgets and the media pool.  This model only tracks what the
file currently is versus what was last committed to disk, so save/load logic
can be exercised without constructing a WebKit view.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class MultaeSession:
    file_id: int | None = None
    body_format: str = "text/markdown"
    saved_text: str = ""
    saved_pool_sig: tuple = field(default_factory=tuple)
    loaded_mtime_ns: int | None = None
    dirty: bool = False
    error_text: str = ""

    def mark_saved(
        self,
        text: str,
        pool_sig: tuple,
        mtime_ns: int | None,
    ) -> None:
        """Record the bytes that are now on disk."""

        self.saved_text = text
        self.saved_pool_sig = tuple(pool_sig)
        self.loaded_mtime_ns = mtime_ns
        self.dirty = False
        self.error_text = ""

    def refresh_dirty(self, text: str, pool_sig: tuple) -> bool:
        """Recompute ``dirty`` from the editor's current content."""

        self.dirty = text != self.saved_text or tuple(pool_sig) != self.saved_pool_sig
        return self.dirty

    def set_error(self, text: str) -> None:
        self.error_text = text

    def clear_error(self) -> None:
        self.error_text = ""
