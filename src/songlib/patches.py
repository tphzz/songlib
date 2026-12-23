"""Curated offline patching and zero-donor synthesis facade (L5)."""

from __future__ import annotations

from ._core.models import SongChannelPatch, SongPatchResult, SongPruneResult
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
    prune_empty_folders,
    prune_empty_folders_and_orphans,
    prune_orphan_buses,
    prune_unused_vcas,
    set_folder_expanded,
)
from ._writing.skeleton import build_song_bytes_from_spec, create_blank_song_bytes
from ._writing.specs import (
    SongChannelSpec,
    SongClipSpec,
    SongInsertSpec,
    SongMarkerSpec,
    SongSendSpec,
    SongSessionSpec,
    SongTrackSpec,
)
from .builder import SongSessionBuilder
from .editor import ChannelEditor, SongSessionEditor
from .patch_builder import SongPatchBuilder
from .writer import build_offline_song_bytes, write_offline_song

__all__ = [
    "ChannelEditor",
    "SongBuffer",
    "SongChannelPatch",
    "SongChannelSpec",
    "SongClipSpec",
    "SongInsertSpec",
    "SongMarkerSpec",
    "SongPatchBuilder",
    "SongPatchResult",
    "SongPruneResult",
    "SongSendSpec",
    "SongSessionBuilder",
    "SongSessionEditor",
    "SongSessionSpec",
    "SongTrackSpec",
    "add_audio_track",
    "add_folder",
    "add_midi_notes",
    "apply_channel_patches",
    "build_offline_song_bytes",
    "build_song_bytes_from_spec",
    "clear_hardware_input",
    "create_blank_song_bytes",
    "inject_insert_slot1",
    "inject_mixtool_trim",
    "patch_json_preset_param",
    "patch_xml_preset_attr",
    "prune_empty_folders",
    "prune_empty_folders_and_orphans",
    "prune_orphan_buses",
    "prune_unused_vcas",
    "quantize_midi_notes",
    "register_audio_media",
    "relink_media_clip",
    "relink_media_prefix",
    "rename_track",
    "replace_clappreset_state",
    "replace_vstpreset_chunk",
    "reset_arrange_view_top",
    "scale_midi_velocity",
    "set_automation_points",
    "set_document_path",
    "set_folder_expanded",
    "set_insert_bypass",
    "set_insert_disabled",
    "set_insert_preset",
    "set_metainfo_attr",
    "set_musicx_cc_envelope",
    "set_notes_text",
    "set_session_audio_format",
    "set_transport_state",
    "set_volume_automation_db",
    "set_vstpreset_state",
    "transpose_midi_notes",
    "write_offline_song",
]
