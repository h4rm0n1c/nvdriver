"""Small shared file digest helper for host-side analysis tools."""
from __future__ import annotations

import hashlib
import mmap
import os
import stat
from pathlib import Path
import tempfile

PINNED_RM_OBJECT_SHA256 = "5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b"


def selected_object_override(environment=None):
    """Return the selected explicit path, expanding only the winning value."""
    environment = os.environ if environment is None else environment
    for variable in ("NV_KERNEL_O_BINARY", "NV_RS_RM_OBJECT"):
        value = environment.get(variable)
        if value:
            try:
                return variable, Path(value).expanduser()
            except (RuntimeError, OSError) as error:
                raise ValueError(
                    f"explicit {variable} object path cannot be expanded: {value}: {error}"
                ) from error
    return None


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
                           environment=None) -> tuple[Path, memoryview, str]:
    """Resolve the stock object and return its verified snapshot.

    A non-empty NV_KERNEL_O_BINARY takes precedence over NV_RS_RM_OBJECT; either
    explicit selection is exclusive and failure stops resolution. With neither
    set, candidates are tried in order until one matches. Every path is opened
    nonblocking and checked with fstat on that descriptor; automatic non-regular
    candidates are skipped, while an explicit non-regular candidate gets a
    named error. Hashing is chunked (1 MiB), and bytes are retained only after a
    matching digest; the same descriptor is rewound and rechecked while building
    the returned read-only mapped snapshot. Consumers must use this snapshot and must not
    reopen the path. Errors include each attempted candidate and its rejection.
    """
    environment = os.environ if environment is None else environment
    override = selected_object_override(environment)
    selected = [override] if override else [(None, path) for path in candidates]
    rejected = []
    for variable, path in selected:
        fd = -1
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            file_stat = os.fstat(fd)
            if not stat.S_ISREG(file_stat.st_mode):
                reason = "not a regular file"
                if variable:
                    raise ValueError(f"explicit {variable} object is unreadable: {path}: {reason}")
                rejected.append(f"{path}: {reason}")
                continue
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                digest_state = hashlib.sha256()
                expected_size = file_stat.st_size
                first_size = 0
                while first_size < expected_size:
                    block = stream.read(min(1 << 20, expected_size - first_size))
                    if not block:
                        raise ValueError("truncated during digest pass")
                    first_size += len(block)
                    digest_state.update(block)
                if stream.read(1):
                    raise ValueError("grew during digest pass")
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
                snapshot = mmap.mmap(-1, expected_size) if expected_size else bytearray()
                view = memoryview(snapshot)
                snapshot_hash = hashlib.sha256()
                offset = 0
                while offset < expected_size:
                    amount = min(1 << 20, expected_size - offset)
                    block = stream.read(amount)
                    if len(block) != amount:
                        raise ValueError("truncated during snapshot pass")
                    view[offset:offset + amount] = block
                    snapshot_hash.update(block)
                    offset += amount
                if stream.read(1):
                    raise ValueError("grew during snapshot pass")
                snapshot_digest = snapshot_hash.hexdigest()
                if snapshot_digest != expected or hashlib.sha256(view).hexdigest() != digest:
                    reason = f"changed while reading verified snapshot (got {snapshot_digest})"
                    if variable:
                        raise ValueError(f"explicit {variable} object {path} {reason}")
                    rejected.append(f"{path}: {reason}")
                    continue
                readonly_view = view.toreadonly()
                view.release()
                return path, readonly_view, snapshot_digest
        except ValueError as error:
            reason = str(error)
            if variable:
                raise ValueError(f"explicit {variable} object {path} {reason}") from error
            rejected.append(f"{path}: {reason}")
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
