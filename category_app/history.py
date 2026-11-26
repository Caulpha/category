"""文件历史快照与未保存草稿。

历史只存在于应用私有目录，不创建、提交或修改用户的 git 仓库。
快照内容按 SHA-256 去重，元数据按文件保存；当前磁盘文件不计入历史版本。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any
from threading import RLock

MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024
# A hardlink is the normal snapshot mechanism.  If the history and target
# directories live on different filesystems, only small files are copied;
# copying a multi-gigabyte container on every save would be worse than a
# missing optional snapshot.
MAX_FILE_SNAPSHOT_COPY_BYTES = 64 * 1024 * 1024
_SECONDS_PER_DAY = 24 * 60 * 60


def history_root() -> Path:
    override = os.environ.get("CATEGORY_HISTORY_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category" / "history"


def _file_key(path: Path | str) -> str:
    resolved = str(Path(path).expanduser().resolve(strict=False))
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mkdir_private(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _atomic_write(path: Path, data: bytes) -> None:
    _mkdir_private(path.parent)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_entry(entry: dict[str, Any], now: float, max_versions: int, max_days: int) -> bool:
    """返回是否保留该条历史；索引 0 始终保留。"""
    saved_at = float(entry.get("saved_at", 0))
    age = now - saved_at
    return age <= max_days * _SECONDS_PER_DAY


def _prune_entries(
    entries: list[dict[str, Any]], max_versions: int, max_days: int, now: float
) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if index == 0 or (
            index < max_versions and _read_entry(entry, now, max_versions, max_days)
        ):
            kept.append(entry)
    return kept


class HistoryStore:
    """应用私有快照库；所有方法线程内串行。"""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser() if root else history_root()
        self.files = self.root / "files"
        self.blobs = self.root / "blobs"
        self.multae = self.root / "multae"
        self.drafts_dir = self.root / "drafts"
        self._lock = RLock()

    # -- 路径/元数据 -------------------------------------------------
    def _manifest_path(self, path: Path | str) -> Path:
        return self.files / _file_key(path) / "manifest.json"

    def _blob_path(self, digest: str) -> Path:
        return self.blobs / digest[:2] / (digest + ".z")

    def _read_manifest_file(
        self, manifest_path: Path, fallback_path: Path | str | None = None
    ) -> dict[str, Any]:
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            fallback = str(Path(fallback_path).expanduser().resolve(strict=False)) if fallback_path else ""
            return {"path": fallback, "entries": []}
        if not isinstance(raw, dict):
            return {"path": str(fallback_path or ""), "entries": []}
        entries = raw.get("entries")
        if not isinstance(entries, list):
            entries = []
        clean: list[dict[str, Any]] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            digest = item.get("hash")
            if not isinstance(digest, str) or len(digest) != 64:
                continue
            try:
                saved_at = float(item.get("saved_at", 0))
            except (TypeError, ValueError):
                continue
            size = item.get("size")
            if not isinstance(size, int) or size < 0:
                size = 0
            clean.append({"hash": digest, "saved_at": saved_at, "size": size})
        clean.sort(key=lambda e: e["saved_at"], reverse=True)
        return {"path": str(raw.get("path") or fallback_path or ""), "entries": clean}

    def _load_manifest(self, path: Path | str) -> dict[str, Any]:
        return self._read_manifest_file(self._manifest_path(path), path)

    def _save_manifest(self, path: Path | str, manifest: dict[str, Any]) -> None:
        data = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        _atomic_write(self._manifest_path(path), data.encode("utf-8"))

    # -- 快照 ---------------------------------------------------------
    def snapshot(
        self,
        path: Path | str,
        content: bytes | str,
        *,
        now: float | None = None,
        max_versions: int = 10,
        max_days: int = 7,
    ) -> bool:
        """保存一次保存前的旧内容；相同内容不重复创建。"""
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return False
        digest = _sha256(raw)
        if not self._blob_path(digest).exists():
            _atomic_write(self._blob_path(digest), zlib.compress(raw, 6))
        with self._lock:
            manifest = self._load_manifest(path)
            entries: list[dict[str, Any]] = manifest["entries"]
            if entries and entries[0]["hash"] == digest:
                return False
            stamp = time.time() if now is None else float(now)
            entries.insert(0, {"hash": digest, "saved_at": stamp, "size": len(raw)})
            manifest["entries"] = _prune_entries(
                entries, max(1, int(max_versions)), max(1, int(max_days)), stamp
            )
            self._save_manifest(path, manifest)
            return True

    # -- .multae 文件快照 -------------------------------------------
    # Text snapshots live as compressed blobs.  A .multae can contain
    # hundreds of megabytes of media, so its history is a hardlink to the
    # previous inode: the save itself is atomic and replaces the inode, so
    # the link remains a byte-exact copy while costing almost no disk space.
    # The snapshot is intentionally optional if the filesystem cannot link
    # across devices; callers can still save atomically.
    def _multae_dir(self, path: Path | str) -> Path:
        return self.root / "multae" / _file_key(path)

    def _multae_manifest_path(self, path: Path | str) -> Path:
        return self._multae_dir(path) / "manifest.json"

    def _read_multae_manifest(
        self, manifest_path: Path, fallback_path: Path | str | None = None
    ) -> dict[str, Any]:
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            fallback = (
                str(Path(fallback_path).expanduser().resolve(strict=False))
                if fallback_path
                else ""
            )
            return {"path": fallback, "entries": []}
        if not isinstance(raw, dict):
            return {"path": str(fallback_path or ""), "entries": []}
        entries = raw.get("entries")
        if not isinstance(entries, list):
            entries = []
        clean: list[dict[str, Any]] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name or Path(name).name != name:
                continue
            try:
                saved_at = float(item.get("saved_at", 0))
            except (TypeError, ValueError):
                continue
            size = item.get("size")
            if not isinstance(size, int) or size < 0:
                size = 0
            entry = {"name": name, "saved_at": saved_at, "size": size}
            inode = item.get("inode")
            device = item.get("device")
            if isinstance(inode, int) and isinstance(device, int):
                entry["inode"] = inode
                entry["device"] = device
            clean.append(entry)
        clean.sort(key=lambda e: e["saved_at"], reverse=True)
        return {"path": str(raw.get("path") or fallback_path or ""), "entries": clean}

    def _load_multae_manifest(self, path: Path | str) -> dict[str, Any]:
        return self._read_multae_manifest(self._multae_manifest_path(path), path)

    def _save_multae_manifest(self, path: Path | str, manifest: dict[str, Any]) -> None:
        data = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        _atomic_write(self._multae_manifest_path(path), data.encode("utf-8"))

    def snapshot_file(
        self,
        path: Path | str,
        *,
        now: float | None = None,
        max_versions: int = 3,
        max_days: int = 7,
    ) -> bool:
        """保存一次文件快照；优先硬链接，跨文件系统时仅复制小文件。"""
        source = Path(path).expanduser().resolve(strict=False)
        try:
            stat = source.stat()
        except OSError:
            return False
        if not source.is_file() or stat.st_size <= 0:
            return False
        with self._lock:
            manifest = self._load_multae_manifest(source)
            entries: list[dict[str, Any]] = manifest["entries"]
            # The same inode means the file has not been replaced since the
            # last snapshot; do not create a duplicate hardlink.
            for entry in entries:
                if (
                    entry.get("inode") == stat.st_ino
                    and entry.get("device") == stat.st_dev
                ):
                    return False
            directory = self._multae_dir(source)
            _mkdir_private(directory)
            stamp = time.time() if now is None else float(now)
            stamp_ns = int(stamp * 1_000_000_000)
            base = f"{stamp_ns}-{stat.st_size}.multae"
            name = base
            counter = 1
            while (directory / name).exists():
                name = f"{stamp_ns}-{stat.st_size}-{counter}.multae"
                counter += 1
            destination = directory / name
            try:
                os.link(source, destination)
            except OSError as link_error:
                if stat.st_size > MAX_FILE_SNAPSHOT_COPY_BYTES:
                    raise OSError(
                        "历史目录与文件不在同一文件系统，"
                        "且文件过大，无法创建快照"
                    ) from link_error
                try:
                    shutil.copy2(source, destination)
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
            try:
                entries.insert(
                    0,
                    {
                        "name": name,
                        "saved_at": stamp,
                        "size": stat.st_size,
                        "inode": stat.st_ino,
                        "device": stat.st_dev,
                    },
                )
                kept = _prune_entries(
                    entries,
                    max(1, int(max_versions)),
                    max(1, int(max_days)),
                    stamp,
                )
                manifest["entries"] = kept
                self._save_multae_manifest(source, manifest)
                kept_names = {entry["name"] for entry in kept}
                for entry in entries:
                    if entry["name"] not in kept_names:
                        (directory / entry["name"]).unlink(missing_ok=True)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
            return True

    def file_versions(self, path: Path | str) -> list[dict[str, Any]]:
        """返回仍然存在的 .multae 快照，最新在前。"""
        with self._lock:
            manifest = self._load_multae_manifest(path)
            directory = self._multae_dir(path)
            found: list[dict[str, Any]] = []
            for entry in manifest["entries"]:
                if (directory / entry["name"]).is_file():
                    found.append(dict(entry))
            return found

    def file_snapshot_path(self, path: Path | str, name: str) -> Path:
        """返回指定快照路径；名称必须是 manifest 中的 basename。"""
        if not name or Path(name).name != name:
            raise ValueError("历史快照名称非法")
        with self._lock:
            manifest = self._load_multae_manifest(path)
            if not any(entry["name"] == name for entry in manifest["entries"]):
                raise FileNotFoundError("历史快照不存在")
            candidate = self._multae_dir(path) / name
            if not candidate.is_file():
                raise FileNotFoundError("历史快照文件已被删除")
            return candidate

    def prune_files(
        self,
        path: Path | str,
        *,
        max_versions: int,
        max_days: int,
        now: float | None = None,
    ) -> int:
        stamp = time.time() if now is None else float(now)
        with self._lock:
            manifest = self._load_multae_manifest(path)
            before = manifest["entries"]
            kept = _prune_entries(
                list(before),
                max(1, int(max_versions)),
                max(1, int(max_days)),
                stamp,
            )
            kept_names = {entry["name"] for entry in kept}
            removed = 0
            for entry in before:
                if entry["name"] not in kept_names:
                    (self._multae_dir(path) / entry["name"]).unlink(missing_ok=True)
                    removed += 1
            if removed:
                manifest["entries"] = kept
                self._save_multae_manifest(path, manifest)
            return removed

    def prune_multae_all(self, *, max_versions: int, max_days: int, now: float | None = None) -> int:
        removed = 0
        if not self.multae.exists():
            return 0
        for manifest_path in list(self.multae.glob("*/manifest.json")):
            manifest = self._read_multae_manifest(manifest_path)
            original = str(manifest.get("path") or "")
            if not original:
                continue
            removed += self.prune_files(
                original,
                max_versions=max_versions,
                max_days=max_days,
                now=now,
            )
        return removed

    def clear_files(self, path: Path | str | None = None) -> None:
        with self._lock:
            if path is not None:
                shutil.rmtree(self._multae_dir(path), ignore_errors=True)
            elif self.multae.exists():
                shutil.rmtree(self.multae, ignore_errors=True)

    def versions(self, path: Path | str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._load_manifest(path)["entries"])

    def read(self, path: Path | str, digest: str) -> bytes:
        blob = self._blob_path(digest)
        raw = zlib.decompress(blob.read_bytes())
        if _sha256(raw) != digest:
            raise ValueError("历史快照已损坏")
        return raw

    # -- 清理 ---------------------------------------------------------
    def prune(
        self,
        path: Path | str,
        *,
        max_versions: int,
        max_days: int,
        now: float | None = None,
    ) -> int:
        stamp = time.time() if now is None else float(now)
        with self._lock:
            manifest = self._load_manifest(path)
            before = len(manifest["entries"])
            manifest["entries"] = _prune_entries(
                manifest["entries"], max(1, int(max_versions)), max(1, int(max_days)), stamp
            )
            removed = before - len(manifest["entries"])
            if removed:
                self._save_manifest(path, manifest)
            return removed

    def prune_all(
        self,
        *,
        max_versions: int,
        max_days: int,
        now: float | None = None,
    ) -> int:
        removed = 0
        if not self.files.exists():
            return 0
        for manifest_path in list(self.files.glob("*/manifest.json")):
            manifest = self._read_manifest_file(manifest_path)
            original = str(manifest.get("path") or "")
            if not original:
                continue
            removed += self.prune(
                original,
                max_versions=max_versions,
                max_days=max_days,
                now=now,
            )
        self.gc()
        return removed

    def clear(self, path: Path | str | None = None) -> None:
        with self._lock:
            if path is not None:
                manifest_path = self._manifest_path(path)
                manifest_path.parent.joinpath("manifest.json").unlink(missing_ok=True)
                self.clear_files(path)
            else:
                if self.files.exists():
                    for manifest_path in list(self.files.glob("*/manifest.json")):
                        manifest_path.unlink(missing_ok=True)
                self.clear_files()
            self.gc()

    def gc(self) -> int:
        """删除所有 manifest 未引用到的 blob。"""
        with self._lock:
            referenced: set[str] = set()
            if self.files.exists():
                for manifest_path in self.files.glob("*/manifest.json"):
                    manifest = self._read_manifest_file(manifest_path)
                    for entry in manifest["entries"]:
                        referenced.add(entry["hash"])
            removed = 0
            if not self.blobs.exists():
                return 0
            for blob in self.blobs.glob("*/*.z"):
                if blob.stem not in referenced:
                    try:
                        blob.unlink()
                        removed += 1
                    except OSError:
                        pass
            return removed

    # -- 草稿 ---------------------------------------------------------
    def _draft_paths(self, path: Path | str) -> tuple[Path, Path]:
        key = _file_key(path)
        return self.drafts_dir / key / "content.z", self.drafts_dir / key / "meta.json"

    def save_draft(
        self,
        path: Path | str,
        content: bytes | str,
        *,
        now: float | None = None,
    ) -> None:
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        content_path, meta_path = self._draft_paths(path)
        _atomic_write(content_path, zlib.compress(raw, 6))
        meta = {
            "path": str(Path(path).expanduser().resolve(strict=False)),
            "saved_at": time.time() if now is None else float(now),
            "size": len(raw),
        }
        _atomic_write(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    def load_draft(self, path: Path | str) -> tuple[bytes, dict[str, Any]] | None:
        content_path, meta_path = self._draft_paths(path)
        try:
            raw = zlib.decompress(content_path.read_bytes())
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, zlib.error):
            return None
        if not isinstance(meta, dict):
            return None
        return raw, meta

    def clear_draft(self, path: Path | str) -> None:
        content_path, meta_path = self._draft_paths(path)
        content_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

    def drafts(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if not self.drafts_dir.exists():
            return found
        for meta_path in self.drafts_dir.glob("*/meta.json"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(meta, dict):
                found.append(meta)
        return found
