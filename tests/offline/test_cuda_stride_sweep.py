"""tools/cuda_stride_sweep.c against a fake libcuda that runs its kernels on the CPU.

No GPU and no CUDA toolkit: the tool and tests/offline/cuda_stride_sweep_fake.c are compiled
with the host C compiler.
"""
import csv
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
MIB = 1 << 20


class StrideSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.tool = cls.dir / "cuda-stride-sweep"
        cls.fake = cls.dir / "libcuda-fake.so"
        subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", str(ROOT / "tools/cuda_stride_sweep.c"),
                        "-ldl", "-lm", "-o", str(cls.tool)], check=True)
        subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-shared", "-fPIC",
                        str(Path(__file__).with_name("cuda_stride_sweep_fake.c")), "-o", str(cls.fake)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_tool(self, *args, env=None, fake=True):
        command = [str(self.tool), *args]
        if fake:
            command += ["--libcuda", str(self.fake)]
        return subprocess.run(command, capture_output=True, text=True, timeout=300,
                              env=dict(os.environ, **(env or {})))

    @staticmethod
    def parse(text):
        header = {}
        rows = []
        lines = [line for line in text.splitlines() if line]
        for line in lines:
            if line.startswith("# "):
                for item in line[2:].split():
                    if "=" in item:
                        key, value = item.split("=", 1)
                        header[key] = value
        data = [line for line in lines if not line.startswith("#")]
        rows = list(csv.DictReader(data))
        return header, rows

    def test_default_matrix(self):
        done = self.run_tool("--print-matrix", fake=False)
        self.assertEqual(done.returncode, 0)
        rows = list(csv.DictReader(done.stdout.splitlines()))
        self.assertEqual(len(rows), 139)
        spans = sorted({int(row["span_bytes"]) for row in rows})
        strides = sorted({int(row["stride_bytes"]) for row in rows})
        self.assertEqual(spans, [MIB << i for i in range(11)])
        self.assertEqual(strides, [256 << i for i in range(14)])
        self.assertIn(4096, strides)
        self.assertIn(131072, strides)
        for row in rows:
            span, stride, slots = (int(row[k]) for k in ("span_bytes", "stride_bytes", "slots"))
            self.assertEqual(slots * stride, span)
            self.assertGreaterEqual(slots, 16)          # no degenerate pair
            self.assertEqual(int(row["distinct_addresses"]), slots)
            # The working set is not the span: the words read are slots, the regions follow.
            self.assertEqual(int(row["pages_4k"]), slots if stride >= 4096 else span // 4096)
            self.assertEqual(int(row["pages_128k"]), slots if stride >= 131072 else max(1, span // 131072))
        # The four points of the GM107 big-page report are in the matrix too.
        pairs = {(int(row["span_bytes"]), int(row["stride_bytes"])) for row in rows}
        for point in ((64 * MIB, 4096), (64 * MIB, 131072), (1024 * MIB, 4096), (1024 * MIB, 131072)):
            self.assertIn(point, pairs)

    def test_invalid_arguments(self):
        for args in (["--max-span", "3M"], ["--min-stride", "2"], ["--reps", "0"], ["--bogus"],
                     ["--min-span", "64M", "--max-span", "1M"], ["--label", "a,b"],
                     ["--min-span", "1M", "--max-span", "1M", "--min-stride", "1M"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_tool(*args, fake=False).returncode, 2)

    def test_small_sweep_end_to_end(self):
        log = self.dir / "launches.log"
        log.unlink(missing_ok=True)
        done = self.run_tool("--max-span", "64M", "--loads", "65536", "--label", "fake-run",
                             env={"FAKE_LOG": str(log)})
        self.assertEqual(done.returncode, 0, done.stderr)
        header, rows = self.parse(done.stdout)
        self.assertEqual(header["label"], "fake-run")
        self.assertEqual(header["compute_capability"], "5.0")
        self.assertEqual(header["attribute_clock_rate_khz"], "1084500")
        self.assertEqual(header["attribute_memory_clock_rate_khz"], "2700000")
        self.assertEqual(header["complete"], "1")
        self.assertIn("sm_mhz_before", header)
        self.assertIn("sm_mhz_after", header)
        legacy = [row for row in rows if row["section"] == "legacy"]
        sweep = [row for row in rows if row["section"] == "sweep"]
        # 1 GiB is above --max-span, so only the 64 MiB legacy span runs: 2 strides x 3 reps.
        self.assertEqual(len(legacy), 6)
        for row in legacy:
            self.assertEqual(int(row["span_bytes"]), 64 * MIB)
            self.assertEqual(int(row["loads_per_launch"]), int(row["slots"]))   # every slot once
            self.assertEqual(int(row["launches"]), 64)
        pairs = {(int(row["span_bytes"]), int(row["stride_bytes"])) for row in sweep}
        expected = {(MIB << i, 256 << j) for i in range(7) for j in range(14) if (MIB << i) // (256 << j) >= 16}
        self.assertEqual(pairs, expected)
        for pair in pairs:
            self.assertEqual(sum(1 for row in sweep
                                 if (int(row["span_bytes"]), int(row["stride_bytes"])) == pair), 3)
        for row in sweep:
            slots, loads = int(row["slots"]), int(row["loads_per_launch"])
            self.assertEqual(loads, max(65536, slots))
            self.assertEqual(loads % slots, 0)                                   # whole passes over the slots
            self.assertTrue(1 <= int(row["launches"]) <= 64)
            self.assertGreater(float(row["mreads_per_s"]), 0)
            self.assertAlmostEqual(float(row["mreads_per_s"]),
                                   loads / float(row["seconds_per_launch"]) / 1e6, delta=float(row["mreads_per_s"]) * 1e-3)
        # The kernel got the report's access pattern: mask = slots - 1, stride in words.
        launches = {tuple(int(x) for x in line.split()) for line in log.read_text().splitlines()}
        self.assertIn((16384, 16383, 1024), launches)      # legacy 64 MiB at 4 KiB: 16384 slots, once each
        self.assertIn((512, 511, 32768), launches)         # legacy 64 MiB at 128 KiB
        self.assertIn((65536, 4095, 64), launches)         # sweep 1 MiB at 256 B
        # Human summary on stderr.
        self.assertIn("summary of the sweep: median Mreads/s", done.stderr)
        self.assertIn("summary of the legacy points", done.stderr)
        # No line of the summary can be taken for a CSV row when stdout and stderr share a log.
        for line in done.stderr.splitlines():
            self.assertFalse(line.startswith(("sweep,", "legacy,", "section,", "# ")), line)

    def test_one_allocation_and_one_context_serve_the_whole_sweep(self):
        done = self.run_tool("--max-span", "16M", "--loads", "65536", "--no-legacy")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.count("sweep allocation span=16777216"), 1)
        self.assertNotIn("legacy allocation", done.stdout)
        # The fake refuses a second context and reports leaks at destroy, so exit 0 means one
        # context, every allocation freed and the module unloaded.

    def test_checksum_mismatch_is_an_error(self):
        # Word 0 is read by every pair: flip one bit of it after the fill.
        done = self.run_tool("--max-span", "4M", "--loads", "65536", "--no-legacy", env={"FAKE_CORRUPT_WORD": "0"})
        self.assertEqual(done.returncode, 1)
        self.assertIn("read checksum", done.stderr)
        header, _ = self.parse(done.stdout)
        self.assertEqual(header["complete"], "0")

    def test_ptx_is_retargeted_per_device(self):
        for cc in ("5.0", "5.2", "6.1", "7.0", "8.6"):
            with self.subTest(cc=cc):
                done = self.run_tool("--max-span", "1M", "--loads", "65536", "--no-legacy", env={"FAKE_CC": cc})
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_span_shrinks_when_the_allocation_does_not_fit(self):
        done = self.run_tool("--max-span", "64M", "--loads", "65536", "--no-legacy",
                             env={"FAKE_FREE_BYTES": str(20 * MIB)})
        self.assertEqual(done.returncode, 0, done.stderr)
        _, rows = self.parse(done.stdout)
        self.assertEqual(max(int(row["span_bytes"]) for row in rows), 16 * MIB)
        self.assertIn("largest span halved", done.stdout)

    def test_time_budget_stops_cleanly_with_valid_rows(self):
        done = self.run_tool("--max-span", "64M", "--loads", "1048576", "--no-legacy", "--max-seconds", "0.05")
        self.assertEqual(done.returncode, 3)
        header, rows = self.parse(done.stdout)
        self.assertEqual(header["complete"], "0")
        self.assertIn("stopped by --max-seconds", done.stderr)
        for row in rows:
            self.assertEqual(row["section"], "sweep")


if __name__ == "__main__":
    unittest.main()
