"""Small shared file digest helper for host-side analysis tools."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
import tempfile

PINNED_RM_OBJECT_SHA256 = "5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b"


def stock_object_candidates(environment=None) -> list[Path]:
    environment = os.environ if environment is None else environment
    candidates = []
    if environment.get("NV_RS_KERNEL_SRC"):
        candidates.append(Path(environment["NV_RS_KERNEL_SRC"]).expanduser()
                          / "nvidia/nv-kernel.o_binary")
    if environment.get("NV_RS_ANALYSIS_ROOT"):
        candidates.append(Path(environment["NV_RS_ANALYSIS_ROOT"]).expanduser()
                          / "extracted/kernel/nvidia/nv-kernel.o_binary")
    candidates.extend([
        Path.home() / "nvidia-driver/analysis-580.178.04/extracted/kernel/nvidia/nv-kernel.o_binary",
        Path("/usr/src/nvidia-580.178.04/nvidia/nv-kernel.o_binary"),
        Path("/usr/src/nvidia-srv-580.178.04/nvidia/nv-kernel.o_binary"),
    ])
    return candidates


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def pinned_object_snapshot(candidates: list[Path], expected: str,
                           environment=None) -> tuple[Path, bytes, str]:
    """Resolve one pinned stock object and return the exact verified bytes consumed."""
    environment = os.environ if environment is None else environment
    explicit = []
    for variable in ("NV_KERNEL_O_BINARY", "NV_RS_RM_OBJECT"):
        value = environment.get(variable)
        if value:
            explicit.append((variable, Path(value).expanduser()))
    selected = explicit[:1] if explicit else [(None, path) for path in candidates]
    first_error = None
    for variable, path in selected:
        try:
            if variable:
                data = path.read_bytes()
            else:
                # Avoid blocking on FIFOs/devices while retaining regular-file fallback.
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        continue
                    with os.fdopen(fd, "rb") as stream:
                        fd = -1
                        data = stream.read()
                finally:
                    if fd >= 0:
                        os.close(fd)
        except OSError as error:
            first_error = first_error or error
            if variable:
                raise ValueError(f"explicit {variable} object is unreadable: {error}") from error
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest == expected:
            return path, data, digest
        if variable:
            raise ValueError(f"SHA-256 mismatch for explicit {variable} object {path}: "
                             f"expected {expected}, got {digest}")
    if first_error is not None:
        raise FileNotFoundError(f"pinned nv-kernel.o_binary missing; candidate unreadable: {first_error}")
    raise FileNotFoundError("pinned nv-kernel.o_binary missing from all automatic candidates")


def private_object_copy(data: bytes):
    """Materialize verified bytes for path-only tools such as nm."""
    stream = tempfile.NamedTemporaryFile(prefix="nv-rs-object-", suffix=".o_binary",
                                         delete=False)
    path = Path(stream.name)
    try:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), 0o400)
        stream.close()
    except BaseException:
        try:
            stream.close()
        finally:
            path.unlink(missing_ok=True)
        raise
    return path
