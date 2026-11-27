"""Background proxy generation for large .multae videos.

The proxy code is independent of the viewer widget except for the narrow set of
attributes documented on :class:`ProxyMixin`.  Keeping it out of multae_view.py
makes the save/editor/viewer paths easier to follow and test.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
import threading
from pathlib import Path

from gi.repository import GLib

_PROXY_MIN_BYTES = 64 * 1024 * 1024
_PROXY_HEIGHT = 720
_PROXY_FPS = 30
_PROXY_READ_CHUNK = 256 * 1024
_PROXY_CACHE_DIR = Path(
    os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
) / "category" / "multae-proxies"


class ProxyMixin:
    """Proxy helpers mixed into MultaeView; all state lives on the view."""

    # -- large video proxy -------------------------------------------
    @staticmethod
    def _proxy_key(path: Path, packet) -> str:
        # The packet offset changes whenever the surrounding text changes.
        # Cache identity must survive a save, so use the content checksum and
        # length instead of the wire offset.
        digest = hashlib.sha1()
        digest.update(str(path.resolve()).encode("utf-8", "surrogateescape"))
        digest.update(f":{packet.crc32}:{packet.length}".encode())
        return digest.hexdigest()

    @staticmethod
    def _proxy_legacy_key(path: Path, packet) -> str:
        digest = hashlib.sha1()
        digest.update(str(path.resolve()).encode("utf-8", "surrogateescape"))
        digest.update(f":{packet.offset}:{packet.length}:{packet.crc32}".encode())
        return digest.hexdigest()

    @staticmethod
    def _proxy_cache_path(key: str) -> Path:
        return _PROXY_CACHE_DIR / f"{key}-{_PROXY_HEIGHT}p{_PROXY_FPS}.mp4"

    def _proxy_cached(self, item: _PoolItem) -> Path | None:
        if not item.proxy_key:
            return None
        path = self._proxy_cache_path(item.proxy_key)
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            pass
        if not item.proxy_legacy_key:
            return None
        legacy = self._proxy_cache_path(item.proxy_legacy_key)
        try:
            if not legacy.is_file() or legacy.stat().st_size <= 0:
                return None
        except OSError:
            return None
        try:
            os.link(legacy, path)
            return path
        except OSError:
            # A read-only or cross-device cache can still be used in place.
            return legacy

    def _schedule_proxy_jobs(self) -> None:
        if self._destroyed:
            return
        for item in list(self._pool.values()):
            if (
                item.kind != "video"
                or not item.is_lazy
                or item.size < _PROXY_MIN_BYTES
                or item.proxy_path is not None
                or item.media_id in self._proxy_jobs
            ):
                continue
            cached = self._proxy_cached(item)
            if cached is not None:
                item.proxy_path = cached
                continue
            self._start_proxy_job(item)

    def _start_proxy_job(self, item: _PoolItem) -> None:
        if shutil.which("ffmpeg") is None:
            return
        try:
            _PROXY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        if not item.proxy_key:
            return
        final = self._proxy_cache_path(item.proxy_key)
        temp = final.with_name(
            f".{final.name}.{os.getpid()}-{secrets.token_hex(4)}.part"
        )
        self._proxy_jobs[item.media_id] = None  # type: ignore[assignment]
        self._set_proxy_indicator(True)
        thread = threading.Thread(
            target=self._generate_proxy,
            args=(item, final, temp),
            daemon=True,
        )
        thread.start()

    @staticmethod
    def _proxy_command(output: Path, *, hardware: bool) -> list[str]:
        base = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
        ]
        if hardware:
            base += [
                "-c:v",
                "hevc_cuvid",
                "-resize",
                f"1280x{_PROXY_HEIGHT}",
                "-i",
                "pipe:0",
                "-vf",
                f"fps={_PROXY_FPS},format=yuv420p",
                "-c:v",
                "h264_nvenc",
                "-preset",
                "p1",
                "-b:v",
                "3M",
                "-g",
                "60",
            ]
        else:
            base += [
                "-i",
                "pipe:0",
                "-vf",
                f"fps={_PROXY_FPS},scale=-2:{_PROXY_HEIGHT}:flags=lanczos,format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-g",
                "60",
            ]
        base += [
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(output),
        ]
        return base

    def _run_proxy(self, item: _PoolItem, output: Path, *, hardware: bool) -> bool:
        source = item.source
        if self._destroyed or source is None or source.fd < 0:
            return False
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            proc = subprocess.Popen(
                self._proxy_command(output, hardware=hardware),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError:
            return False
        self._proxy_jobs[item.media_id] = proc

        def feed() -> None:
            position = 0
            try:
                while position < source.length:
                    chunk = source.read(
                        position, min(_PROXY_READ_CHUNK, source.length - position)
                    )
                    if not chunk or proc.stdin is None:
                        break
                    proc.stdin.write(chunk)
                    position += len(chunk)
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        code = proc.wait()
        feeder.join(timeout=2)
        if self._destroyed or code != 0:
            try:
                output.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        return True

    def _generate_proxy(self, item: _PoolItem, final: Path, temp: Path) -> None:
        ok = self._run_proxy(item, temp, hardware=True)
        if not ok and not self._destroyed:
            ok = self._run_proxy(item, temp, hardware=False)
        if ok:
            try:
                os.replace(temp, final)
            except OSError:
                ok = False
        if not ok:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        GLib.idle_add(self._proxy_finished, item.media_id, final if ok else None)

    def _proxy_finished(self, media_id: int, path: Path | None) -> bool:
        self._proxy_jobs.pop(media_id, None)
        item = self._pool.get(media_id)
        if item is None:
            self._set_proxy_indicator(bool(self._proxy_jobs))
            return False
        if path is not None and not self._destroyed:
            item.proxy_path = path
            self._body_cache.reset()
            self._set_status("已启用 720p 流畅预览")
            self._refresh_all_previews()
        elif not self._destroyed:
            self._body_cache.reset()
            self._refresh_all_previews()
            self._set_status("无法生成流畅预览，继续使用原视频")
        self._set_proxy_indicator(bool(self._proxy_jobs))
        return False

    def _set_proxy_indicator(self, active: bool) -> None:
        if self._proxy_label is not None:
            self._proxy_label.set_visible(active)
            self._proxy_label.set_text("流畅预览生成中…" if active else "")
        if self._proxy_spinner is not None:
            if active:
                self._proxy_spinner.start()
            else:
                self._proxy_spinner.stop()
            self._proxy_spinner.set_visible(active)
