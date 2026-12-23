"""Pure domain models, exception hierarchy, and protocols for ``songlib`` (L0)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

# ── Exception hierarchy (mirrors ptxlib) ─────────────────────────────────────


class SongError(Exception):
    """Base exception for all ``songlib`` errors."""


class SongValidationError(SongError, ValueError):
    """Invalid user input, selector, or semantic constraint violation."""


class SongNotFoundError(SongValidationError, KeyError):
    """Requested track, channel, clip, insert, or archive entry was not found."""


class SongUnsupportedVersionError(SongError, ValueError):
    """Unsupported or unrecognized Studio One / Fender Studio Pro schema."""


class SongCorruptFileError(SongError, RuntimeError):
    """Malformed ZIP container, XML document, UBJSON stream, or preset blob."""


# ── Constants (L0 shared lookup tables) ──────────────────────────────────────

AUTOMATION_MODES: tuple[str, ...] = ("off", "read", "touch", "latch", "write")

AUDIO_EXTENSIONS: frozenset[str] = frozenset({
    ".wav", ".wave", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a", ".wma", ".caf",
})

# Fader automation (.envelopex) stores linear gain scaled by VOL_ENV_PER_GAIN
# (measured ~0.31623554, i.e. 1.0 in envelope domain ~= +10 dB).
VOL_ENV_PER_GAIN: float = 0.3162355422973633
# Clip gain envelope (ClipData/**/*.gain(0).envelopex) stores linear gain / 100
# (0.0 dB = 0.01, +40 dB = 1.0, -3 dB ~= 0.00707946).
CLIP_GAIN_ENV_ZERO_DB: float = 0.01

VALID_SONG_SAMPLE_RATES: tuple[int, ...] = (44100, 48000, 88200, 96000, 176400, 192000)
VALID_SONG_BIT_DEPTHS: tuple[int, ...] = (16, 24, 32, 64)

STOCK_PRESONUS_PLUGINS: frozenset[str] = frozenset({
    "Analog Delay", "Ampire", "Autofilter", "Beat Delay", "Binaural Pan",
    "Bitcrusher", "Channel Strip", "Chorus", "Compressor", "Dual Pan",
    "Empire", "Expander", "Fat Channel", "Flanger", "Gate", "Groove Delay",
    "Impact", "Level Meter", "Limiter", "Mai Tai", "Mixtool", "Mojito",
    "Multiband Dynamics", "Open AIR", "Phase Meter", "Phaser", "Pipeline",
    "Presence", "Pro EQ", "Pro EQ2", "Pro EQ3", "RedlightDist", "Room Reverb",
    "Rotor", "SampleOne", "Spectrum Meter", "Splitter", "Tricomp", "Tuner",
    "X-Trem",
})

CHANNEL_TAGS: tuple[str, ...] = (
    "AudioTrackChannel",
    "AudioChannel",
    "AudioSynthChannel",
    "AudioGroupChannel",
    "AudioEffectChannel",
    "AudioVCAChannel",
    "BusChannel",
    "FXChannel",
    "AudioOutputChannel",
    "AudioInputChannel",
    "FolderChannel",
    "VCAChannel",
    "InstrumentChannel",
)

TEXT_ARCHIVE_SUFFIXES: tuple[str, ...] = (".xml", ".txt", ".settings", ".songdata", ".json")


# ── Timeline & Metadata models ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SongTempoEvent:
    """One segment of the song's tempo map (``TempoMapSegment``)."""

    start_beat: float
    sec_per_beat: float
    curve_type: int = 0

    @property
    def bpm(self) -> float:
        return round(60.0 / self.sec_per_beat, 4) if self.sec_per_beat > 0 else 120.0

    @property
    def is_ramp(self) -> bool:
        return self.curve_type != 0


@dataclass(frozen=True, slots=True)
class SongMeterEvent:
    """One segment of the time-signature map (``TimeSignatureMapSegment``)."""

    start_beat: float
    numerator: int = 4
    denominator: int = 4

    @property
    def signature(self) -> str:
        return f"{self.numerator}/{self.denominator}"


