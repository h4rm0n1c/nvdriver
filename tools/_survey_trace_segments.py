"""Dependency-free helpers for check_gpu_engine_live_binary.py's trace comparison.

Kept separate so the offline tests can import them without unicorn or the stock object.
"""
import hashlib
import os
import tempfile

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


def attribute_trace_segments(segments, stage, class_name, slot, windows, class_id=None,
                             class_names=None):
    """Classify candidate segments by execution window and label evidence."""
    window_key = (class_id, slot) if class_id is not None else (class_name, slot)
    window = windows.get(window_key)
    candidates = []
    for segment in segments:
        label_match = (stage and class_name and slot
                       and segment.get("stage", "").lower().startswith(stage.lower())
                       and slot.lower() in segment.get("engine", "").lower()
                       and class_name.lower() in segment.get("engine", "").lower())
        first, last = segment["first_line"], segment["last_line"]
        window_overlap = window and first <= window[1] and window[0] <= last
        if not label_match and not window_overlap:
            continue
        window_match = bool(window_overlap and first >= window[0] and last <= window[1])
        other_windows = [key for key, span in windows.items()
                         if key != window_key
                         and first <= span[1] and span[0] <= last]
        item = {"segment": segment["id"], "label": segment.get("engine", ""),
                "attribution": "execution_window" if window_match else
                               "conflict" if window_overlap or other_windows else "label_only",
                "label_matches_callback": bool(label_match)}
        if (window_overlap and not label_match) or other_windows:
            item["label_conflict"] = True
            if other_windows:
                item["other_execution_windows"] = [
                    {"class": (class_names or {}).get(key[0], key[0]),
                     "slot": key[1], "lines": list(windows[key])}
                    for key in other_windows]
        if label_match and window_overlap and not window_match:
            item["attribution"] = "conflict"
            item["label_conflict"] = True
        candidates.append(item)
    return candidates


def target_not_dispatched_fields(result, last_callback, target_slot):
    """Keep the last returned callback distinct from a callback interrupted in flight."""
    result["stopped"] = "target callback was not dispatched in the three stock passes"
    if last_callback is not None and last_callback["slot"] != target_slot:
        result["last_callback"] = last_callback
    return result


def comparison_segments(segments, attributions):
    """Exclude disputed ranges from callback-specific trace comparisons."""
    allowed = {item["segment"] for item in attributions
               if item["attribution"] != "conflict"}
    return [segment for segment in segments if segment["id"] in allowed]


def transcript_snapshot(path):
    """Copy selected input once and return a read-only inherited fd plus its identity."""
    source = path.read_bytes()
    snapshot = tempfile.TemporaryFile()
    snapshot.write(source)
    snapshot.flush()
    snapshot.seek(0)
    fd = os.open(f"/proc/self/fd/{snapshot.fileno()}", os.O_RDONLY)
    return snapshot, fd, hashlib.sha256(source).hexdigest()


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
