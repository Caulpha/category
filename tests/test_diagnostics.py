from __future__ import annotations

import re
from pathlib import Path

from category_app import diagnostics

ROOT = Path(__file__).resolve().parents[1] / "category_app"
SILENT_BROAD_EXCEPTION = re.compile(r"except Exception:\s*\n\s*pass\b")


def test_log_path_respects_xdg_state_home(monkeypatch, tmp_path):
    monkeypatch.delenv("CATEGORY_LOG_PATH", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert diagnostics.log_path() == tmp_path / "state" / "category" / "category.log"


def test_report_exception_records_context_and_traceback(monkeypatch, tmp_path):
    log_file = tmp_path / "category.log"
    monkeypatch.setenv("CATEGORY_LOG_PATH", str(log_file))
    diagnostics.reset_for_testing()
    diagnostics.configure_logging()
    try:
        try:
            raise RuntimeError("boom")
        except RuntimeError as exc:
            diagnostics.report_exception("unit.test", exc)
        for handler in diagnostics.logger.handlers:
            handler.flush()
        text = log_file.read_text(encoding="utf-8")
        assert "unit.test: boom" in text
        assert "Traceback" in text
        assert "RuntimeError: boom" in text
    finally:
        diagnostics.reset_for_testing()


def test_category_app_has_no_silent_broad_exception_handlers():
    offenders = [
        str(path.relative_to(ROOT.parent))
        for path in sorted(ROOT.glob("*.py"))
        if SILENT_BROAD_EXCEPTION.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_doctor_report_falls_back_to_utf8_on_legacy_codepage(monkeypatch):
    import io
    import sys

    from category_app import doctor

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp950", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    doctor._write_report("迁移目录")
    stream.flush()
    assert raw.getvalue().decode("utf-8").strip() == "迁移目录"
