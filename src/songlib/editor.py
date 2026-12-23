"""High-level fluent editor for existing ``.song`` files (L4)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ._core.io import atomic_write_bytes, is_unsafe_local_path
from ._core.models import (
    SongEnvelopePoint,
    SongMidiNote,
    SongPatchResult,
    SongValidationError,
)
from ._patching.document import SongBuffer
from ._writing.specs import SongChannelSpec, SongClipSpec, SongInsertSpec, SongSendSpec, SongTrackSpec
from .patch_builder import SongPatchBuilder
from .writer import verify_song_round_trip


class ChannelEditor:
    """Fluent scoped editor for a single mixer channel selector."""

    def __init__(self, editor: SongSessionEditor, selector: dict[str, Any]) -> None:
        self._editor = editor
        self._selector = dict(selector)

    def set_volume_db(self, db: float) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, volume_db=db)
        return self

    def set_gain(self, gain_linear: float) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, gain_linear=gain_linear)
        return self

    def set_pan(self, pan: float) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, pan=pan)
        return self

    def set_mute(self, muted: bool) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, muted=muted)
        return self

    def set_solo(self, solo: bool) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, solo=solo)
        return self

    def set_color(self, color: str) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, color=color)
        return self

    def set_input_gain_db(self, db: float) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, input_gain_db=db)
        return self

    def set_phase_invert(self, *, left: bool | None = None, right: bool | None = None) -> ChannelEditor:
        self._editor._builder.set_channel(self._selector, invert_phase_l=left, invert_phase_r=right)
        return self

    def set_insert_bypass(self, slot_name: str, bypassed: bool, *, post_fader: bool = False) -> ChannelEditor:
        self._editor._builder.set_insert_bypass(
            self._selector, slot_name=slot_name, bypassed=bypassed, post_fader=post_fader
        )
        return self

    def set_insert_disabled(self, slot_name: str, disabled: bool, *, post_fader: bool = False) -> ChannelEditor:
        self._editor._builder.set_insert_disabled(
            self._selector, slot_name=slot_name, disabled=disabled, post_fader=post_fader
        )
        return self

    def set_insert_preset(
        self,
        slot_name: str,
        preset_bytes: bytes,
        *,
        post_fader: bool = False,
        preset_path: str | None = None,
    ) -> ChannelEditor:
        self._editor._builder.set_insert_preset(
            self._selector,
            slot_name=slot_name,
            preset_bytes=preset_bytes,
            post_fader=post_fader,
            preset_path=preset_path,
        )
        return self

    def clear_hardware_input(self) -> ChannelEditor:
        """Strip ``<RecordUnit>`` so FSP8 opens this channel with hardware Input = ``None``."""
        self._editor._builder.clear_hardware_input(self._selector)
        return self

    def inject_insert_slot1(self, insert: SongInsertSpec, *, post_fader: bool = False) -> ChannelEditor:
        self._editor._builder.inject_insert_slot1(self._selector, insert, post_fader=post_fader)
        return self

    def inject_mixtool_trim(
        self,
        *,
        gain_db: float = 0.0,
        invert_phase_l: bool = False,
        invert_phase_r: bool = False,
        bypassed: bool = False,
    ) -> ChannelEditor:
        self._editor._builder.inject_mixtool_trim(
            self._selector,
            gain_db=gain_db,
            invert_phase_l=invert_phase_l,
            invert_phase_r=invert_phase_r,
            bypassed=bypassed,
        )
        return self

    def done(self) -> SongSessionEditor:
        return self._editor


class SongSessionEditor:
    """Immutable-source fluent editor for ``.song`` archives (mirrors ``ptxlib.PtxSessionEditor``)."""

    def __init__(self, raw_bytes: bytes, *, source_path: str | None = None) -> None:
        self._raw_bytes = bytes(raw_bytes)
        self._source_path = source_path
        self._builder = SongPatchBuilder()

    def __enter__(self) -> SongSessionEditor:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    @classmethod
    def open(cls, path: str | Path) -> SongSessionEditor:
        buf = SongBuffer.from_file(path)
        return cls(buf.to_bytes(), source_path=buf.source_path)

    @classmethod
    def from_bytes(cls, data: bytes, *, source_path: str | None = None) -> SongSessionEditor:
        return cls(data, source_path=source_path)

    def channel(self, name_or_index: str | int) -> ChannelEditor:
        if isinstance(name_or_index, int) and not isinstance(name_or_index, bool):
            return ChannelEditor(self, {"index": name_or_index})
        return ChannelEditor(self, {"label": str(name_or_index)})

    def channel_by_uid(self, uid: str) -> ChannelEditor:
        return ChannelEditor(self, {"uid": uid})

    def add_notes(self, entry_name: str, notes: Sequence[SongMidiNote]) -> SongSessionEditor:
        self._builder.add_notes(entry_name, notes)
        return self

    def transpose_notes(self, entry_name: str, semitones: int) -> SongSessionEditor:
        self._builder.transpose_notes(entry_name, semitones)
        return self

    def quantize_notes(
        self, entry_name: str, *, grid_beats: float = 0.25, strength: float = 1.0
    ) -> SongSessionEditor:
        self._builder.quantize_notes(entry_name, grid_beats=grid_beats, strength=strength)
        return self

    def scale_velocity(self, entry_name: str, factor: float) -> SongSessionEditor:
        self._builder.scale_velocity(entry_name, factor)
        return self

    def set_cc_envelope(
        self,
        entry_name: str,
        *,
        cc_number: int,
        points: Sequence[SongEnvelopePoint],
        title: str | None = None,
    ) -> SongSessionEditor:
        self._builder.set_cc_envelope(entry_name, cc_number=cc_number, points=points, title=title)
        return self

    def set_automation(
        self,
        entry_name: str,
        points: Sequence[SongEnvelopePoint],
        *,
        bipolar: bool | None = None,
    ) -> SongSessionEditor:
        self._builder.set_automation(entry_name, points, bipolar=bipolar)
        return self

    def set_volume_automation_db(
        self, entry_name: str, breakpoints_db: Sequence[tuple[float | None, float]]
    ) -> SongSessionEditor:
        self._builder.set_volume_automation_db(entry_name, breakpoints_db)
        return self

    def replace_vstpreset_chunk(self, entry_name: str, *, chunk_id: str, new_data: bytes) -> SongSessionEditor:
        self._builder.replace_vstpreset_chunk(entry_name, chunk_id=chunk_id, new_data=new_data)
        return self

    def set_vstpreset_state(
        self,
        entry_name: str,
        *,
        audio_component: bytes,
        edit_controller: bytes | None = None,
    ) -> SongSessionEditor:
        self._builder.set_vstpreset_state(
            entry_name,
            audio_component=audio_component,
            edit_controller=edit_controller,
        )
        return self

    def replace_clappreset_state(self, entry_name: str, *, state_bytes: bytes) -> SongSessionEditor:
        self._builder.replace_clappreset_state(entry_name, state_bytes=state_bytes)
        return self

    def patch_json_preset(self, entry_name: str, *, param_path: str, value: Any) -> SongSessionEditor:
        self._builder.patch_json_preset(entry_name, param_path=param_path, value=value)
        return self

    def patch_xml_preset(
        self, entry_name: str, *, attr_name: str, value: str, xid: str = "ParameterData"
    ) -> SongSessionEditor:
        self._builder.patch_xml_preset(entry_name, attr_name=attr_name, value=value, xid=xid)
        return self

    def relink_clip(self, *, media_id: str, new_path: str) -> SongSessionEditor:
        self._builder.relink_clip(media_id=media_id, new_path=new_path)
        return self

    def relink_prefix(self, *, old_prefix: str, new_prefix: str) -> SongSessionEditor:
        self._builder.relink_prefix(old_prefix=old_prefix, new_prefix=new_prefix)
        return self

    def set_metainfo(self, attr_id: str, value: str) -> SongSessionEditor:
        self._builder.set_metainfo(attr_id, value)
        return self

    def set_notes(self, text: str) -> SongSessionEditor:
        self._builder.set_notes(text)
        return self

    def set_folder_expanded(self, folder_name: str, *, expanded: bool) -> SongSessionEditor:
        self._builder.set_folder_expanded(folder_name, expanded=expanded)
        return self

    def register_audio_media(
        self,
        clip: SongClipSpec,
        *,
        media_id: str | None = None,
        document_path: str | None = None,
    ) -> SongSessionEditor:
        self._builder.register_audio_media(clip, media_id=media_id, document_path=document_path)
        return self

    def set_document_path(self, document_path: str | Path) -> SongSessionEditor:
        self._builder.set_document_path(str(document_path))
        return self

    def add_audio_track(
        self,
        name_or_spec: str | SongTrackSpec,
        *,
        format: str = "Stereo",
        volume_db: float = 0.0,
        pan: float = 0.0,
        input_gain_db: float = 0.0,
        output_name: str | None = None,
        vca_parent: str | None = None,
        color: str | None = None,
        parent_folder: str | None = None,
        clips: tuple[SongClipSpec, ...] = (),
        inserts: tuple[SongInsertSpec, ...] = (),
        sends: tuple[SongSendSpec, ...] = (),
        document_path: str | None = None,
    ) -> SongSessionEditor:
        if isinstance(name_or_spec, SongTrackSpec):
            spec = name_or_spec
        else:
            ch = SongChannelSpec(
                name=name_or_spec,
                kind="AudioTrackChannel",
                group_name="AudioTrack",
                format=format,
                volume_db=volume_db,
                pan=pan,
                input_gain_db=input_gain_db,
                color=color,
                output_name=output_name if output_name is not None else "Main",
                vca_parent=vca_parent,
                inserts=inserts,
                sends=sends,
            )
            spec = SongTrackSpec(
                name=name_or_spec,
                media_type="Audio",
                tag="MediaTrack",
                format=format,
                color=color,
                tempo_follow=0,
                parent_folder=parent_folder,
                clips=clips,
                channel=ch,
            )
        self._builder.add_audio_track(spec, output_name=output_name, document_path=document_path)
        return self

    def add_folder(
        self,
        name: str,
        *,
        bus_channel: SongChannelSpec | None = None,
        parent_folder: str | None = None,
        color: str | None = None,
        expanded: bool = True,
    ) -> SongSessionEditor:
        self._builder.add_folder(
            name,
            bus_channel=bus_channel,
            parent_folder=parent_folder,
            color=color,
            expanded=expanded,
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
    ) -> SongSessionEditor:
        bus = SongChannelSpec(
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
            bus_channel=bus,
            parent_folder=parent_folder,
            color=color,
            expanded=expanded,
        )

    def rename_track(self, old_name: str, new_name: str, *, rename_channel: bool = True) -> SongSessionEditor:
        self._builder.rename_track(old_name, new_name, rename_channel=rename_channel)
        return self

    def prune_empty_folders(
        self,
        *,
        prune_unused_folder_buses: bool = True,
        prune_orphan_downstream_buses: bool = True,
    ) -> SongSessionEditor:
        self._builder.prune_empty_folders(
            prune_unused_folder_buses=prune_unused_folder_buses,
            prune_orphan_downstream_buses=prune_orphan_downstream_buses,
        )
        return self

    def prune_orphan_buses(self) -> SongSessionEditor:
        self._builder.prune_orphan_buses()
        return self

    def prune_orphans(
        self,
        *,
        prune_unused_buses: bool = True,
        prune_unused_vcas: bool = True,
    ) -> SongSessionEditor:
        self._builder.prune_orphans(
            prune_unused_buses=prune_unused_buses,
            prune_unused_vcas=prune_unused_vcas,
        )
        return self

    def prune_unused_vcas(self) -> SongSessionEditor:
        self._builder.prune_unused_vcas()
        return self

    def set_transport(
        self,
        *,
        position_seconds: float | None = None,
        loop_start_seconds: float | None = None,
        loop_end_seconds: float | None = None,
        loop_active: bool | None = None,
    ) -> SongSessionEditor:
        self._builder.set_transport(
            position_seconds=position_seconds,
            loop_start_seconds=loop_start_seconds,
            loop_end_seconds=loop_end_seconds,
            loop_active=loop_active,
        )
        return self

    def set_session_audio_format(
        self,
        *,
        sample_rate: int | None = None,
        bit_depth: int | None = None,
    ) -> SongSessionEditor:
        """Update sample rate and/or bit depth across ``metainfo.xml`` and ``Song/song.xml``."""
        self._builder.set_session_audio_format(sample_rate=sample_rate, bit_depth=bit_depth)
        return self

    def reset_arrange_view_top(
        self,
        *,
        selected_track: int = 0,
        close_console: bool = True,
        reset_transport: bool = True,
    ) -> SongSessionEditor:
        """Reset Arrange view to Track #1 at top, Bar 1, and closed Console."""
        self._builder.reset_arrange_view_top(
            selected_track=selected_track,
            close_console=close_console,
            reset_transport=reset_transport,
        )
        return self

    def to_result(self, *, verify: bool = True) -> SongPatchResult:
        buf = SongBuffer.from_bytes(self._raw_bytes, source_path=self._source_path)
        result = self._builder.apply(buf)
        if verify:
            verify_song_round_trip(
                result.output_bytes,
                baseline_bytes=self._raw_bytes,
                changed_entries=result.changed_entries,
            )
        return result

    def to_bytes(self, *, verify: bool = True) -> bytes:
        return self.to_result(verify=verify).output_bytes

    def save(self, dest_path: str | Path, *, overwrite_source: bool = False, verify: bool = True) -> SongPatchResult:
        dst = Path(dest_path)
        if is_unsafe_local_path(dst):
            raise SongValidationError(f"Refusing to write unsafe or network path: {dst}")
        if not overwrite_source and self._source_path:
            src_res = Path(self._source_path).resolve(strict=False)
            if src_res == dst.resolve(strict=False):
                raise SongValidationError(
                    f"Refusing to overwrite source .song in place (pass overwrite_source=True): {dst}"
                )
        result = self.to_result(verify=verify)
        atomic_write_bytes(dst, result.output_bytes)
        return result
