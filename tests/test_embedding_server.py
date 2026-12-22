from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


def _load_server():
    path = Path(__file__).resolve().parent.parent / "tools" / "embedding_server.py"
    spec = spec_from_file_location("category_embedding_server", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_text_input_accepts_openai_embedding_shapes() -> None:
    server = _load_server()
    assert server.texts_from_input("hello") == ["hello"]
    assert server.texts_from_input(["a", "b"]) == ["a", "b"]
    assert server.texts_from_input("") == [""]
    for invalid in ([], [1], {"input": "a"}, None):
        with pytest.raises(server.BadInput):
            server.texts_from_input(invalid)


def test_embedding_response_matches_openai_shape() -> None:
    server = _load_server()
    payload = server.embedding_response([[0.1, 0.2], [0.3, 0.4]], "qwen")
    assert payload["object"] == "list"
    assert payload["model"] == "qwen"
    assert payload["data"] == [
        {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]},
        {"object": "embedding", "index": 1, "embedding": [0.3, 0.4]},
    ]
    assert payload["usage"] == {"prompt_tokens": 0, "total_tokens": 0}
