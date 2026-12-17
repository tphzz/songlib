"""Zero-donor ``.song`` archive synthesizer (L2W)."""

from __future__ import annotations

import io
import zipfile

from .._core.archive import normalize_zip_member_name
from .specs import SongChannelSpec, SongClipSpec, SongSessionSpec
from .xml_builders import (
    build_audiomixer_xml,
    build_editgroupmanager_xml,
    build_mediapool_xml,
    build_metainfo_xml,
    build_notepad_xml,
    build_settings_xml,
    build_song_xml,
    build_transport_panel_xml,
    build_transport_xml,
    deterministic_uid,
    resolve_insert_preset_path,
)


def _collect_channel_presets(
    ch_spec: SongChannelSpec,
    preset_entries: dict[str, bytes],
    used_paths: set[str],
) -> None:
    if ch_spec.kind in ("AudioVCAChannel", "VCAChannel"):
        return
    for subset in (
        [i for i in ch_spec.inserts if not i.post_fader],
        [i for i in ch_spec.inserts if i.post_fader],
    ):
        for slot_idx, ins in enumerate(subset, start=1):
            ppath = resolve_insert_preset_path(ch_spec.name, slot_idx, ins, used_paths=used_paths)
            if ppath and ins.preset_bytes is not None:
                preset_entries[normalize_zip_member_name(ppath)] = ins.preset_bytes


def _register_track_clips(
    trk_name: str,
    clips: tuple[SongClipSpec, ...],
    clips_flat: list[tuple[str, SongClipSpec]],
    clip_ids_by_path: dict[str, str],
    clip_use_counts: dict[str, int],
) -> list[str]:
    t_ids: list[str] = []
    for c_idx, clip in enumerate(clips):
        path_key = clip.file_path.replace("\\", "/").lower()
        if path_key in clip_ids_by_path:
            mid = clip_ids_by_path[path_key]
            clip_use_counts[mid] = clip_use_counts.get(mid, 1) + 1
        else:
            mid = deterministic_uid("media", f"{trk_name}:{clip.name}:{c_idx}", len(clips_flat))
            clip_ids_by_path[path_key] = mid
            clip_use_counts[mid] = 1
            clips_flat.append((mid, clip))
        t_ids.append(mid)
    return t_ids


def build_song_bytes_from_spec(spec: SongSessionSpec) -> bytes:
    """Synthesize a complete, self-consistent ``.song`` ZIP archive from *spec* with zero donors."""
    spec.validate()
    channels: list[tuple[SongChannelSpec, str]] = []
    track_channel_uids: dict[int, str] = {}
    clips_flat: list[tuple[str, SongClipSpec]] = []
    clip_ids_by_path: dict[str, str] = {}
    clip_use_counts: dict[str, int] = {}
    clip_ids_by_track: dict[int, list[str]] = {}
    preset_entries: dict[str, bytes] = {}
    used_preset_paths: set[str] = set()

    for idx, trk in enumerate(spec.tracks):
        if trk.tag != "FolderTrack" or trk.channel is not None:
            ch_spec = trk.channel or SongChannelSpec(
                name=trk.name,
                kind="AudioSynthChannel" if trk.media_type.lower() == "music" else "AudioTrackChannel",
                format=trk.format,
                color=trk.color,
            )
            uid = ch_spec.uid or deterministic_uid("channel", ch_spec.name, len(channels))
            channels.append((ch_spec, uid))
            track_channel_uids[idx] = uid
        if trk.clips:
            clip_ids_by_track[idx] = _register_track_clips(
                trk.name, trk.clips, clips_flat, clip_ids_by_path, clip_use_counts
            )

    for ch_spec in spec.extra_channels:
        uid = ch_spec.uid or deterministic_uid("channel", ch_spec.name, len(channels))
        channels.append((ch_spec, uid))

    if not any(ch.kind == "AudioOutputChannel" for ch, _ in channels):
        main_spec = SongChannelSpec(
            name="Main",
            kind="AudioOutputChannel",
            group_name="AudioOutput",
            format="Stereo",
            output_name="",
        )
        channels.append((main_spec, deterministic_uid("channel", "Main", len(channels))))

    grouped: dict[str, list[SongChannelSpec]] = {}
    for ch_spec, _uid in channels:
        grouped.setdefault(ch_spec.group_name or "Audio", []).append(ch_spec)
    for members in grouped.values():
        for ch_spec in members:
            _collect_channel_presets(ch_spec, preset_entries, used_preset_paths)

    entries: dict[str, bytes] = {
        "metainfo.xml": build_metainfo_xml(spec),
        "notes.txt": spec.notes_text.encode("utf-8"),
        "settings.xml": build_settings_xml(),
        "notepad.xml": build_notepad_xml(channels),
        "Song/song.xml": build_song_xml(spec, track_channel_uids, clip_ids_by_track),
        "Song/mediapool.xml": build_mediapool_xml(
            clips_flat, document_path=spec.document_path, use_counts=clip_use_counts
        ),
        "Devices/audiomixer.xml": build_audiomixer_xml(channels),
        "Devices/transportdevice.xml": build_transport_xml(),
        "Devices/transportpanel.xml": build_transport_panel_xml(),
        "Devices/editgroupmanager.xml": build_editgroupmanager_xml(),
    }
    entries.update(preset_entries)
    for extra_name, extra_payload in spec.extra_entries.items():
        entries[normalize_zip_member_name(extra_name)] = extra_payload

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, payload in sorted(entries.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, payload)
    return buf.getvalue()


def create_blank_song_bytes(
    *,
    title: str = "Untitled Song",
    sample_rate: int = 48000,
    bit_depth: int = 24,
    tempo_bpm: float = 120.0,
    time_sig_num: int = 4,
    time_sig_den: int = 4,
    generator: str = "Studio Pro/8.2.2.115879",
) -> bytes:
    """Synthesize a clean blank ``.song`` archive with a Main output channel and zero donors."""
    spec = SongSessionSpec(
        title=title,
        sample_rate=sample_rate,
        bit_depth=bit_depth,
        tempo_bpm=tempo_bpm,
        time_sig_num=time_sig_num,
        time_sig_den=time_sig_den,
        generator=generator,
    )
    return build_song_bytes_from_spec(spec)
