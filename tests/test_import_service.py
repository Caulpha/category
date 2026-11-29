from __future__ import annotations

from pathlib import Path

import pytest

from category_app import import_service


def _pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.7\nfixture\n")
    return path


def test_pdf_templates_and_output_name() -> None:
    assert import_service.template_for("paper").include_images is True
    assert import_service.template_for("general").include_images is False
    assert import_service.default_output_name("A Paper.pdf") == "A Paper.multae"
    with pytest.raises(import_service.ImportServiceError):
        import_service.template_for("markdown")


def test_is_pdf_checks_header(tmp_path: Path) -> None:
    good = _pdf(tmp_path / "paper.pdf")
    bad = tmp_path / "not.pdf"
    bad.write_text("plain text")
    assert import_service.is_pdf(good) is True
    assert import_service.is_pdf(bad) is False
    assert import_service.is_pdf(tmp_path / "missing.pdf") is False


def test_import_pdf_converts_registers_and_cleans_temp(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "paper.pdf")
    root = tmp_path / "file"
    captured: dict[str, object] = {}

    def converter(pdf: Path, output: Path, **kwargs):
        captured["pdf"] = pdf
        captured["kwargs"] = kwargs
        output.write_text("converted", encoding="utf-8")
        return {
            "title": "A Paper",
            "pages": 3,
            "images": 2,
            "chars": 120,
            "packets": 4,
        }

    def register(**kwargs):
        captured["register"] = kwargs
        return 7

    result = import_service.import_pdf(
        source,
        template="paper",
        tag_names=["ml", "ml", " "],
        managed_root=root,
        converter=converter,
        register=register,
    )

    assert result.output == (root / "paper.multae").resolve()
    assert result.output.read_text() == "converted"
    assert result.file_id == 7
    assert result.title == "A Paper"
    assert result.images == 2
    assert captured["kwargs"]["include_images"] is True
    assert captured["register"]["rel_path"] == "paper.multae"
    assert captured["register"]["tag_names"] == ("ml",)
    assert list(root.glob("*.importing.multae")) == []


def test_general_template_can_be_overridden(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "note.pdf")
    root = tmp_path / "file"
    seen: dict[str, object] = {}

    def converter(pdf: Path, output: Path, **kwargs):
        seen.update(kwargs)
        output.write_text("x", encoding="utf-8")
        return {}

    import_service.import_pdf(
        source,
        template="general",
        include_images=True,
        managed_root=root,
        converter=converter,
        register=lambda **kwargs: 1,
    )
    assert seen["include_images"] is True


def test_existing_output_is_rejected_without_conversion(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "paper.pdf")
    root = tmp_path / "file"
    root.mkdir()
    (root / "paper.multae").write_text("keep me", encoding="utf-8")
    called: list[bool] = []

    with pytest.raises(import_service.ImportServiceError, match="已存在"):
        import_service.import_pdf(
            source,
            managed_root=root,
            converter=lambda *a, **k: called.append(True),
            register=lambda **kwargs: 1,
        )
    assert called == []
    assert (root / "paper.multae").read_text() == "keep me"


def test_conversion_failure_removes_partial_output(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "paper.pdf")
    root = tmp_path / "file"

    def converter(pdf: Path, output: Path, **kwargs):
        output.write_text("partial", encoding="utf-8")
        raise RuntimeError("没有提取到文字；扫描版 PDF 请先 OCR")

    with pytest.raises(import_service.ImportServiceError, match="OCR"):
        import_service.import_pdf(
            source,
            managed_root=root,
            converter=converter,
            register=lambda **kwargs: 1,
        )
    assert list(root.glob("*.multae")) == []


def test_registration_failure_removes_final_output(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "paper.pdf")
    root = tmp_path / "file"

    def converter(pdf: Path, output: Path, **kwargs):
        output.write_text("converted", encoding="utf-8")
        return {}

    with pytest.raises(import_service.ImportServiceError, match="登记失败"):
        import_service.import_pdf(
            source,
            managed_root=root,
            converter=converter,
            register=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("登记失败")),
        )
    assert list(root.glob("*.multae")) == []


def test_output_name_cannot_escape_managed_root(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "paper.pdf")
    with pytest.raises(import_service.ImportServiceError, match="路径"):
        import_service.import_pdf(
            source,
            output_name="../escape.multae",
            managed_root=tmp_path / "file",
            converter=lambda *a, **k: None,
            register=lambda **kwargs: 1,
        )
