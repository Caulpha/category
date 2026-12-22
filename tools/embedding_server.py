#!/usr/bin/env python3
"""Serve a SentenceTransformers model as an OpenAI-compatible embeddings API.

Run this with an interpreter that can import ``sentence_transformers`` and has
the model's dependencies.  It is meant for the case where a local model is
already stored as a Hugging Face / SentenceTransformers directory; the category
application itself does not need torch for such models because it talks to this
process through its existing remote embedding backend.

Example::

    /path/to/ad/venv/bin/python tools/embedding_server.py \
        --model /path/to/Qwen3-Embedding-0.6B --port 8765

Then choose "远程 API（OpenAI 兼容）" in category's semantic-search settings
with API base ``http://127.0.0.1:8765/v1``.  The API key may be left empty.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


class BadInput(ValueError):
    """The request body does not contain a usable embedding input."""


def texts_from_input(value: Any) -> list[str]:
    """Accept the OpenAI ``input`` subset used by the category client."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return list(value)
    raise BadInput("input must be a string or a non-empty list of strings")


def embedding_response(vectors: list[list[float]], model: str) -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": vector}
            for index, vector in enumerate(vectors)
        ],
        "model": model,
        "usage": {"prompt_tokens": 0, "total_tokens": 0},
    }


def make_handler(encode, model_name: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _request_path(self) -> str:
            return urlsplit(self.path).path.rstrip("/") or "/"

        def do_GET(self) -> None:
            path = self._request_path()
            if path == "/health":
                self._json(200, {"status": "ok", "model": model_name})
            elif path == "/v1/models":
                self._json(
                    200,
                    {
                        "object": "list",
                        "data": [{"id": model_name, "object": "model"}],
                    },
                )
            else:
                self._json(404, {"error": {"message": "not found"}})

        def do_POST(self) -> None:
            path = self._request_path()
            if path not in ("/embeddings", "/v1/embeddings"):
                self._json(404, {"error": {"message": "not found"}})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    raise BadInput("request body is empty")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise BadInput("request body must be a JSON object")
                texts = texts_from_input(payload.get("input"))
                vectors = encode(texts)
            except BadInput as exc:
                self._json(
                    400,
                    {"error": {"message": str(exc), "type": "invalid_request_error"}},
                )
                return
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._json(
                    400,
                    {"error": {"message": "invalid JSON", "type": "invalid_request_error"}},
                )
                return
            except Exception as exc:  # keep the server alive on model errors
                print(f"embedding request failed: {exc}", file=sys.stderr, flush=True)
                self._json(500, {"error": {"message": str(exc), "type": "server_error"}})
                return
            self._json(200, embedding_response(vectors, model_name))

        def log_message(self, format: str, *args: object) -> None:
            # Requests can be frequent during a backfill; keep output quiet.
            return

    return Handler


def load_model(path: str, *, device: str, local_files_only: bool):
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise SystemExit(
            "this script needs sentence_transformers in the Python environment "
            "that runs it; use that environment's Python executable"
        ) from exc
    return SentenceTransformer(path, device=device, local_files_only=local_files_only)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="serve a local sentence-transformers model over OpenAI embeddings API"
    )
    parser.add_argument("--model", required=True, help="model directory or Hugging Face model id")
    parser.add_argument("--host", default="127.0.0.1", help="listen address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="listen port (default 8765)")
    parser.add_argument("--device", default="cpu", help="torch device (default cpu)")
    parser.add_argument("--batch-size", type=int, default=32, help="encode batch size (default 32)")
    parser.add_argument(
        "--local-files-only",
        action="store_true",
        help="never access Hugging Face even if the model is a model id",
    )
    args = parser.parse_args(argv)

    model_path = Path(args.model).expanduser()
    is_local = model_path.exists()
    if not is_local and (args.model.startswith((".", "/", "~")) or "\\" in args.model):
        parser.error(f"model path does not exist: {model_path}")

    model = load_model(
        str(model_path) if is_local else args.model,
        device=args.device,
        local_files_only=args.local_files_only or is_local,
    )
    dimension_getter = getattr(model, "get_embedding_dimension", None)
    if dimension_getter is None:
        dimension_getter = model.get_sentence_embedding_dimension
    dimension = dimension_getter()
    lock = threading.Lock()

    def encode(texts: list[str]) -> list[list[float]]:
        with lock:
            vectors = model.encode(
                texts,
                batch_size=max(1, args.batch_size),
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        return [[float(value) for value in vector] for vector in vectors]

    handler = make_handler(encode, model_path.name if is_local else args.model)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(
        f"serving {args.model} on http://{args.host}:{args.port}/v1 "
        f"(dimension={dimension})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
