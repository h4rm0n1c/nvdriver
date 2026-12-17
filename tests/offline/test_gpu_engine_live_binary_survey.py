from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import _survey_trace_segments as survey  # noqa: E402
import hashlib


class EngineLiveSurveyTests(unittest.TestCase):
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
