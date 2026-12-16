"""Top-level read-only ``.song`` parser producing :class:`ParsedSongSession` (L2R)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .._core.archive import SongArchive
from .._core.models import (
    SongArrangerSection,
    SongAutomationLane,
    SongChannel,
    SongChannelNote,
    SongChordEvent,
    SongCorruptFileError,
    SongEditGroup,
    SongInfo,
    SongKeySignature,
    SongMarker,
    SongMediaClip,
    SongMeterEvent,
    SongMusicPerformance,
    SongTempoEvent,
    SongTrack,
)
from .._core.xml_codec import parse_presonus_xml
from .parser_envelopes import parse_all_envelopes
from .parser_mediapool import parse_mediapool
from .parser_mixer import parse_audiomixer
from .parser_musicx import parse_all_performances
from .parser_song import (
    build_song_info,
    parse_edit_groups,
    parse_metainfo,
    parse_notes,
    parse_tracks_and_special,
    parse_transport,
)
from .timeline import (
    SongTimeline,
    parse_key_signatures,
    parse_meter_events,
    parse_tempo_events,
)


@dataclass(frozen=True, slots=True)
class ParsedSongSession:
    """Immutable read-only representation of a parsed ``.song`` document."""

    source_path: str | None
    raw_bytes: bytes
    archive_entries: tuple[str, ...]
    info: SongInfo
    tracks: tuple[SongTrack, ...]
    channels: tuple[SongChannel, ...]
    media: tuple[SongMediaClip, ...]
    tempo_events: tuple[SongTempoEvent, ...]
    meter_events: tuple[SongMeterEvent, ...]
    key_signatures: tuple[SongKeySignature, ...]
    markers: tuple[SongMarker, ...]
    sections: tuple[SongArrangerSection, ...]
    chords: tuple[SongChordEvent, ...]
    performances: dict[str, SongMusicPerformance]
    automation: tuple[SongAutomationLane, ...]
    notes_text: str
    channel_notes: tuple[SongChannelNote, ...]
    warnings: tuple[str, ...]
    edit_groups: tuple[SongEditGroup, ...] = ()

    @property
    def timeline(self) -> SongTimeline:
        return SongTimeline(self.tempo_events, self.meter_events)


def parse_song_archive(archive: SongArchive) -> ParsedSongSession:
    """Parse an opened :class:`SongArchive` into a :class:`ParsedSongSession`."""
    warnings: list[str] = []
    song_xml = archive.read_text_or_none("Song/song.xml")
    if not song_xml:
        raise SongCorruptFileError("Archive is missing required entry 'Song/song.xml'")
    song_root = parse_presonus_xml(song_xml, label="Song/song.xml")

    tempo_events = parse_tempo_events(song_root)
    meter_events = parse_meter_events(song_root)
    key_sigs = parse_key_signatures(song_root)
    timeline = SongTimeline(tempo_events, meter_events)

    meta = parse_metainfo(archive, warnings)
    transport = parse_transport(archive, warnings)
    media = parse_mediapool(archive, warnings)
    media_by_id = {clip.media_id: clip for clip in media if clip.media_id}
    performances = parse_all_performances(archive, warnings)
    automation = parse_all_envelopes(archive, warnings)
    channels = parse_audiomixer(archive, warnings)
    tracks, markers, sections, chords = parse_tracks_and_special(
        song_root, timeline, media_by_id, performances
    )
    notes_text, channel_notes = parse_notes(archive, warnings)
    edit_groups = parse_edit_groups(archive, tracks, channels, warnings)
    info = build_song_info(meta, song_root, timeline, len(tracks), transport)

    return ParsedSongSession(
        source_path=archive.source_path,
        raw_bytes=archive.raw_bytes,
        archive_entries=archive.names,
        info=info,
        tracks=tracks,
        channels=channels,
        media=media,
        tempo_events=tempo_events,
        meter_events=meter_events,
        key_signatures=key_sigs,
        markers=markers,
        sections=sections,
        chords=chords,
        performances=performances,
        automation=automation,
        notes_text=notes_text,
        channel_notes=channel_notes,
        warnings=tuple(warnings),
        edit_groups=edit_groups,
    )


def parse_song_bytes(raw_bytes: bytes, *, source_path: str | None = None) -> ParsedSongSession:
    """Parse raw ``.song`` ZIP bytes into a :class:`ParsedSongSession`."""
    return parse_song_archive(SongArchive(raw_bytes, source_path=source_path))


def parse_song_file(path: str | Path) -> ParsedSongSession:
    """Read and parse a local ``.song`` file into a :class:`ParsedSongSession`."""
    return parse_song_archive(SongArchive.from_file(path))
