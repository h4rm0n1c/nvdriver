from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import _survey_trace_segments as survey  # noqa: E402
import hashlib
import importlib.util
import os
import subprocess
import sys
import tempfile


class EngineLiveSurveyTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("unicorn"), "stock emulator is optional")
    def test_import_does_not_load_segment_map_for_other_modes(self) -> None:
        code = """
from pathlib import Path
read_text = Path.read_text
def guarded(self, *args, **kwargs):
    if self.name == 'original-trace-b3-segment-map.json':
        raise AssertionError('segment map read during import')
    return read_text(self, *args, **kwargs)
Path.read_text = guarded
import check_gpu_engine_live_binary
"""
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(ROOT / "tools")
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                env=environment, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_label_disagreement_is_separated_from_window_attribution(self) -> None:
        segments = [
            {"id": 20, "stage": "Init", "engine": "Pmgr InitLocked (DPAUX pads)",
             "first_line": 48033, "last_line": 48046},
            {"id": 22, "stage": "Init", "engine": "Pmgr InitLocked (I2C port reset)",
             "first_line": 48161, "last_line": 48181},
            {"id": 12, "stage": "PreInit", "engine": "KernelGmmu+368",
             "first_line": 37591, "last_line": 37596},
            {"id": 13, "stage": "PreInit", "engine": "OBJBUS / KernelBus PreInitLocked",
             "first_line": 37597, "last_line": 37609},
            {"id": 34, "stage": "Init", "engine": "KernelGmmu (called during BAR2 setup)",
             "first_line": 107705, "last_line": 107727},
        ]
        windows = {(0x9aad0e, "InitLocked"): (48161, 48181),
                   (0xcc4c31, "PreInitLocked"): (37591, 37609),
                   (0xcc4c31, "InitLocked"): (107705, 107727)}
        pmgr = survey.attribute_trace_segments(segments, "Init", "Pmgr", "InitLocked", windows)
        objmc = survey.attribute_trace_segments(segments, "Init", "OBJMC", "InitLocked", windows,
                                                0x9aad0e)
        bus = survey.attribute_trace_segments(segments, "PreInit", "OBJBUS", "PreInitLocked",
                                              windows, 0xcc4c31)
        bus_init = survey.attribute_trace_segments(segments, "Init", "OBJBUS", "InitLocked",
                                                   windows, 0xcc4c31)
        self.assertEqual(pmgr[0]["attribution"], "label_only")
        self.assertEqual(pmgr[1]["attribution"], "conflict")
        self.assertEqual(objmc[0]["attribution"], "execution_window")
        self.assertTrue(objmc[0]["label_conflict"])
        self.assertEqual(bus[0]["attribution"], "execution_window")
        self.assertEqual(bus_init[0]["attribution"], "execution_window")
        self.assertTrue(bus_init[0]["label_conflict"])
        self.assertEqual([item["id"] for item in survey.comparison_segments(segments, pmgr)], [20])
        self.assertEqual([item["id"] for item in survey.comparison_segments(segments, objmc)], [22])

    def test_not_dispatched_callback_is_not_reported_as_stopped_in(self) -> None:
        result = survey.target_not_dispatched_fields(
            {}, {"slot": "PreInitLocked", "body": 37356}, "Load")
        self.assertNotIn("stopped_in", result)
        self.assertEqual(result["last_callback"], {"slot": "PreInitLocked", "body": 37356})

    def test_worker_transcript_snapshot_survives_selected_path_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "b3-bar0.txt"
            original = b"R 1373a0 0xa\n"
            path.write_bytes(original)
            snapshot, fd, digest = survey.transcript_snapshot(path)
            try:
                path.write_bytes(b"W 1373a0 0xb\n")
                self.assertEqual(digest, hashlib.sha256(original).hexdigest())
                self.assertEqual(Path(f"/proc/self/fd/{fd}").read_bytes(), original)
            finally:
                import os
                os.close(fd)
                snapshot.close()

    def test_combined_segment_is_reported_ambiguous(self) -> None:
        segments = [{"id": 13, "stage": "PreInit (_nv031220rm)",
                    "engine": "OBJBUS / KernelBus PreInitLocked"}]
        matches, ambiguous = survey.select_trace_segments(
            segments, "PreInit", "OBJBUS", "PreInitLocked")
        self.assertEqual(matches, [])
        self.assertEqual([segment["id"] for segment in ambiguous], [13])

    def test_following_engines_envelope_is_reported_ambiguous(self) -> None:
        segments = [{"id": 74, "stage": "PostLoad",
                    "engine": "KernelBus PostLoad and following engines"}]
        matches, ambiguous = survey.select_trace_segments(
            segments, "PostLoad", "KernelBus", "PostLoad")
        self.assertEqual(matches, [])
        self.assertEqual([segment["id"] for segment in ambiguous], [74])

    def test_segment_30_memory_system_exception_remains_usable(self) -> None:
        segments = [{"id": 30, "stage": "Init", "engine": "MemorySystem InitUnlocked / InitLocked"}]
        matches, ambiguous = survey.select_trace_segments(
            segments, "Init", "MemorySystem", "InitLocked")
        self.assertEqual([segment["id"] for segment in matches], [30])
        self.assertEqual(ambiguous, [])

    def test_object_offset_plus_is_not_a_combined_envelope(self) -> None:
        segments = [{"id": 29, "stage": "Init", "engine": "KernelGmmu+368 InitLocked"}]
        matches, ambiguous = survey.select_trace_segments(
            segments, "Init", "KernelGmmu", "InitLocked")
        self.assertEqual([segment["id"] for segment in matches], [29])
        self.assertEqual(ambiguous, [])

    def test_modified_selected_transcript_fails_binding(self) -> None:
        sealed = b"R 1373a0 0xa\n"
        digest = hashlib.sha256(sealed).hexdigest()
        self.assertTrue(survey.transcript_matches_digest(sealed, digest))
        self.assertFalse(survey.transcript_matches_digest(sealed + b"W 1373a0 0xa\n", digest))


if __name__ == "__main__":
    unittest.main()
