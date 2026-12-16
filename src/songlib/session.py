"""High-level read-only :class:`SongSession` facade (L5)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ._core.models import (
    SongArrangerSection,
    SongAutomationLane,
    SongChannel,
    SongChannelNote,
    SongChordEvent,
    SongEditGroup,
    SongHealthReport,
    SongInfo,
    SongKeySignature,
    SongMarker,
    SongMediaClip,
    SongMeterEvent,
    SongMusicPerformance,
    SongRelinkReport,
    SongTempoEvent,
    SongTrack,
)
from ._parsing.arrangement import SongArrangementSummary, summarize_arrangement
from ._parsing.graph_export import (
    SongRoutingGraph,
    build_routing_graph,
    export_routing_graphml,
    export_routing_json,
    export_routing_mermaid,
)
from ._parsing.graph_html import RoutingHtmlView, export_routing_html
from ._parsing.parser import ParsedSongSession, parse_song_bytes, parse_song_file
from ._parsing.queries import (
    find_channel,
    find_track,
    resolve_track_channel,
    summarize_plugins,
)
from ._parsing.timeline import SongTimeline
from ._patching.document import set_default_session_cls
from .diagnostics import health_report, relink_check
from .editor import SongSessionEditor


class SongSession:
    """Ergonomic read-only facade over a parsed Fender Studio Pro / Studio One ``.song``."""

    def __init__(self, parsed: ParsedSongSession) -> None:
        self._parsed = parsed

    @classmethod
    def open(cls, path: str | Path) -> SongSession:
        """Open and parse a ``.song`` file from *path*."""
        return cls(parse_song_file(path))

    @classmethod
    def from_bytes(cls, data: bytes, *, source_path: str | None = None) -> SongSession:
        """Parse a ``.song`` archive from in-memory bytes."""
        return cls(parse_song_bytes(data, source_path=source_path))

    @property
    def source_path(self) -> str | None:
        return self._parsed.source_path

    @property
    def archive_entries(self) -> tuple[str, ...]:
        return self._parsed.archive_entries

    @property
    def info(self) -> SongInfo:
        return self._parsed.info

    @property
    def tracks(self) -> tuple[SongTrack, ...]:
        return self._parsed.tracks

    @property
    def channels(self) -> tuple[SongChannel, ...]:
        return self._parsed.channels

    @property
    def media(self) -> tuple[SongMediaClip, ...]:
        return self._parsed.media

    @property
    def tempo_events(self) -> tuple[SongTempoEvent, ...]:
        return self._parsed.tempo_events

    @property
    def meter_events(self) -> tuple[SongMeterEvent, ...]:
        return self._parsed.meter_events

    @property
    def key_signatures(self) -> tuple[SongKeySignature, ...]:
        return self._parsed.key_signatures

    @property
    def markers(self) -> tuple[SongMarker, ...]:
        return self._parsed.markers

    @property
    def sections(self) -> tuple[SongArrangerSection, ...]:
        return self._parsed.sections

    @property
    def chords(self) -> tuple[SongChordEvent, ...]:
        return self._parsed.chords

    @property
    def performances(self) -> dict[str, SongMusicPerformance]:
        return self._parsed.performances

    @property
    def automation(self) -> tuple[SongAutomationLane, ...]:
        return self._parsed.automation

    @property
    def notes_text(self) -> str:
        return self._parsed.notes_text

    @property
    def channel_notes(self) -> tuple[SongChannelNote, ...]:
        return self._parsed.channel_notes

    @property
    def edit_groups(self) -> tuple[SongEditGroup, ...]:
        return self._parsed.edit_groups

    @property
    def warnings(self) -> tuple[str, ...]:
        return self._parsed.warnings

    @property
    def timeline(self) -> SongTimeline:
        return self._parsed.timeline

    def find_track(self, name_or_index: str | int) -> SongTrack:
        return find_track(self, name_or_index)

    def find_channel(self, name_or_index: str | int) -> SongChannel:
        return find_channel(self, name_or_index)

    def resolve_track_channel(self, track: SongTrack) -> SongChannel | None:
        return resolve_track_channel(self, track)

    def summarize_arrangement(self) -> SongArrangementSummary:
        return summarize_arrangement(self)

    def summarize_plugins(self) -> dict[str, Any]:
        return summarize_plugins(self)

    def routing_graph(
        self,
        *,
        include_sends: bool = True,
        include_vcas: bool = True,
        include_folders: bool = True,
        include_hardware_outputs: bool = True,
    ) -> SongRoutingGraph:
        return build_routing_graph(
            self,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
            include_hardware_outputs=include_hardware_outputs,
        )

    def to_mermaid(
        self,
        *,
        direction: str = "LR",
        group_by_stage: bool = True,
        include_sends: bool = True,
        include_vcas: bool = False,
        include_folders: bool = False,
        show_bus_labels: bool = False,
        focus_channels: Sequence[str] | None = None,
    ) -> str:
        return export_routing_mermaid(
            self,
            direction=direction,
            group_by_stage=group_by_stage,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
            show_bus_labels=show_bus_labels,
            focus_channels=focus_channels,
        )

    def to_graphml(
        self,
        *,
        include_sends: bool = True,
        include_vcas: bool = True,
        include_folders: bool = False,
    ) -> str:
        return export_routing_graphml(
            self,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
        )

    def to_routing_json(
        self,
        *,
        include_sends: bool = True,
        include_vcas: bool = True,
        include_folders: bool = False,
        indent: int = 2,
    ) -> str:
        return export_routing_json(
            self,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
            indent=indent,
        )

    def to_routing_html(
        self,
        *,
        title: str | None = None,
        include_sends: bool = True,
        include_vcas: bool = True,
        include_folders: bool = True,
        include_hardware_outputs: bool = True,
        default_view: RoutingHtmlView = "main",
        focus_channels: Sequence[str] | None = None,
    ) -> str:
        return export_routing_html(
            self,
            title=title,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
            include_hardware_outputs=include_hardware_outputs,
            default_view=default_view,
            focus_channels=focus_channels,
        )

    def relink_check(self, *, search_dirs: Sequence[str | Path] = ()) -> SongRelinkReport:
        return relink_check(self, search_dirs=search_dirs)

    def health_report(self) -> SongHealthReport:
        return health_report(self)

    def edit(self) -> SongSessionEditor:
        """Open a fluent immutable-source :class:`SongSessionEditor` over this song."""
        return SongSessionEditor.from_bytes(self._parsed.raw_bytes, source_path=self.source_path)


set_default_session_cls(SongSession)
