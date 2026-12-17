"""Declarative specification models for zero-donor ``.song`` synthesis (L2W)."""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from .._core.models import (
    CHANNEL_TAGS,
    VALID_SONG_BIT_DEPTHS,
    VALID_SONG_SAMPLE_RATES,
    SongValidationError,
)


@dataclass(frozen=True, slots=True)
class SongMarkerSpec:
    """Declarative marker to synthesize on the song's ``MarkerTrack``."""

    name: str
    start_beat: float = 0.0
    marker_type: str = "0"


@dataclass(frozen=True, slots=True)
class SongClipSpec:
    """Declarative audio clip placement on a synthesized track."""

    name: str
    file_path: str
    start_beat: float = 0.0
    length_beats: float | None = None
    start_seconds: float | None = None
    length_seconds: float | None = None
    offset_beats: float = 0.0
    offset_seconds: float | None = None
    sample_rate: int = 48000
    bit_depth: int = 24
    channels: int = 2
    frame_count: int = 96000
    peak: float | None = None
    muted: bool = False
    gain_db: float | None = None
    fade_in_seconds: float | None = None
    fade_out_seconds: float | None = None
    fade_in_type: int | None = None
    fade_out_type: int | None = None
    fade_in_bend: float | None = None
    fade_out_bend: float | None = None

    def validate(self) -> None:
        """Validate clip paths, sample format, non-negative timings, and finite curve values."""
        if not self.file_path or not self.file_path.strip():
            raise SongValidationError("SongClipSpec.file_path cannot be empty")
        if self.sample_rate <= 0:
            raise SongValidationError(f"sample_rate must be > 0, got {self.sample_rate}")
        if self.bit_depth <= 0:
            raise SongValidationError(f"bit_depth must be > 0, got {self.bit_depth}")
        if self.channels <= 0:
            raise SongValidationError(f"channels must be > 0, got {self.channels}")
        if self.frame_count < 0:
            raise SongValidationError(f"frame_count must be >= 0, got {self.frame_count}")
        non_neg = (
            ("start_beat", self.start_beat),
            ("length_beats", self.length_beats),
            ("start_seconds", self.start_seconds),
            ("length_seconds", self.length_seconds),
            ("offset_beats", self.offset_beats),
            ("offset_seconds", self.offset_seconds),
            ("fade_in_seconds", self.fade_in_seconds),
            ("fade_out_seconds", self.fade_out_seconds),
        )
        for field_name, val in non_neg:
            if val is not None and (not math.isfinite(val) or val < 0.0):
                raise SongValidationError(f"{field_name} must be finite and >= 0, got {val!r}")
        for field_name, val in (
            ("gain_db", self.gain_db),
            ("peak", self.peak),
            ("fade_in_bend", self.fade_in_bend),
            ("fade_out_bend", self.fade_out_bend),
        ):
            if val is not None and not math.isfinite(val):
                raise SongValidationError(f"{field_name} must be finite, got {val!r}")


@dataclass(frozen=True, slots=True)
class SongInsertSpec:
    """Declarative insert plugin slot on a synthesized mixer channel."""

    name: str
    class_id: str = ""
    disabled: bool = False
    bypassed: bool = False
    post_fader: bool = False
    preset_type: str = ""
    category: str = "AudioEffect"
    sub_category: str = ""
    preset_path: str | None = None
    preset_bytes: bytes | None = None


@dataclass(frozen=True, slots=True)
class SongSendSpec:
    """Declarative auxiliary send on a synthesized mixer channel."""

    destination_name: str
    level_db: float = -12.0
    pre_fader: bool = False
    bypassed: bool = False
    pan: float | None = None
    lock_pan: bool = True


