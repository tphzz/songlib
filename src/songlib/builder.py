"""Zero-donor fluent ``.song`` session builder (L4)."""

from __future__ import annotations

from pathlib import Path

from ._core.io import atomic_write_bytes
from ._writing.skeleton import build_song_bytes_from_spec
from ._writing.specs import (
    SongChannelSpec,
    SongClipSpec,
    SongInsertSpec,
    SongMarkerSpec,
    SongSendSpec,
    SongSessionSpec,
    SongTrackSpec,
)


class SongSessionBuilder:
    """Fluent builder for synthesizing a new ``.song`` archive from scratch with zero donor files."""

    def __init__(
        self,
        *,
        title: str = "Untitled Song",
        sample_rate: int = 48000,
        bit_depth: int = 24,
        tempo_bpm: float = 120.0,
        time_sig_num: int = 4,
        time_sig_den: int = 4,
        generator: str = "Studio Pro/8.2.2.115879",
    ) -> None:
        self._title = title
        self._artist = ""
        self._generator = generator
        self._sample_rate = sample_rate
        self._bit_depth = bit_depth
        self._tempo_bpm = tempo_bpm
        self._time_sig_num = time_sig_num
        self._time_sig_den = time_sig_den
        self._length_seconds = 240.0
        self._pan_law_db = -3.0
        self._tracks: list[SongTrackSpec] = []
        self._extra_channels: list[SongChannelSpec] = []
        self._markers: list[SongMarkerSpec] = []
        self._notes_text = ""
        self._extra_entries: dict[str, bytes] = {}

    def set_artist(self, artist: str) -> SongSessionBuilder:
        self._artist = artist
        return self

    def set_notes(self, notes: str) -> SongSessionBuilder:
        self._notes_text = notes
        return self

    def add_folder(
        self,
        name: str,
        *,
        color: str | None = None,
        expanded: bool = True,
        bus_channel: SongChannelSpec | None = None,
        parent_folder: str | None = None,
    ) -> SongSessionBuilder:
        self._tracks.append(
            SongTrackSpec(
                name=name,
                tag="FolderTrack",
                media_type="",
                color=color,
                expanded=expanded,
                parent_folder=parent_folder,
                channel=bus_channel,
            )
        )
        return self

    def add_bus_folder(
        self,
        name: str,
        *,
        volume_db: float = 0.0,
        pan: float = 0.0,
        output_name: str = "Main",
        color: str | None = None,
        expanded: bool = True,
        parent_folder: str | None = None,
        inserts: tuple[SongInsertSpec, ...] = (),
        sends: tuple[SongSendSpec, ...] = (),
    ) -> SongSessionBuilder:
        """Add a Fender Studio Pro bus-routed ``FolderTrack`` linked to an ``AudioGroupChannel``."""
        ch = SongChannelSpec(
            name=name,
            kind="AudioGroupChannel",
            group_name="AudioGroup",
            format="Stereo",
            volume_db=volume_db,
            pan=pan,
            color=color,
            output_name=output_name,
            inserts=inserts,
            sends=sends,
        )
        return self.add_folder(
            name,
            color=color,
            expanded=expanded,
            bus_channel=ch,
            parent_folder=parent_folder,
        )

    def add_audio_track(
        self,
        name: str,
        *,
        format: str = "Stereo",
        volume_db: float = 0.0,
        pan: float = 0.0,
        pan_right: float | None = None,
        pan_stereo_mode: int = 0,
        input_gain_db: float = 0.0,
        invert_phase_l: bool = False,
        invert_phase_r: bool = False,
        tempo_follow: int = 0,
        output_name: str = "Main",
        vca_parent: str | None = None,
        color: str | None = None,
        parent_folder: str | None = None,
        clips: tuple[SongClipSpec, ...] = (),
        inserts: tuple[SongInsertSpec, ...] = (),
        sends: tuple[SongSendSpec, ...] = (),
    ) -> SongSessionBuilder:
        ch = SongChannelSpec(
            name=name,
            kind="AudioTrackChannel",
            group_name="AudioTrack",
            format=format,
            volume_db=volume_db,
            pan=pan,
            pan_right=pan_right,
            pan_stereo_mode=pan_stereo_mode,
            input_gain_db=input_gain_db,
            invert_phase_l=invert_phase_l,
            invert_phase_r=invert_phase_r,
            color=color,
            output_name=output_name,
            vca_parent=vca_parent,
            inserts=inserts,
            sends=sends,
        )
        self._tracks.append(
            SongTrackSpec(
                name=name,
                media_type="Audio",
                tag="MediaTrack",
                format=format,
                color=color,
                tempo_follow=tempo_follow,
                parent_folder=parent_folder,
                clips=clips,
                channel=ch,
            )
        )
        return self

    def add_bus(
        self,
        name: str,
        *,
        kind: str = "AudioGroupChannel",
        volume_db: float = 0.0,
        output_name: str = "Main",
        vca_parent: str | None = None,
        color: str | None = None,
        inserts: tuple[SongInsertSpec, ...] = (),
        sends: tuple[SongSendSpec, ...] = (),
    ) -> SongSessionBuilder:
        group_name = "AudioEffect" if kind in ("AudioEffectChannel", "FXChannel") else "AudioGroup"
        resolved_kind = "AudioEffectChannel" if kind == "FXChannel" else kind
        self._extra_channels.append(
            SongChannelSpec(
                name=name,
                kind=resolved_kind,
                group_name=group_name,
                volume_db=volume_db,
                color=color,
                output_name=output_name,
                vca_parent=vca_parent,
                inserts=inserts,
                sends=sends,
            )
        )
        return self

    def add_vca(
        self,
        name: str,
        *,
        volume_db: float = 0.0,
        color: str | None = None,
        vca_parent: str | None = None,
    ) -> SongSessionBuilder:
        self._extra_channels.append(
            SongChannelSpec(
                name=name,
                kind="AudioVCAChannel",
                group_name="AudioVCA",
                volume_db=volume_db,
                color=color,
                output_name="",
                vca_parent=vca_parent,
            )
        )
        return self

    def add_marker(self, name: str, *, start_beat: float = 0.0) -> SongSessionBuilder:
        self._markers.append(SongMarkerSpec(name=name, start_beat=start_beat))
        return self

    def add_extra_entry(self, entry_name: str, payload: bytes) -> SongSessionBuilder:
        self._extra_entries[entry_name] = bytes(payload)
        return self

    def to_spec(self) -> SongSessionSpec:
        return SongSessionSpec(
            title=self._title,
            artist=self._artist,
            generator=self._generator,
            sample_rate=self._sample_rate,
            bit_depth=self._bit_depth,
            tempo_bpm=self._tempo_bpm,
            time_sig_num=self._time_sig_num,
            time_sig_den=self._time_sig_den,
            length_seconds=self._length_seconds,
            pan_law_db=self._pan_law_db,
            tracks=tuple(self._tracks),
            extra_channels=tuple(self._extra_channels),
            markers=tuple(self._markers),
            notes_text=self._notes_text,
            extra_entries=dict(self._extra_entries),
        )

    def to_bytes(self) -> bytes:
        return build_song_bytes_from_spec(self.to_spec())

    def save(self, dest_path: str | Path) -> Path:
        dst = Path(dest_path)
        spec = self.to_spec()
        if spec.document_path is None:
            spec = SongSessionSpec(
                title=spec.title,
                artist=spec.artist,
                generator=spec.generator,
                sample_rate=spec.sample_rate,
                bit_depth=spec.bit_depth,
                tempo_bpm=spec.tempo_bpm,
                time_sig_num=spec.time_sig_num,
                time_sig_den=spec.time_sig_den,
                length_seconds=spec.length_seconds,
                pan_law_db=spec.pan_law_db,
                tracks=spec.tracks,
                extra_channels=spec.extra_channels,
                markers=spec.markers,
                notes_text=spec.notes_text,
                document_path=dst.resolve(strict=False).as_posix(),
                extra_entries=spec.extra_entries,
            )
        atomic_write_bytes(dst, build_song_bytes_from_spec(spec))
        return dst
