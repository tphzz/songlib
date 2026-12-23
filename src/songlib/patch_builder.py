"""Fluent declarative patch builder for offline ``.song`` edits (L4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ._core.models import (
    SongChannelPatch,
    SongEnvelopePoint,
    SongMidiNote,
    SongPatchResult,
)
from ._patching.document import SongBuffer
from ._patching.envelopes import set_automation_points, set_volume_automation_db
from ._patching.inserts import inject_insert_slot1, inject_mixtool_trim
from ._patching.mediapool import (
    register_audio_media,
    relink_media_clip,
    relink_media_prefix,
    set_document_path,
)
from ._patching.metadata import (
    reset_arrange_view_top,
    set_metainfo_attr,
    set_notes_text,
    set_session_audio_format,
    set_transport_state,
)
from ._patching.mixer import apply_channel_patches, clear_hardware_input, set_insert_bypass, set_insert_disabled
from ._patching.musicx import (
    add_midi_notes,
    quantize_midi_notes,
    scale_midi_velocity,
    set_musicx_cc_envelope,
    transpose_midi_notes,
)
from ._patching.presets import (
    patch_json_preset_param,
    patch_xml_preset_attr,
    replace_clappreset_state,
    replace_vstpreset_chunk,
    set_insert_preset,
    set_vstpreset_state,
)
from ._patching.track_creation import add_audio_track, add_folder, rename_track
from ._patching.tracks import (
    prune_empty_folders_and_orphans,
    prune_orphan_buses,
    prune_unused_vcas,
    set_folder_expanded,
)
from ._writing.specs import SongChannelSpec, SongClipSpec, SongInsertSpec, SongTrackSpec


@dataclass(frozen=True, slots=True)
class _Op:
    kind: str
    payload: dict[str, Any]


class SongPatchBuilder:
    """Chainable offline patch queue applied transactionally to a :class:`SongBuffer`."""

    def __init__(self) -> None:
        self._ops: list[_Op] = []

    def set_channel(
        self,
        selector: dict[str, Any],
        *,
        gain_linear: float | None = None,
        volume_db: float | None = None,
        pan: float | None = None,
        muted: bool | None = None,
        solo: bool | None = None,
        color: str | None = None,
        input_gain_db: float | None = None,
        invert_phase_l: bool | None = None,
        invert_phase_r: bool | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "channel",
                {
                    "patch": SongChannelPatch(
                        selector=dict(selector),
                        gain_linear=gain_linear,
                        volume_db=volume_db,
                        pan=pan,
                        muted=muted,
                        solo=solo,
                        color=color,
                        input_gain_db=input_gain_db,
                        invert_phase_l=invert_phase_l,
                        invert_phase_r=invert_phase_r,
                    )
                },
            )
        )
        return self

    def set_insert_bypass(
        self,
        selector: dict[str, Any],
        *,
        slot_name: str,
        bypassed: bool,
        post_fader: bool = False,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "insert_bypass",
                {"selector": dict(selector), "slot_name": slot_name, "bypassed": bypassed, "post_fader": post_fader},
            )
        )
        return self

    def set_insert_disabled(
        self,
        selector: dict[str, Any],
        *,
        slot_name: str,
        disabled: bool,
        post_fader: bool = False,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "insert_disabled",
                {"selector": dict(selector), "slot_name": slot_name, "disabled": disabled, "post_fader": post_fader},
            )
        )
        return self

    def inject_insert_slot1(
        self,
        selector: dict[str, Any],
        insert: SongInsertSpec,
        *,
        post_fader: bool = False,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("inject_insert_slot1", {"selector": dict(selector), "insert": insert, "post_fader": post_fader})
        )
        return self

    def inject_mixtool_trim(
        self,
        selector: dict[str, Any],
        *,
        gain_db: float = 0.0,
        invert_phase_l: bool = False,
        invert_phase_r: bool = False,
        bypassed: bool = False,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "inject_mixtool_trim",
                {
                    "selector": dict(selector),
                    "gain_db": gain_db,
                    "invert_phase_l": invert_phase_l,
                    "invert_phase_r": invert_phase_r,
                    "bypassed": bypassed,
                },
            )
        )
        return self

    def add_notes(self, entry_name: str, notes: Sequence[SongMidiNote]) -> SongPatchBuilder:
        self._ops.append(_Op("add_notes", {"entry_name": entry_name, "notes": tuple(notes)}))
        return self

    def transpose_notes(self, entry_name: str, semitones: int) -> SongPatchBuilder:
        self._ops.append(_Op("transpose_notes", {"entry_name": entry_name, "semitones": semitones}))
        return self

    def quantize_notes(
        self, entry_name: str, *, grid_beats: float = 0.25, strength: float = 1.0
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("quantize_notes", {"entry_name": entry_name, "grid_beats": grid_beats, "strength": strength})
        )
        return self

    def scale_velocity(self, entry_name: str, factor: float) -> SongPatchBuilder:
        self._ops.append(_Op("scale_velocity", {"entry_name": entry_name, "factor": factor}))
        return self

    def set_cc_envelope(
        self,
        entry_name: str,
        *,
        cc_number: int,
        points: Sequence[SongEnvelopePoint],
        title: str | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "cc_envelope",
                {"entry_name": entry_name, "cc_number": cc_number, "points": tuple(points), "title": title},
            )
        )
        return self

    def set_automation(
        self,
        entry_name: str,
        points: Sequence[SongEnvelopePoint],
        *,
        bipolar: bool | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(_Op("automation", {"entry_name": entry_name, "points": tuple(points), "bipolar": bipolar}))
        return self

    def set_volume_automation_db(
        self,
        entry_name: str,
        breakpoints_db: Sequence[tuple[float | None, float]],
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("volume_automation_db", {"entry_name": entry_name, "breakpoints_db": tuple(breakpoints_db)})
        )
        return self

    def replace_vstpreset_chunk(self, entry_name: str, *, chunk_id: str, new_data: bytes) -> SongPatchBuilder:
        self._ops.append(
            _Op("vstpreset_chunk", {"entry_name": entry_name, "chunk_id": chunk_id, "new_data": bytes(new_data)})
        )
        return self

    def set_vstpreset_state(
        self,
        entry_name: str,
        *,
        audio_component: bytes,
        edit_controller: bytes | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "vstpreset_state",
                {
                    "entry_name": entry_name,
                    "audio_component": bytes(audio_component),
                    "edit_controller": None if edit_controller is None else bytes(edit_controller),
                },
            )
        )
        return self

    def replace_clappreset_state(self, entry_name: str, *, state_bytes: bytes) -> SongPatchBuilder:
        self._ops.append(
            _Op("clappreset_state", {"entry_name": entry_name, "state_bytes": bytes(state_bytes)})
        )
        return self

    def set_insert_preset(
        self,
        selector: dict[str, Any],
        *,
        slot_name: str,
        preset_bytes: bytes,
        post_fader: bool = False,
        preset_path: str | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "insert_preset",
                {
                    "selector": dict(selector),
                    "slot_name": slot_name,
                    "preset_bytes": bytes(preset_bytes),
                    "post_fader": post_fader,
                    "preset_path": preset_path,
                },
            )
        )
        return self

    def patch_json_preset(self, entry_name: str, *, param_path: str, value: Any) -> SongPatchBuilder:
        self._ops.append(_Op("json_preset", {"entry_name": entry_name, "param_path": param_path, "value": value}))
        return self

    def patch_xml_preset(
        self, entry_name: str, *, attr_name: str, value: str, xid: str = "ParameterData"
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("xml_preset", {"entry_name": entry_name, "attr_name": attr_name, "value": value, "xid": xid})
        )
        return self

    def relink_clip(self, *, media_id: str, new_path: str) -> SongPatchBuilder:
        self._ops.append(_Op("relink_clip", {"media_id": media_id, "new_path": new_path}))
        return self

    def relink_prefix(self, *, old_prefix: str, new_prefix: str) -> SongPatchBuilder:
        self._ops.append(_Op("relink_prefix", {"old_prefix": old_prefix, "new_prefix": new_prefix}))
        return self

    def set_metainfo(self, attr_id: str, value: str) -> SongPatchBuilder:
        self._ops.append(_Op("metainfo", {"attr_id": attr_id, "value": value}))
        return self

    def set_notes(self, text: str) -> SongPatchBuilder:
        self._ops.append(_Op("notes", {"text": text}))
        return self

    def clear_hardware_input(self, selector: dict[str, Any]) -> SongPatchBuilder:
        self._ops.append(_Op("clear_hardware_input", {"selector": dict(selector)}))
        return self

    def register_audio_media(
        self,
        clip: SongClipSpec,
        *,
        media_id: str | None = None,
        document_path: str | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("register_audio_media", {"clip": clip, "media_id": media_id, "document_path": document_path})
        )
        return self

    def set_document_path(self, document_path: str) -> SongPatchBuilder:
        self._ops.append(_Op("set_document_path", {"document_path": document_path}))
        return self

    def add_audio_track(
        self,
        spec: SongTrackSpec,
        *,
        output_name: str | None = None,
        document_path: str | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("add_audio_track", {"spec": spec, "output_name": output_name, "document_path": document_path})
        )
        return self

    def add_folder(
        self,
        name: str,
        *,
        bus_channel: SongChannelSpec | None = None,
        parent_folder: str | None = None,
        color: str | None = None,
        expanded: bool = True,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "add_folder",
                {
                    "name": name,
                    "bus_channel": bus_channel,
                    "parent_folder": parent_folder,
                    "color": color,
                    "expanded": expanded,
                },
            )
        )
        return self

    def rename_track(self, old_name: str, new_name: str, *, rename_channel: bool = True) -> SongPatchBuilder:
        self._ops.append(
            _Op("rename_track", {"old_name": old_name, "new_name": new_name, "rename_channel": rename_channel})
        )
        return self

    def prune_unused_vcas(self) -> SongPatchBuilder:
        self._ops.append(_Op("prune_unused_vcas", {}))
        return self

    def set_folder_expanded(self, folder_name: str, *, expanded: bool) -> SongPatchBuilder:
        self._ops.append(_Op("folder_expanded", {"folder_name": folder_name, "expanded": expanded}))
        return self

    def prune_empty_folders(
        self,
        *,
        prune_unused_folder_buses: bool = True,
        prune_orphan_downstream_buses: bool = True,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "prune_empty_folders",
                {
                    "prune_unused_folder_buses": prune_unused_folder_buses,
                    "prune_orphan_downstream_buses": prune_orphan_downstream_buses,
                },
            )
        )
        return self

    def prune_orphan_buses(self) -> SongPatchBuilder:
        self._ops.append(_Op("prune_orphan_buses", {}))
        return self

    def prune_orphans(
        self,
        *,
        prune_unused_buses: bool = True,
        prune_unused_vcas: bool = True,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "prune_orphans",
                {"prune_unused_buses": prune_unused_buses, "prune_unused_vcas": prune_unused_vcas},
            )
        )
        return self

    def set_transport(
        self,
        *,
        position_seconds: float | None = None,
        loop_start_seconds: float | None = None,
        loop_end_seconds: float | None = None,
        loop_active: bool | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "transport",
                {
                    "position_seconds": position_seconds,
                    "loop_start_seconds": loop_start_seconds,
                    "loop_end_seconds": loop_end_seconds,
                    "loop_active": loop_active,
                },
            )
        )
        return self

    def set_session_audio_format(
        self,
        *,
        sample_rate: int | None = None,
        bit_depth: int | None = None,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op("session_audio_format", {"sample_rate": sample_rate, "bit_depth": bit_depth})
        )
        return self

    def reset_arrange_view_top(
        self,
        *,
        selected_track: int = 0,
        close_console: bool = True,
        reset_transport: bool = True,
    ) -> SongPatchBuilder:
        self._ops.append(
            _Op(
                "reset_arrange_view_top",
                {
                    "selected_track": selected_track,
                    "close_console": close_console,
                    "reset_transport": reset_transport,
                },
            )
        )
        return self

    def apply(self, buf: SongBuffer) -> SongPatchResult:
        """Execute all queued operations against *buf* and return a :class:`SongPatchResult`."""
        counts: dict[str, int] = {}
        for op in self._ops:
            self._apply_op(buf, op, counts)
        return SongPatchResult(
            output_bytes=buf.to_bytes(),
            changed_entries=buf.changed_entries,
            summary=counts,
        )

    @staticmethod
    def _apply_op(buf: SongBuffer, op: _Op, counts: dict[str, int]) -> None:
        p = op.payload
        if op.kind == "channel":
            counts["channels_modified"] = counts.get("channels_modified", 0) + apply_channel_patches(buf, (p["patch"],))
        elif op.kind == "insert_bypass":
            counts["inserts_toggled"] = counts.get("inserts_toggled", 0) + set_insert_bypass(
                buf, p["selector"], slot_name=p["slot_name"], bypassed=p["bypassed"], post_fader=p["post_fader"]
            )
        elif op.kind == "insert_disabled":
            counts["inserts_disabled_toggled"] = counts.get("inserts_disabled_toggled", 0) + set_insert_disabled(
                buf, p["selector"], slot_name=p["slot_name"], disabled=p["disabled"], post_fader=p["post_fader"]
            )
        elif op.kind == "inject_insert_slot1":
            counts["inserts_injected"] = counts.get("inserts_injected", 0) + inject_insert_slot1(
                buf, p["selector"], p["insert"], post_fader=p["post_fader"]
            )
        elif op.kind == "inject_mixtool_trim":
            counts["inserts_injected"] = counts.get("inserts_injected", 0) + inject_mixtool_trim(
                buf,
                p["selector"],
                gain_db=p["gain_db"],
                invert_phase_l=p["invert_phase_l"],
                invert_phase_r=p["invert_phase_r"],
                bypassed=p["bypassed"],
            )
        elif op.kind == "clear_hardware_input":
            counts["inputs_cleared"] = counts.get("inputs_cleared", 0) + clear_hardware_input(buf, p["selector"])
        elif op.kind == "register_audio_media":
            register_audio_media(buf, p["clip"], media_id=p["media_id"], document_path=p["document_path"])
            counts["clips_registered"] = counts.get("clips_registered", 0) + 1
        elif op.kind == "set_document_path":
            set_document_path(buf, p["document_path"])
        elif op.kind == "add_audio_track":
            add_audio_track(buf, p["spec"], output_name=p["output_name"], document_path=p["document_path"])
            counts["tracks_added"] = counts.get("tracks_added", 0) + 1
        elif op.kind == "add_folder":
            add_folder(
                buf,
                p["name"],
                bus_channel=p["bus_channel"],
                parent_folder=p["parent_folder"],
                color=p["color"],
                expanded=p["expanded"],
            )
            counts["folders_added"] = counts.get("folders_added", 0) + 1
        elif op.kind == "rename_track":
            counts["tracks_renamed"] = counts.get("tracks_renamed", 0) + rename_track(
                buf, p["old_name"], p["new_name"], rename_channel=p["rename_channel"]
            )
        elif op.kind == "folder_expanded":
            counts["folders_toggled"] = counts.get("folders_toggled", 0) + set_folder_expanded(
                buf, p["folder_name"], expanded=p["expanded"]
            )
        elif SongPatchBuilder._apply_prune_op(buf, op, counts):
            return
        else:
            SongPatchBuilder._apply_media_or_midi_op(buf, op, counts)

    @staticmethod
    def _apply_prune_op(buf: SongBuffer, op: _Op, counts: dict[str, int]) -> bool:
        p = op.payload
        if op.kind == "prune_unused_vcas":
            pruned_v = prune_unused_vcas(buf)
            counts["vcas_pruned"] = counts.get("vcas_pruned", 0) + len(pruned_v)
            return True
        if op.kind == "prune_empty_folders":
            res = prune_empty_folders_and_orphans(
                buf,
                prune_unused_buses=p["prune_unused_folder_buses"],
                prune_orphan_downstream_buses=p.get("prune_orphan_downstream_buses", True),
                prune_unused_vcas=False,
            )
            counts["folders_pruned"] = counts.get("folders_pruned", 0) + len(res.folders_removed)
            counts["buses_pruned"] = counts.get("buses_pruned", 0) + len(res.buses_removed)
            return True
        if op.kind == "prune_orphan_buses":
            pruned_b = prune_orphan_buses(buf)
            counts["buses_pruned"] = counts.get("buses_pruned", 0) + len(pruned_b)
            return True
        if op.kind == "prune_orphans":
            res = prune_empty_folders_and_orphans(
                buf,
                prune_unused_buses=p["prune_unused_buses"],
                prune_unused_vcas=p["prune_unused_vcas"],
            )
            counts["folders_pruned"] = counts.get("folders_pruned", 0) + len(res.folders_removed)
            counts["buses_pruned"] = counts.get("buses_pruned", 0) + len(res.buses_removed)
            counts["vcas_pruned"] = counts.get("vcas_pruned", 0) + len(res.vcas_removed)
            return True
        return False

    @staticmethod
    def _apply_preset_op(buf: SongBuffer, op: _Op, counts: dict[str, int]) -> bool:
        p = op.payload
        if op.kind == "vstpreset_chunk":
            replace_vstpreset_chunk(buf, p["entry_name"], chunk_id=p["chunk_id"], new_data=p["new_data"])
        elif op.kind == "vstpreset_state":
            set_vstpreset_state(
                buf,
                p["entry_name"],
                audio_component=p["audio_component"],
                edit_controller=p["edit_controller"],
            )
        elif op.kind == "clappreset_state":
            replace_clappreset_state(buf, p["entry_name"], state_bytes=p["state_bytes"])
        elif op.kind == "insert_preset":
            counts["presets_updated"] = counts.get("presets_updated", 0) + set_insert_preset(
                buf,
                p["selector"],
                slot_name=p["slot_name"],
                preset_bytes=p["preset_bytes"],
                post_fader=p["post_fader"],
                preset_path=p["preset_path"],
            )
        elif op.kind == "json_preset":
            patch_json_preset_param(buf, p["entry_name"], param_path=p["param_path"], value=p["value"])
        elif op.kind == "xml_preset":
            patch_xml_preset_attr(buf, p["entry_name"], attr_name=p["attr_name"], value=p["value"], xid=p["xid"])
        else:
            return False
        return True

    @staticmethod
    def _apply_media_or_midi_op(buf: SongBuffer, op: _Op, counts: dict[str, int]) -> None:
        if SongPatchBuilder._apply_preset_op(buf, op, counts):
            return
        p = op.payload
        if op.kind == "add_notes":
            counts["notes_added"] = counts.get("notes_added", 0) + add_midi_notes(buf, p["entry_name"], p["notes"])
        elif op.kind == "transpose_notes":
            counts["notes_transposed"] = counts.get("notes_transposed", 0) + transpose_midi_notes(
                buf, p["entry_name"], p["semitones"]
            )
        elif op.kind == "quantize_notes":
            counts["notes_quantized"] = counts.get("notes_quantized", 0) + quantize_midi_notes(
                buf, p["entry_name"], grid_beats=p["grid_beats"], strength=p["strength"]
            )
        elif op.kind == "scale_velocity":
            counts["velocities_scaled"] = counts.get("velocities_scaled", 0) + scale_midi_velocity(
                buf, p["entry_name"], p["factor"]
            )
        elif op.kind == "cc_envelope":
            set_musicx_cc_envelope(buf, p["entry_name"], cc_number=p["cc_number"], points=p["points"], title=p["title"])
        elif op.kind == "automation":
            set_automation_points(buf, p["entry_name"], p["points"], bipolar=p["bipolar"])
        elif op.kind == "volume_automation_db":
            set_volume_automation_db(buf, p["entry_name"], p["breakpoints_db"])
        elif op.kind == "relink_clip":
            relink_media_clip(buf, media_id=p["media_id"], new_path=p["new_path"])
        elif op.kind == "relink_prefix":
            counts["urls_relinked"] = counts.get("urls_relinked", 0) + relink_media_prefix(
                buf, old_prefix=p["old_prefix"], new_prefix=p["new_prefix"]
            )
        elif op.kind == "metainfo":
            set_metainfo_attr(buf, p["attr_id"], p["value"])
        elif op.kind == "notes":
            set_notes_text(buf, p["text"])
        elif op.kind == "transport":
            set_transport_state(buf, **p)
        elif op.kind == "session_audio_format":
            set_session_audio_format(buf, **p)
        elif op.kind == "reset_arrange_view_top":
            res = reset_arrange_view_top(buf, **p)
            counts["view_entries_reset"] = counts.get("view_entries_reset", 0) + sum(1 for v in res.values() if v)