@dataclass(frozen=True, slots=True)
class SongChannelSpec:
    """Declarative mixer channel specification for zero-donor synthesis."""

    name: str
    kind: str = "AudioTrackChannel"
    group_name: str = "AudioTrack"
    format: str = "Stereo"
    volume_db: float = 0.0
    pan: float = 0.0
    pan_right: float | None = None
    pan_stereo_mode: int = 0
    input_gain_db: float = 0.0
    invert_phase_l: bool = False
    invert_phase_r: bool = False
    muted: bool = False
    solo: bool = False
    color: str | None = None
    output_name: str = "Main"
    vca_parent: str | None = None
    inserts: tuple[SongInsertSpec, ...] = ()
    sends: tuple[SongSendSpec, ...] = ()
    uid: str | None = None

    def validate(self) -> None:
        """Validate channel kind, pan/gain bounds, and sends."""
        if self.kind not in CHANNEL_TAGS:
            raise SongValidationError(f"Unsupported channel kind {self.kind!r}; expected one of {CHANNEL_TAGS}")
        if not math.isfinite(self.volume_db) and self.volume_db != float("-inf"):
            raise SongValidationError(f"volume_db must be finite or -inf, got {self.volume_db!r}")
        if not math.isfinite(self.pan) or not (-1.0 <= self.pan <= 1.0):
            raise SongValidationError(f"pan must be finite and in [-1.0, 1.0], got {self.pan!r}")
        if self.pan_right is not None and (not math.isfinite(self.pan_right) or not (-1.0 <= self.pan_right <= 1.0)):
            raise SongValidationError(f"pan_right must be finite and in [-1.0, 1.0], got {self.pan_right!r}")
        if not math.isfinite(self.input_gain_db):
            raise SongValidationError(f"input_gain_db must be finite, got {self.input_gain_db!r}")
        for sd in self.sends:
            if not math.isfinite(sd.level_db) and sd.level_db != float("-inf"):
                raise SongValidationError(f"Send level_db must be finite or -inf, got {sd.level_db!r}")
            if sd.pan is not None and (not math.isfinite(sd.pan) or not (-1.0 <= sd.pan <= 1.0)):
                raise SongValidationError(f"Send pan must be finite and in [-1.0, 1.0], got {sd.pan!r}")


@dataclass(frozen=True, slots=True)
class SongTrackSpec:
    """Declarative arrange track specification for zero-donor synthesis."""

    name: str
    media_type: str = "Audio"
    tag: str = "MediaTrack"
    format: str = "Stereo"
    color: str | None = None
    muted: bool = False
    hidden: bool = False
    expanded: bool = True
    tempo_follow: int = 0
    parent_folder: str | None = None
    clips: tuple[SongClipSpec, ...] = ()
    channel: SongChannelSpec | None = None


@dataclass(frozen=True, slots=True)
class SongSessionSpec:
    """Complete declarative blueprint for synthesizing a ``.song`` archive from scratch."""

    title: str = "Untitled Song"
    artist: str = ""
    generator: str = "Studio Pro/8.2.2.115879"
    sample_rate: int = 48000
    bit_depth: int = 24
    tempo_bpm: float = 120.0
    time_sig_num: int = 4
    time_sig_den: int = 4
    length_seconds: float = 300.0
    pan_law_db: float = -3.0
    tracks: tuple[SongTrackSpec, ...] = ()
    extra_channels: tuple[SongChannelSpec, ...] = ()
    markers: tuple[SongMarkerSpec, ...] = ()
    notes_text: str = ""
    document_path: str | None = None
    extra_entries: dict[str, bytes] = field(default_factory=dict)

    def validate(self) -> None:
        """Validate core project format parameters."""
        if self.sample_rate not in VALID_SONG_SAMPLE_RATES:
            raise SongValidationError(
                f"Unsupported sample_rate {self.sample_rate}; expected one of {VALID_SONG_SAMPLE_RATES}"
            )
        if self.bit_depth not in VALID_SONG_BIT_DEPTHS:
            raise SongValidationError(
                f"Unsupported bit_depth {self.bit_depth}; expected one of {VALID_SONG_BIT_DEPTHS}"
            )
        if not math.isfinite(self.tempo_bpm) or self.tempo_bpm <= 0.0 or self.tempo_bpm > 999.0:
            raise SongValidationError(f"tempo_bpm must be finite and in (0, 999], got {self.tempo_bpm}")
        if not math.isfinite(self.length_seconds) or self.length_seconds < 0.0:
            raise SongValidationError(f"length_seconds must be finite and >= 0, got {self.length_seconds}")
        if not math.isfinite(self.pan_law_db):
            raise SongValidationError(f"pan_law_db must be finite, got {self.pan_law_db}")
        if self.time_sig_num <= 0 or self.time_sig_den not in (1, 2, 4, 8, 16, 32):
            raise SongValidationError(f"Invalid time signature {self.time_sig_num}/{self.time_sig_den}")
        for trk in self.tracks:
            if trk.channel is not None:
                trk.channel.validate()
            for clip in trk.clips:
                clip.validate()
        for ch in self.extra_channels:
            ch.validate()
