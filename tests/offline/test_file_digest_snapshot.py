import hashlib
import os
import sys
import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import _file_digest as fd  # noqa: E402


class FileDigestSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def candidate(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def wrap_stream(self, mutate):
        real_fdopen = fd.os.fdopen
        seek_count = [0]
        self.seek_count = seek_count

        class Stream:
            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                self.raw.__enter__()
                return self

            def __exit__(self, *args):
                return self.raw.__exit__(*args)

            def read(self, size=-1):
                return mutate(self.raw, size)

            def seek(self, *args):
                seek_count[0] += 1
                return self.raw.seek(*args)

        return mock.patch.object(fd.os, "fdopen", lambda number, mode: Stream(real_fdopen(number, mode)))

    def test_growth_after_pass_one_rejects_and_falls_through(self):
        initial = b"pinned data"
        grow = self.candidate("grow.o", initial)
        good = self.candidate("good.o", initial)
        changed = False

        def mutate(raw, size):
            nonlocal changed
            block = raw.read(size)
            if not changed and raw.tell() == len(initial):
                with grow.open("ab") as writer:
                    writer.write(b"extra")
                changed = True
            return block

        with self.wrap_stream(mutate):
            path, snapshot, _ = fd.pinned_object_snapshot([grow, good], hashlib.sha256(initial).hexdigest(), {})
        self.assertEqual(path, good)
        self.assertEqual(snapshot, initial)
        self.assertEqual(self.seek_count[0], 1, "growing first candidate entered retain pass")

    def test_growth_during_pass_two_is_rejected(self):
        data = b"pinned data"
        path = self.candidate("grow-second.o", data)
        stage = 0
        appended = False

        def mutate(raw, size):
            nonlocal stage, appended
            if stage == 1 and raw.tell() == len(data) and not appended:
                with path.open("ab") as writer:
                    writer.write(b"extra")
                appended = True
            return raw.read(size)

        class StagedStream:
            pass

        real_fdopen = fd.os.fdopen
        class Wrapper:
            def __init__(self, raw): self.raw = raw
            def __enter__(self): self.raw.__enter__(); return self
            def __exit__(self, *args): return self.raw.__exit__(*args)
            def seek(self, *args):
                nonlocal stage
                stage = 1
                return self.raw.seek(*args)
            def read(self, size=-1): return mutate(self.raw, size)
        with mock.patch.object(fd.os, "fdopen", lambda number, mode: Wrapper(real_fdopen(number, mode))):
            with self.assertRaisesRegex(FileNotFoundError, "grew during snapshot pass"):
                fd.pinned_object_snapshot([path], hashlib.sha256(data).hexdigest(), {})

    def test_truncation_after_pass_one_is_rejected(self):
        data = b"pinned data"
        path = self.candidate("short.o", data)
        real_fdopen = fd.os.fdopen
        class Wrapper:
            def __init__(self, raw): self.raw = raw
            def __enter__(self): self.raw.__enter__(); return self
            def __exit__(self, *args): return self.raw.__exit__(*args)
            def seek(self, *args):
                result = self.raw.seek(*args)
                path.write_bytes(b"x")
                return result
            def read(self, size=-1): return self.raw.read(size)
        with mock.patch.object(fd.os, "fdopen", lambda number, mode: Wrapper(real_fdopen(number, mode))):
            with self.assertRaisesRegex(FileNotFoundError, "truncated during snapshot pass"):
                fd.pinned_object_snapshot([path], hashlib.sha256(data).hexdigest(), {})

    def test_data_beyond_expected_digest_length_is_rejected(self):
        path = self.candidate("long.o", b"longer than expected")
        with self.assertRaisesRegex(FileNotFoundError, "SHA-256 mismatch"):
            fd.pinned_object_snapshot([path], hashlib.sha256(b"short").hexdigest(), {})

    def test_read_only_snapshot_is_hashable_and_writable_to_private_copy(self):
        data = b"snapshot for path-only consumer"
        path = self.candidate("bytes-like.o", data)
        selected, snapshot, digest = fd.pinned_object_snapshot(
            [path], hashlib.sha256(data).hexdigest(), {})
        self.assertIsInstance(snapshot, memoryview)
        self.assertTrue(snapshot.readonly)
        self.assertEqual(hashlib.sha256(snapshot).hexdigest(), digest)
        private = fd.private_object_copy(snapshot)
        try:
            self.assertEqual(private.read_bytes(), data)
        finally:
            private.unlink()

    def test_final_hash_catches_snapshot_buffer_tampering(self):
        data = b"pinned data"
        path = self.candidate("tamper.o", data)
        real_hash = fd.hashlib.sha256
        calls = 0
        buffer = None
        def hash_factory(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 3 and buffer is not None:
                buffer[0] ^= 1
            return real_hash(*args, **kwargs)
        def allocate(*_args):
            nonlocal buffer
            buffer = bytearray(len(data))
            return buffer
        expected = real_hash(data).hexdigest()
        with mock.patch.object(fd.mmap, "mmap", side_effect=allocate), \
             mock.patch.object(fd.hashlib, "sha256", side_effect=hash_factory):
            with self.assertRaisesRegex(FileNotFoundError, "changed while reading verified snapshot"):
                fd.pinned_object_snapshot([path], expected, {})

    def test_override_expansion_only_touches_selected_value(self):
        data = b"override"
        path = self.candidate("valid.o", data)
        selected = {"NV_KERNEL_O_BINARY": str(path), "NV_RS_RM_OBJECT": "~nosuchuser/x"}
        result = fd.pinned_object_snapshot([], hashlib.sha256(data).hexdigest(), selected)
        self.assertEqual(result[0], path)
        with self.assertRaisesRegex(ValueError, "NV_KERNEL_O_BINARY"):
            fd.pinned_object_snapshot([], hashlib.sha256(data).hexdigest(),
                                      {"NV_KERNEL_O_BINARY": "~nosuchuser/x"})

    def test_named_bad_selected_override_through_consumers(self):
        import first_open_coverage
        import rmapi_binary_emulator
        environment = {"NV_KERNEL_O_BINARY": "~nosuchuser/x"}
        with mock.patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(RuntimeError, "NV_KERNEL_O_BINARY"):
                rmapi_binary_emulator._resolve_original()
            with self.assertRaisesRegex(SystemExit, "NV_KERNEL_O_BINARY"):
                first_open_coverage.stock_object_snapshot()

    def test_imports_do_not_open_automatic_stock_object_without_unicorn(self):
        candidate = self.candidate("stock.o", b"valid automatic object")
        script = r'''import builtins, os, sys
from pathlib import Path
valid=Path(sys.argv[1]).resolve(); opened=[]
real_open=builtins.open; real_os_open=os.open
def guard(path):
 try: match=Path(path).resolve()==valid
 except (TypeError,OSError): match=False
 if match: opened.append(str(path)); raise AssertionError("stock bytes opened during import")
def safe_open(path,*a,**k): guard(path); return real_open(path,*a,**k)
def safe_os_open(path,*a,**k): guard(path); return real_os_open(path,*a,**k)
builtins.open=safe_open; os.open=safe_os_open
class BlockUnicorn:
 def find_spec(self,name,*args):
  if name=="unicorn" or name.startswith("unicorn."): raise ImportError("unicorn unavailable")
sys.meta_path.insert(0,BlockUnicorn())
import _file_digest as digest
digest.stock_object_candidates=lambda:[valid]
if sys.argv[2]=="rbe": import rmapi_binary_emulator
else: import check_rmapi_binary
assert not opened, opened
'''
        for module in ("rbe", "check"):
            env = dict(os.environ, PYTHONPATH=str(ROOT / "tools"),
                       NV_KERNEL_O_BINARY="", NV_RS_RM_OBJECT="")
            result = subprocess.run([sys.executable, "-c", script, str(candidate), module],
                                    env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