@dataclass(frozen=True, slots=True)
class SongKeySignature:
    """One key-signature marker on the timeline."""

    start_beat: float
    root: int
    scale: str = ""


@dataclass(frozen=True, slots=True)
class SongMarker:
    """A timeline marker from ``MarkerTrack``."""

    name: str
    start_beat: float
    start_seconds: float
    bar: int
    beat: float
    marker_type: str = "0"


@dataclass(frozen=True, slots=True)
class SongArrangerSection:
    """An arranger block from ``ArrangerTrack``."""

    name: str
    start_beat: float
    length_beats: float
    start_seconds: float
    length_seconds: float
    bar: int
    beat: float


@dataclass(frozen=True, slots=True)
class SongChordEvent:
    """A chord event from ``ChordTrack``."""

    name: str
    start_beat: float
    length_beats: float = 0.0


@dataclass(frozen=True, slots=True)
class SongTransportState:
    """Transport playhead and loop locator state from ``Devices/transportdevice.xml``."""

    position_seconds: float = 0.0
    loop_start_seconds: float = 0.0
    loop_end_seconds: float = 0.0
    loop_active: bool = False


@dataclass(frozen=True, slots=True)
class SongInfo:
    """High-level project metadata from ``metainfo.xml`` and ``Song/song.xml``."""

    title: str = ""
    artist: str = ""
    generator: str = ""
    sample_rate: int | None = None
    bit_depth: int | None = None
    length_seconds: float | None = None
    key_signature: str = ""
    track_count: int = 0
    tempo_bpm: float = 120.0
    pan_law_db: float | None = None
    pan_law_compensated: bool = False
    transport: SongTransportState | None = None
    raw_meta: dict[str, str] = field(default_factory=dict)


# ── Media Pool, MIDI & Envelope models ───────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SongMediaClip:
    """One entry in ``Song/mediapool.xml`` (audio clip or music performance reference)."""

    media_id: str
    kind: str
    file_path: str | None = None
    raw_url: str = ""
    data_path: str | None = None
    sample_rate: int | None = None
    bit_depth: int | None = None
    channels: int | None = None
    frame_count: int | None = None
    duration_seconds: float | None = None
    peak: float | None = None
    use_count: int = 1
    recorded_at: str | None = None
    gain_envelope_path: str | None = None


@dataclass(frozen=True, slots=True)
class SongMidiNote:
    """One MIDI note inside a ``Performances/*.musicx`` UBJSON document."""

    start: float
    pitch: int
    note_id: int
    length: float
    velocity: float


@dataclass(frozen=True, slots=True)
class SongEnvelopePoint:
    """One breakpoint in a UBJSON controller or automation envelope."""

    value: float
    start: float | None = None


@dataclass(frozen=True, slots=True)
class SongControllerEnvelope:
    """A MIDI CC or parameter envelope embedded in a ``.musicx`` document."""

    identity: str
    title: str = ""
    points: tuple[SongEnvelopePoint, ...] = ()


@dataclass(frozen=True, slots=True)
class SongMusicPerformance:
    """Parsed ``Performances/*.musicx`` UBJSON document."""

    entry_name: str
    time_format: int | None
    notes: tuple[SongMidiNote, ...] = ()
    controller_envelopes: tuple[SongControllerEnvelope, ...] = ()
    other_events: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class SongAutomationLane:
    """Parsed ``Envelopes/**/*.envelopex`` automation lane."""

    entry_name: str
    channel_name: str
    parameter: str
    bipolar: bool = False
    points: tuple[SongEnvelopePoint, ...] = ()


# ── Tracks & Events models ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SongTimelineEvent:
    """An audio event, music part, or generic event on a track lane."""

    event_type: str
    name: str
    start_beat: float
    length_beats: float
    start_seconds: float
    length_seconds: float
    bar: int
    beat: float
    clip_id: str | None = None
    file_path: str | None = None
    clip_offset_beats: float = 0.0
    clip_offset_seconds: float | None = None
    muted: bool = False
    color: str | None = None
    gain_linear: float | None = None
    gain_db: float | None = None
    fade_in_beats: float | None = None
    fade_out_beats: float | None = None
    fade_in_seconds: float | None = None
    fade_out_seconds: float | None = None
    fade_in_type: int | None = None
    fade_out_type: int | None = None
    fade_in_bend: float | None = None
    fade_out_bend: float | None = None
    modification_id: int | None = None
    notes: tuple[SongMidiNote, ...] = ()


