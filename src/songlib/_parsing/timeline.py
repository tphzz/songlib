"""Tempo-map, time-signature, and bar:beat timeline math for Studio One songs (L2R)."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from .._core.models import SongKeySignature, SongMeterEvent, SongTempoEvent
from .._core.xml_codec import by_xid, walk


def _safe_float(raw: str | None, default: float = 0.0) -> float:
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except ValueError:
        return default


def _safe_int(raw: str | None, default: int = 0) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
        return int(val) if math.isfinite(val) else default
    except (ValueError, OverflowError):
        return default


def parse_tempo_events(song_root: ET.Element) -> tuple[SongTempoEvent, ...]:
    """Extract sorted tempo-map segments from ``Song/song.xml``."""
    events: list[SongTempoEvent] = []
    for elem in walk(song_root, "TempoMapSegment"):
        start = _safe_float(elem.attrib.get("start"), 0.0)
        sec_per_beat = _safe_float(elem.attrib.get("tempo"), 0.5)
        if sec_per_beat <= 0.0:
            sec_per_beat = 0.5
        curve = _safe_int(elem.attrib.get("curveType"), 0)
        events.append(SongTempoEvent(start_beat=start, sec_per_beat=sec_per_beat, curve_type=curve))
    if not events:
        tempo_attr = song_root.attrib.get("tempo")
        bpm = _safe_float(tempo_attr, 120.0)
        sec_per_beat = (60.0 / bpm) if bpm > 0 else 0.5
        events.append(SongTempoEvent(start_beat=0.0, sec_per_beat=sec_per_beat, curve_type=0))
    events.sort(key=lambda e: e.start_beat)
    return tuple(events)


def parse_meter_events(song_root: ET.Element) -> tuple[SongMeterEvent, ...]:
    """Extract sorted time-signature segments from ``Song/song.xml``."""
    events: list[SongMeterEvent] = []
    for elem in walk(song_root, "TimeSignatureMapSegment"):
        start = _safe_float(elem.attrib.get("start"), 0.0)
        num = max(1, _safe_int(elem.attrib.get("numerator"), 4))
        den = max(1, _safe_int(elem.attrib.get("denominator"), 4))
        events.append(SongMeterEvent(start_beat=start, numerator=num, denominator=den))
    if not events:
        events.append(SongMeterEvent(start_beat=0.0, numerator=4, denominator=4))
    events.sort(key=lambda e: e.start_beat)
    return tuple(events)


def parse_key_signatures(song_root: ET.Element) -> tuple[SongKeySignature, ...]:
    """Extract sorted key-signature markers from ``Song/song.xml``."""
    items: list[SongKeySignature] = []
    ks_map = None
    for elem in walk(song_root):
        candidate = by_xid(elem, "keySignatureMap")
        if candidate is not None:
            ks_map = candidate
            break
    if ks_map is None:
        return ()
    for child in ks_map:
        start = _safe_float(child.attrib.get("start"), 0.0)
        root = _safe_int(child.attrib.get("root"), 0)
        scale = child.attrib.get("scale", "")
        items.append(SongKeySignature(start_beat=start, root=root, scale=scale))
    items.sort(key=lambda k: k.start_beat)
    return tuple(items)


class SongTimeline:
    """Piecewise tempo and time-signature converter between beats, seconds, and bars."""

    def __init__(
        self,
        tempo_events: tuple[SongTempoEvent, ...],
        meter_events: tuple[SongMeterEvent, ...],
    ) -> None:
        self._tempos = tempo_events or (SongTempoEvent(start_beat=0.0, sec_per_beat=0.5),)
        self._meters = meter_events or (SongMeterEvent(start_beat=0.0, numerator=4, denominator=4),)

    @property
    def initial_bpm(self) -> float:
        return self._tempos[0].bpm

    def beats_to_seconds(self, beat: float) -> float:
        """Integrate the tempo map from beat 0.0 to *beat*, supporting linear ramps."""
        target = float(beat)
        if target <= 0.0:
            return target * self._tempos[0].sec_per_beat
        elapsed = 0.0
        cur_beat = 0.0
        for idx, seg in enumerate(self._tempos):
            nxt_beat = self._tempos[idx + 1].start_beat if idx + 1 < len(self._tempos) else float("inf")
            seg_start = max(cur_beat, seg.start_beat)
            if target <= seg_start:
                break
            seg_end = min(target, nxt_beat)
            span = seg_end - seg_start
            if span <= 0.0:
                continue
            if seg.is_ramp and idx + 1 < len(self._tempos) and nxt_beat > seg.start_beat:
                next_spb = self._tempos[idx + 1].sec_per_beat
                total_seg = nxt_beat - seg.start_beat
                t0 = (seg_start - seg.start_beat) / total_seg
                t1 = (seg_end - seg.start_beat) / total_seg
                spb0 = seg.sec_per_beat + (next_spb - seg.sec_per_beat) * t0
                spb1 = seg.sec_per_beat + (next_spb - seg.sec_per_beat) * t1
                elapsed += span * 0.5 * (spb0 + spb1)
            else:
                elapsed += span * seg.sec_per_beat
            cur_beat = seg_end
            if cur_beat >= target:
                break
        return round(elapsed, 6)

    def seconds_to_beats(self, seconds: float) -> float:
        """Invert :meth:`beats_to_seconds` via piecewise-segment inversion / bisection."""
        target = float(seconds)
        if target <= 0.0:
            spb = self._tempos[0].sec_per_beat
            return target / spb if spb > 0 else 0.0
        lo = 0.0
        hi = max(1.0, target / max(1e-6, min(e.sec_per_beat for e in self._tempos)))
        while self.beats_to_seconds(hi) < target:
            hi *= 2.0
        for _ in range(52):
            mid = 0.5 * (lo + hi)
            if self.beats_to_seconds(mid) < target:
                lo = mid
            else:
                hi = mid
        return round(0.5 * (lo + hi), 6)

    def beats_to_bar_beat(self, beat: float) -> tuple[int, float]:
        """Convert quarter-note *beat* (0-based) to 1-based ``(bar, beat_in_bar)``."""
        target = max(0.0, float(beat))
        bar = 1
        cur_beat = 0.0
        for idx, meter in enumerate(self._meters):
            q_per_bar = meter.numerator * (4.0 / meter.denominator)
            q_per_beat_unit = 4.0 / meter.denominator
            nxt = self._meters[idx + 1].start_beat if idx + 1 < len(self._meters) else float("inf")
            if target < nxt:
                offset = max(0.0, target - cur_beat)
                full_bars = int(offset // q_per_bar)
                rem_q = offset - full_bars * q_per_bar
                return bar + full_bars, round(1.0 + rem_q / q_per_beat_unit, 4)
            span = max(0.0, nxt - cur_beat)
            bar += int(round(span / q_per_bar))
            cur_beat = nxt
        return bar, 1.0
