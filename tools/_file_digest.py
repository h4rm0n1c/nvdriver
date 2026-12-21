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
    """Resolve the stock object and return its verified snapshot.

    A non-empty NV_KERNEL_O_BINARY takes precedence over NV_RS_RM_OBJECT; either
    explicit selection is exclusive and failure stops resolution. With neither
    set, candidates are tried in order until one matches. Every path is opened
    nonblocking and checked with fstat on that descriptor; automatic non-regular
    candidates are skipped, while an explicit non-regular candidate gets a
    named error. Hashing is chunked (1 MiB), and bytes are retained only after a
    matching digest; the same descriptor is rewound and rechecked while building
    the returned snapshot. Consumers must use these returned bytes and must not
    reopen the path. Errors include each attempted candidate and its rejection.
    """
    environment = os.environ if environment is None else environment
    explicit = []
    for variable in ("NV_KERNEL_O_BINARY", "NV_RS_RM_OBJECT"):
        value = environment.get(variable)
        if value:
            explicit.append((variable, Path(value).expanduser()))
    selected = explicit[:1] if explicit else [(None, path) for path in candidates]
    rejected = []
    for variable, path in selected:
        fd = -1
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                reason = "not a regular file"
                if variable:
                    raise ValueError(f"explicit {variable} object is unreadable: {path}: {reason}")
                rejected.append(f"{path}: {reason}")
                continue
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                digest_state = hashlib.sha256()
                for block in iter(lambda: stream.read(1 << 20), b""):
                    digest_state.update(block)
                digest = digest_state.hexdigest()
                if digest != expected:
                    if variable:
                        reason = (f"SHA-256 mismatch for explicit {variable}: "
                                  f"expected {expected}, got {digest}")
                        raise ValueError(f"{reason} at {path}")
                    reason = f"SHA-256 mismatch (expected {expected}, got {digest})"
                    rejected.append(f"{path}: {reason}")
                    continue
                stream.seek(0)
                chunks = []
                snapshot_hash = hashlib.sha256()
                for block in iter(lambda: stream.read(1 << 20), b""):
                    chunks.append(block)
                    snapshot_hash.update(block)
                snapshot_digest = snapshot_hash.hexdigest()
                if snapshot_digest != expected:
                    reason = f"changed while reading verified snapshot (got {snapshot_digest})"
                    if variable:
                        raise ValueError(f"explicit {variable} object {path} {reason}")
                    rejected.append(f"{path}: {reason}")
                    continue
                return path, b"".join(chunks), snapshot_digest
        except OSError as error:
            rejected.append(f"{path}: {error}")
            if variable:
                state = "missing" if isinstance(error, FileNotFoundError) else "unreadable"
                raise ValueError(f"explicit {variable} object is {state}: {path}: {error}") from error
        finally:
            if fd >= 0:
                os.close(fd)
    detail = "; ".join(rejected) if rejected else "no candidates configured"
    raise FileNotFoundError(f"pinned nv-kernel.o_binary missing; tried candidates: {detail}")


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
