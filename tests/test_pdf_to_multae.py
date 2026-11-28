from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pdf_to_multae as pdf  # noqa: E402


def test_heading_detection_is_conservative() -> None:
    assert pdf._heading("1 Introduction") == (2, "1 Introduction")
    assert pdf._heading("4.2 Analysis: The Coupled Mean-Shift Mechanism") == (
        3,
        "4.2 Analysis: The Coupled Mean-Shift Mechanism",
    )
    assert pdf._heading("4 Case Study: Linear Classification") == (
        2,
        "4 Case Study: Linear Classification",
    )
    # Theorem statements and publisher boilerplate must not become headings.
    assert pdf._heading("1 The geometric margin diverges as ∆ℓ ≥ ∆0(1 + α′") is None
    assert pdf._heading("2024 Conference of the North American Chapter of") is None
    assert pdf._heading("2 Further, the label margin grows exponentially: For all") is None


def test_repeated_header_and_author_lines_are_removed() -> None:
    title = "Symmetry Reveals Layerwise Dynamics: How Transformers Perform In-Context Classification"
    author = "Patrick Lutz; Themistoklis Haris; Arjun Chandra"
    page_one = "\n".join(
        [
            "Symmetry Reveals Layerwise Dynamics:",
            "How Transformers Perform In-Context Classification",
            "Patrick Lutz 1",
            "Themistoklis Haris 1",
            "Arjun Chandra 1",
            "Abstract",
            "Transformers can perform in-context classification.",
        ]
    )
    page_two = "\n".join(
        [
            "Symmetry Reveals Layerwise Dynamics for In-Context Classification in Transformers",
            "A second page body sentence that should remain as prose.",
        ]
    )
    repeated = frozenset(pdf._repeated_lines([page_one, page_two]))
    cleaned_one = pdf._clean_page(
        page_one, 1, title, author=author, repeated=repeated
    )
    cleaned_two = pdf._clean_page(
        page_two, 2, title, author=author, repeated=repeated
    )
    joined_one = "\n".join(cleaned_one)
    joined_two = "\n".join(cleaned_two)
    assert "Patrick Lutz" not in joined_one
    assert "Abstract" in joined_one
    assert "Symmetry Reveals Layerwise Dynamics for In-Context" not in joined_two
    assert "second page body" in joined_two


def test_build_document_places_media_token_in_reading_order(tmp_path: Path) -> None:
    image = pdf.ConvertedImage(
        page=2,
        number=1,
        path=tmp_path / "image.png",
        width=800,
        height=600,
        mime="image/png",
    )
    text, media = pdf.build_document(
        Path("paper.pdf"),
        title="A Paper",
        author="Ada Lovelace",
        pages=["First page.", "Second page."],
        images=[image],
    )
    assert text.startswith("# A Paper\n")
    assert "<!-- page" not in text
    assert "第 2 页图" not in text
    assert "**图 1**" in text
    assert pdf.token_for_index(0) in text
    assert len(media) == 1
    assert media[0].role == "diagram"
    assert "w=640" in media[0].meta


def test_front_matter_is_moved_before_the_abstract() -> None:
    page = "\n".join(
        [
            "Abstract",
            "Transformers can perform in-context classification.",
            "Boston University, Departments of Computer Science and",
            "Electrical & Computer Engineering. Correspondence to: Ada",
            "<ada@example.edu>.",
            "Proceedings of the 43rd International Conference.",
            "Body after the footnote block.",
        ]
    )
    text, _ = pdf.build_document(
        Path("paper.pdf"),
        title="A Paper",
        author="Ada Lovelace",
        pages=[page],
        images=[],
    )
    assert "出版与脚注信息" in text
    assert text.index("Boston University") < text.index("## Abstract")
    body = text.split("## Abstract", 1)[1]
    assert "Body after the footnote block." in body
    assert "Boston University" not in body
    assert "Proceedings of the 43rd" not in body
