"""Tests for the read-only Multae preview used by the Tk frontend."""

from __future__ import annotations

from pathlib import Path

import pytest

from category_tk.multae_preview import (
    MultaePreviewError,
    read_multae_media,
    read_multae_preview,
)
from multae import MediaItem, NewPacket, token_for_index, write_multae, write_v1_document


def test_v1_preview_extracts_markdown_and_media_placeholders(tmp_path: Path) -> None:
    path = tmp_path / "book.multae"
    write_v1_document(
        path,
        "# Book\n\n" + token_for_index(0) + "\n\nAfter.\n",
        [MediaItem(data=b"png", mime="image/png", title="cover", role="cover")],
    )

    preview = read_multae_preview(path)

    assert preview.version == 2
    assert "# Book" in preview.text
    assert "After." in preview.text
    assert "［图片 #2］" in preview.text
    assert "\ue000" not in preview.text
    assert preview.media[0].packet_id == 2
    assert preview.media[0].mime == "image/png"
    assert preview.media[0].role == "cover"


def test_v0_preview_converts_legacy_tokens(tmp_path: Path) -> None:
    path = tmp_path / "legacy.multae"
    write_multae(
        path,
        [
            NewPacket(
                data=("# Legacy\n\n" + token_for_index(0) + "\n").encode("utf-8"),
                format="text/markdown",
                role="body",
            ),
            NewPacket(data=b"%PDF", format="application/pdf", role="attachment"),
        ],
    )

    preview = read_multae_preview(path)

    assert preview.version == 1
    assert "# Legacy" in preview.text
    assert "［PDF #2］" in preview.text
    assert "\ue000" not in preview.text


def test_preview_marks_unknown_anchor_as_missing(tmp_path: Path) -> None:
    path = tmp_path / "broken.multae"
    write_v1_document(
        path,
        "# Body\n\n{{multae:99}}\n",
        [],
        allow_empty=True,
    )

    preview = read_multae_preview(path)

    assert "［媒体缺失］" in preview.text
    assert preview.media == ()


def test_preview_rejects_invalid_container(tmp_path: Path) -> None:
    path = tmp_path / "not-multae.multae"
    path.write_bytes(b"not a container")

    with pytest.raises(MultaePreviewError):
        read_multae_preview(path)


def test_open_multae_enters_read_only_mode(tmp_path: Path) -> None:
    from category_tk import app as tk_app

    path = tmp_path / "book.multae"
    write_v1_document(
        path,
        "# Book\n\n" + token_for_index(0) + "\n",
        [MediaItem(data=b"png", mime="image/png", title="cover", role="cover")],
    )

    class Text:
        state = "normal"
        value = ""

        def configure(self, *, state: str) -> None:
            self.state = state

        def delete(self, *_args) -> None:
            self.value = ""

        def insert(self, _index: str, value: str) -> None:
            self.value = value

        def edit_modified(self, _value: bool) -> None:
            pass

        def edit_reset(self) -> None:
            pass

    class Tabs:
        selected = 0

        def select(self, index: int) -> None:
            self.selected = index

    app = object.__new__(tk_app.TkApp)
    app.text = Text()
    app.editor_tabs = Tabs()
    app.path_label = type("Label", (), {"configure": lambda self, **kw: None})()
    app.multae_preview = None
    app.dirty = True
    app.current_path = None
    app.current_file_id = None
    app._lookup_file_id = lambda _path: 7
    app._update_title = lambda: None
    app._refresh_current_tags = lambda: None
    app._refresh_relations = lambda: None
    app._refresh_preview = lambda: None
    app._set_status = lambda message, error=False: setattr(app, "status", message)

    app._open_multae(path)

    assert app.multae_preview is not None
    assert app.text.state == "disabled"
    assert app.text.value.startswith("# Book")
    assert app.editor_tabs.selected == 1
    assert app.dirty is False
    assert app.current_file_id == 7
    assert "只读预览" in app.status
    assert app.save() is False
    assert "不能保存" in app.status



def test_read_multae_media_returns_packet_bytes(tmp_path: Path) -> None:
    path = tmp_path / "book.multae"
    write_v1_document(
        path,
        "# Book\n\n" + token_for_index(0) + "\n",
        [MediaItem(data=b"image-bytes", mime="image/png", title="cover", role="cover")],
    )

    assert read_multae_media(path, 2) == b"image-bytes"

    with pytest.raises(MultaePreviewError):
        read_multae_media(path, 99)