@dataclass(frozen=True, slots=True)
class SongTrackLayer:
    """One take layer inside a track's ``Layers`` list."""

    layer_id: int
    name: str
    active: bool
    events: tuple[SongTimelineEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class SongTrack:
    """One arrange track from ``Song/song.xml``."""

    index: int
    tag: str
    name: str
    media_type: str | None = None
    track_number: int = 0
    track_id: str | None = None
    channel_id: str | None = None
    track_format: str | None = None
    color: str | None = None
    muted: bool = False
    hidden: bool = False
    expanded: bool = True
    parent_folder: str | None = None
    parent_folder_id: str | None = None
    groups: tuple[str, ...] = ()
    layers: tuple[SongTrackLayer, ...] = ()
    events: tuple[SongTimelineEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class SongEditGroup:
    """One Edit/Mix track group from ``Devices/editgroupmanager.xml``."""

    group_id: str
    title: str
    active: bool = True
    linked_flags: tuple[str, ...] = ()
    track_names: tuple[str, ...] = ()
    channel_names: tuple[str, ...] = ()


# ── Mixer Console, Inserts & Sends models ────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SongInsert:
    """One insert plugin slot on a mixer channel (pre-fader or post-fader)."""

    slot_index: int
    slot_name: str
    name: str
    class_id: str = ""
    plugin_format: str = ""
    category: str | None = None
    disabled: bool = False
    bypassed: bool = False
    post_fader: bool = False
    preset_path: str | None = None
    preset_format: str | None = None
    preset_missing: bool = False
    parameters: dict[str, Any] = field(default_factory=dict)
    state_hash: str = ""
    device_uid: str | None = None
    sidechain_active: bool = False


@dataclass(frozen=True, slots=True)
class SongSend:
    """One auxiliary send slot on a mixer channel."""

    slot_index: int
    slot_name: str = ""
    destination_name: str = ""
    destination_id: str = ""
    level_linear: float | None = None
    level_db: float | None = None
    pre_fader: bool = False
    bypassed: bool = False
    pan: float | None = None
    lock_pan: bool = True
    is_sidechain: bool = False


@dataclass(frozen=True, slots=True)
class SongChannel:
    """One mixer channel from ``Devices/audiomixer.xml``."""

    index: int
    kind: str
    group_name: str
    name: str
    label: str
    uid: str | None = None
    format: str | None = None
    color: str | None = None
    gain_linear: float = 1.0
    volume_db: float | None = 0.0
    pan: float | None = None
    pan_right: float | None = None
    pan_stereo_mode: int = 0
    pan_width: float | None = None
    pan_stored: float | None = None
    has_panner_node: bool = False
    muted: bool = False
    solo: bool = False
    automation_mode: str | None = None
    record_armed: bool = False
    output_name: str | None = None
    output_id: str | None = None
    input_gain_db: float | None = None
    invert_phase_l: bool = False
    invert_phase_r: bool = False
    inserts: tuple[SongInsert, ...] = ()
    sends: tuple[SongSend, ...] = ()
    vca_parent: str | None = None
    vca_parent_id: str | None = None
    groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SongChannelNote:
    """Per-channel notepad entry from ``notepad.xml``."""

    channel: str
    text: str


# ── Diagnostics, Patching & Diff models ──────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SongArchiveCheckResult:
    """Integrity validation result for a ``.song`` ZIP archive."""

    is_valid: bool
    entry_count: int
    missing_required: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SongEntryDiff:
    """ZIP entry-level diff between two ``.song`` files."""

    entry_name: str
    status: str  # "added" | "removed" | "modified"
    size_a: int | None = None
    size_b: int | None = None
    sha256_a: str | None = None
    sha256_b: str | None = None


@dataclass(frozen=True, slots=True)
class SongSessionDiff:
    """Semantic + entry-level diff between two ``.song`` sessions."""

    info_changes: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    tracks_added: tuple[str, ...] = ()
    tracks_removed: tuple[str, ...] = ()
    channels_added: tuple[str, ...] = ()
    channels_removed: tuple[str, ...] = ()
    channel_changes: dict[str, dict[str, tuple[Any, Any]]] = field(default_factory=dict)
    insert_changes: tuple[str, ...] = ()
    entry_diffs: tuple[SongEntryDiff, ...] = ()


@dataclass(frozen=True, slots=True)
class SongMissingAudioReport:
    """Result of synthesizing placeholder WAV files for missing session media."""

    output_dir: Path
    created_files: tuple[Path, ...] = ()
    skipped_existing: tuple[str, ...] = ()
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class SongRelinkIssue:
    """One media-pool audit finding (missing, external, duplicate, or unused)."""

    media_id: str
    filename: str
    reference_path: str
    status: str  # "missing" | "external" | "unused" | "duplicate"
    resolved_path: str | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SongRelinkReport:
    """Media-pool relink and asset hygiene summary."""

    song_path: str | None
    total_clips: int
    resolved_count: int
    missing_count: int
    external_count: int
    unused_count: int
    issues: tuple[SongRelinkIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class SongHealthFlag:
    """One diagnostic observation produced by ``health_report()``."""

    level: str  # "info" | "warning" | "error"
    kind: str
    detail: str


@dataclass(frozen=True, slots=True)
class SongHealthReport:
    """Non-destructive diagnostic health summary of a ``.song`` session."""

    song_title: str
    track_count: int
    channel_count: int
    total_notes: int
    media_count: int
    flags: tuple[SongHealthFlag, ...] = ()


@dataclass(frozen=True, slots=True)
class SongChannelPatch:
    """Declarative patch for one mixer channel in ``Devices/audiomixer.xml``."""

    selector: dict[str, Any]
    gain_linear: float | None = None
    volume_db: float | None = None
    pan: float | None = None
    muted: bool | None = None
    solo: bool | None = None
    color: str | None = None
    input_gain_db: float | None = None
    invert_phase_l: bool | None = None
    invert_phase_r: bool | None = None


@dataclass(frozen=True, slots=True)
class SongPruneResult:
    """Names of empty folders, orphaned group buses, and unused VCAs removed during pruning."""

    folders_removed: tuple[str, ...] = ()
    buses_removed: tuple[str, ...] = ()
    vcas_removed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SongPatchResult:
    """Summary returned by validated patch operations."""

    output_bytes: bytes
    changed_entries: tuple[str, ...] = ()
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@runtime_checkable
class SongSessionLike(Protocol):
    """Minimal read-only structural protocol satisfied by ``ParsedSongSession`` / ``SongSession``."""

    @property
    def source_path(self) -> str | None: ...
    @property
    def info(self) -> SongInfo: ...
    @property
    def tracks(self) -> tuple[SongTrack, ...]: ...
    @property
    def channels(self) -> tuple[SongChannel, ...]: ...
    @property
    def media(self) -> tuple[SongMediaClip, ...]: ...
    @property
    def tempo_events(self) -> tuple[SongTempoEvent, ...]: ...
    @property
    def meter_events(self) -> tuple[SongMeterEvent, ...]: ...
    @property
    def markers(self) -> tuple[SongMarker, ...]: ...
    @property
    def sections(self) -> tuple[SongArrangerSection, ...]: ...
    @property
    def chords(self) -> tuple[SongChordEvent, ...]: ...
    @property
    def performances(self) -> dict[str, SongMusicPerformance]: ...
    @property
    def automation(self) -> tuple[SongAutomationLane, ...]: ...
    @property
    def notes_text(self) -> str: ...
    @property
    def channel_notes(self) -> tuple[SongChannelNote, ...]: ...
    @property
    def warnings(self) -> tuple[str, ...]: ...
