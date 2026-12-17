"""Dependency-free helpers for check_gpu_engine_live_binary.py's trace comparison.

Kept separate so the offline tests can import them without unicorn or the stock object.
"""
import hashlib

COMBINED_SEGMENT_MARKS = ("/", ",")
# Labels that name one callback but say the envelope runs on into others, e.g. segment 74
# "KernelBus PostLoad and following engines" in map_trace_segments.py.
COMBINED_SEGMENT_PHRASES = ("and following", "and other")


def _is_combined(engine):
    lowered = engine.lower()
    return (any(mark in engine for mark in COMBINED_SEGMENT_MARKS)
            or " + " in engine
            or any(phrase in lowered for phrase in COMBINED_SEGMENT_PHRASES))


def _usable_combined(segment, class_name, slot):
    # Segment 30 is a combined MemorySystem InitUnlocked/InitLocked envelope that the survey
    # compares against after removing the separately recorded next-callback boundary.
    return segment["id"] == 30 and class_name == "MemorySystem" and slot == "InitLocked"


def transcript_matches_digest(data, expected):
    return hashlib.sha256(data).hexdigest() == expected


def select_trace_segments(segments, stage, class_name, slot):
    """Split class-and-stage matches into single-callback segments and ambiguous combined ones."""
    matches = [segment for segment in segments
               if stage and class_name
               and segment.get("stage", "").lower().startswith(stage.lower())
               and slot.lower() in segment.get("engine", "").lower()
               and class_name.lower() in segment.get("engine", "").lower()]
    combined = [segment for segment in matches if _is_combined(segment.get("engine", ""))]
    ambiguous = [segment for segment in combined
                 if not _usable_combined(segment, class_name, slot)]
    single = [segment for segment in matches if segment not in ambiguous]
    return single, ambiguous
