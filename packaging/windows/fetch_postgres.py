"""Fetch the PostgreSQL runtime bundled with the Windows Tk build.

The EDB binary archive contains a full ``pgsql`` tree.  We keep only the
runtime pieces needed by initdb/postgres/pg_ctl/pg_dump/pg_restore: ``bin``,
``lib``, ``share`` and the license files.  The result is written to
``pgsql/`` at the repository root, which ``category_tk.spec`` collects into
the one-folder distribution.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "17.5-1"
URL = (
    "https://get.enterprisedb.com/postgresql/"
    f"postgresql-{VERSION}-windows-x64-binaries.zip"
)
SHA256 = "795196df1b2855fd0c7fb52629c6cc16acaa85819912e732bd4c46863e77eb30"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT / "pgsql"
KEEP_PREFIXES = (
    "pgsql/bin/",
    "pgsql/lib/",
    "pgsql/share/",
    "pgsql/COPYRIGHT",
    "pgsql/LICENSE",
)
VC_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")


def _download(url: str, destination: Path) -> None:
    print(f"downloading {url}", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, destination.open("wb") as handle:
        shutil.copyfileobj(response, handle, length=1024 * 1024)
    digest = hashlib.sha256()
    with destination.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != SHA256:
        raise SystemExit(
            f"sha256 mismatch: expected {SHA256}, got {actual}\n"
            f"delete {destination} and retry"
        )


def _vc_runtime_dirs(extra: Path | None) -> list[Path]:
    directories: list[Path] = []
    if extra is not None:
        directories.append(extra.expanduser())
    configured = os.environ.get("CATEGORY_VC_RUNTIME_DIR", "")
    directories.extend(
        Path(item).expanduser() for item in configured.split(os.pathsep) if item.strip()
    )
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    directories.append(system_root / "System32")
    return directories


def _copy_vc_runtime(output: Path, extra: Path | None = None) -> None:
    """Ship the VC++ runtime next to postgres.exe.

    EDB's archive does not contain msvcp140.dll, so a clean Windows machine
    cannot start initdb without the Visual C++ Redistributable.  Copy the
    runtime into ``pgsql/bin`` so the app remains self-contained.
    """
    missing: list[str] = []
    sources = _vc_runtime_dirs(extra)
    destination = output / "bin"
    destination.mkdir(parents=True, exist_ok=True)
    for name in VC_DLLS:
        target = destination / name
        if target.is_file():
            continue
        source = next((directory / name for directory in sources if (directory / name).is_file()), None)
        if source is None:
            missing.append(name)
            continue
        shutil.copy2(source, target)
        print(f"copied {name} from {source.parent}")
    if missing:
        raise SystemExit(
            "missing Visual C++ runtime: " + ", ".join(missing) + "\n"
            "Install the Microsoft Visual C++ 2015-2022 Redistributable (x64), "
            "or pass --vc-runtime-dir, or set CATEGORY_VC_RUNTIME_DIR."
        )


def _extract(archive: Path, output: Path) -> None:
    staging = output.with_name(output.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            if not member.filename.startswith(KEEP_PREFIXES):
                continue
            relative = Path(member.filename).relative_to("pgsql")
            target = staging / relative
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)
    if output.exists():
        shutil.rmtree(output)
    staging.rename(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--archive", type=Path, help="use an already downloaded archive")
    parser.add_argument(
        "--vc-runtime-dir",
        type=Path,
        help="directory containing vcruntime140.dll/msvcp140.dll (default: System32)",
    )
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if (output / "bin" / "initdb.exe").is_file():
        _copy_vc_runtime(output, args.vc_runtime_dir)
        print(f"already present: {output}")
        return 0
    if args.archive:
        archive = args.archive.resolve()
        if not archive.is_file():
            raise SystemExit(f"archive not found: {archive}")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != SHA256:
            raise SystemExit(f"sha256 mismatch for {archive}: {digest}")
        _extract(archive, output)
    else:
        with tempfile.TemporaryDirectory(prefix="category-pg-") as temporary:
            archive = Path(temporary) / "postgresql.zip"
            _download(URL, archive)
            _extract(archive, output)
    _copy_vc_runtime(output, args.vc_runtime_dir)
    size = sum(path.stat().st_size for path in output.rglob("*") if path.is_file())
    print(f"wrote {output} ({size / 1024 / 1024:.1f} MiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
