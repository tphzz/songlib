"""Surgical track, folder, and VCA lifecycle patching on ``Song/song.xml`` and ``Devices/audiomixer.xml`` (L3)."""

from __future__ import annotations

import re

from .._core.models import SongCorruptFileError, SongNotFoundError, SongPruneResult
from .._core.xml_codec import (
    coalesce_spans,
    expand_self_closing_block,
    extract_xml_attr,
    find_all_balanced_blocks,
    find_balanced_blocks,
    iter_direct_child_blocks,
    replace_spans,
    set_xml_attr,
)
from .document import SongBuffer
from .mixer import extract_direct_channel_uid, find_channel_blocks

_SONG_XML_ENTRY = "Song/song.xml"
_AUDIOMIXER_ENTRY = "Devices/audiomixer.xml"
_MIXERCONSOLE_ENTRY = "Devices/mixerconsole.xml"
_NOTEPAD_ENTRY = "notepad.xml"
_GROUP_BUS_TAGS: frozenset[str] = frozenset({"AudioGroupChannel", "BusChannel"})
_VCA_CONNECTION_XIDS: frozenset[str] = frozenset({"vcaTarget", "vca", "vcaChannel"})
_EMPTY_ATTRS_TAG_RE = re.compile(r'^<Attributes\s+x:id=["\']attributes["\']\s*/>$')
_TRACK_TAGS: tuple[str, ...] = (
    "FolderTrack",
    "MediaTrack",
    "SynthTrack",
    "MarkerTrack",
    "ArrangerTrack",
    "ChordTrack",
    "LyricsTrack",
    "VideoTrack",
)


def _direct_folder_channel_uid(block_text: str, open_tag: str) -> str | None:
    for _s, _e, _tag, child_ot in iter_direct_child_blocks(block_text, open_tag, "UID"):
        if extract_xml_attr(child_ot, "x:id") == "channelID":
            uid = extract_xml_attr(child_ot, "uid")
            if uid:
                return uid.strip()
    attr_uid = extract_xml_attr(open_tag, "channelID")
    return attr_uid.strip() if attr_uid and attr_uid.strip() else None


def _folder_has_nested_tracks(block_text: str, open_tag: str) -> bool:
    if open_tag.endswith("/>"):
        return False
    inner = block_text[len(open_tag) :]
    close_idx = inner.rfind("</FolderTrack>")
    if close_idx >= 0:
        inner = inner[:close_idx]
    for tag in _TRACK_TAGS:
        if find_all_balanced_blocks(inner, tag):
            return True
    return False


def _folder_expanded_edit(
    xml_text: str,
    start: int,
    end: int,
    open_tag: str,
    *,
    expanded: bool,
) -> tuple[int, int, str] | None:
    block = xml_text[start:end]
    direct_attrs = [
        (cs, ce, c_ot)
        for cs, ce, _ctag, c_ot in iter_direct_child_blocks(block, open_tag, "Attributes")
        if extract_xml_attr(c_ot, "x:id") == "attributes"
    ]
    if expanded:
        if direct_attrs:
            cs, _ce, c_ot = direct_attrs[0]
            return start + cs, start + cs + len(c_ot), set_xml_attr(c_ot, "expanded", "1")
        attr_line = '\t<Attributes x:id="attributes" expanded="1"/>\r\n'
        if open_tag.endswith("/>"):
            return start, end, expand_self_closing_block(open_tag, attr_line)
        close_idx = block.rfind("</FolderTrack>")
        if close_idx < 0:
            raise SongCorruptFileError("Malformed <FolderTrack> missing closing </FolderTrack>")
        return start + close_idx, start + close_idx, attr_line

    if not direct_attrs:
        return None
    cs, ce, c_ot = direct_attrs[0]
    new_tag = set_xml_attr(c_ot, "expanded", None)
    if _EMPTY_ATTRS_TAG_RE.match(new_tag.strip()):
        return start + cs, start + ce, ""
    return start + cs, start + cs + len(c_ot), new_tag


def set_folder_expanded(buf: SongBuffer, folder_name: str, *, expanded: bool) -> int:
    """Expand or collapse matching ``FolderTrack`` element(s) in ``Song/song.xml``."""
    if not buf.has_entry(_SONG_XML_ENTRY):
        raise SongNotFoundError(f"Missing {_SONG_XML_ENTRY} in archive")
    xml_text = buf.read_text(_SONG_XML_ENTRY)
    needle = folder_name.lower()
    matched = [
        (s, e, ot)
        for s, e, ot in find_all_balanced_blocks(xml_text, "FolderTrack")
        if (extract_xml_attr(ot, "name") or "").lower() == needle
    ]
    if not matched:
        raise SongNotFoundError(f"FolderTrack not found: {folder_name!r}")
    edits: list[tuple[int, int, str]] = []
    for s, e, ot in matched:
        edit = _folder_expanded_edit(xml_text, s, e, ot, expanded=expanded)
        if edit is not None:
            edits.append(edit)
    if edits:
        buf.write_text(_SONG_XML_ENTRY, replace_spans(xml_text, coalesce_spans(edits)))
    return len(matched)


def _strip_notepad_and_console_ids(buf: SongBuffer, ids: set[str]) -> None:
    ids_lc = {u.strip().lower() for u in ids if u and u.strip()}
    if not ids_lc:
        return
    if buf.has_entry(_NOTEPAD_ENTRY):
        np_text = buf.read_text(_NOTEPAD_ENTRY)
        edits = [
            (s, e, "")
            for s, e, ot in find_balanced_blocks(np_text, "NotepadItem")
            if (extract_xml_attr(ot, "id") or "").strip().lower() in ids_lc
        ]
        if edits:
            buf.write_text(_NOTEPAD_ENTRY, replace_spans(np_text, coalesce_spans(edits)))
    if buf.has_entry(_MIXERCONSOLE_ENTRY):
        mc_text = buf.read_text(_MIXERCONSOLE_ENTRY)
        hex_ids = {u.strip("{}").replace("-", "").upper() for u in ids_lc}
        mc_edits: list[tuple[int, int, str]] = []
        for s, e, ot in find_all_balanced_blocks(mc_text, "Section"):
            if (extract_xml_attr(ot, "path") or "").strip().upper() in hex_ids:
                mc_edits.append((s, e, ""))
        for s, e, ot in find_all_balanced_blocks(mc_text, "UID"):
            if (extract_xml_attr(ot, "uid") or "").strip().lower() in ids_lc:
                mc_edits.append((s, e, ""))
        cleaned = coalesce_spans(mc_edits)
        if cleaned:
            buf.write_text(_MIXERCONSOLE_ENTRY, replace_spans(mc_text, cleaned))


def _surviving_song_channel_uids(buf: SongBuffer) -> set[str]:
    if not buf.has_entry(_SONG_XML_ENTRY):
        return set()
    xml_text = buf.read_text(_SONG_XML_ENTRY)
    uids: set[str] = set()
    for _s, _e, ot in find_all_balanced_blocks(xml_text, "UID"):
        if extract_xml_attr(ot, "x:id") == "channelID":
            uid = extract_xml_attr(ot, "uid")
            if uid and uid.strip():
                uids.add(uid.strip().lower())
    for tag in _TRACK_TAGS:
        for _s, _e, ot in find_all_balanced_blocks(xml_text, tag):
            attr_uid = extract_xml_attr(ot, "channelID")
            if attr_uid and attr_uid.strip():
                uids.add(attr_uid.strip().lower())
    return uids


def _extract_audio_connection_targets(block_text: str) -> tuple[set[str], set[str]]:
    uids: set[str] = set()
    names: set[str] = set()
    for _s, _e, ot in find_all_balanced_blocks(block_text, "Connection"):
        if extract_xml_attr(ot, "x:id") in _VCA_CONNECTION_XIDS:
            continue
        oid = extract_xml_attr(ot, "objectID")
        base_uid = oid.split("/", 1)[0].strip() if oid else ""
        if base_uid:
            uids.add(base_uid.lower())
            continue
        fname = extract_xml_attr(ot, "friendlyName")
        if fname and fname.strip():
            names.add(fname.strip().lower())
    return uids, names


def _referenced_audio_targets(buf: SongBuffer) -> tuple[set[str], set[str]]:
    ref_uids = _surviving_song_channel_uids(buf)
    ref_names: set[str] = set()
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return ref_uids, ref_names
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    for s, e, _tag, _ot in find_channel_blocks(xml_text):
        u, n = _extract_audio_connection_targets(xml_text[s:e])
        ref_uids.update(u)
        ref_names.update(n)
    return ref_uids, ref_names


def _referenced_mixer_targets(buf: SongBuffer) -> tuple[set[str], set[str]]:
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return set(), set()
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    ref_uids: set[str] = set()
    ref_names: set[str] = set()
    for _s, _e, ot in find_all_balanced_blocks(xml_text, "Connection"):
        oid = extract_xml_attr(ot, "objectID")
        base_uid = oid.split("/", 1)[0].strip() if oid else ""
        if base_uid:
            ref_uids.add(base_uid.lower())
            continue
        fname = extract_xml_attr(ot, "friendlyName")
        if fname and fname.strip():
            ref_names.add(fname.strip().lower())
    for _s, _e, ot in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(ot, "x:id") in ("vca", "vcaChannel"):
            oid = extract_xml_attr(ot, "objectID")
            base_uid = oid.split("/", 1)[0].strip() if oid else ""
            if base_uid:
                ref_uids.add(base_uid.lower())
                continue
            fname = extract_xml_attr(ot, "friendlyName")
            if fname and fname.strip():
                ref_names.add(fname.strip().lower())
    for _s, _e, _tag, ot in find_channel_blocks(xml_text):
        vca_attr = extract_xml_attr(ot, "vca")
        if vca_attr and vca_attr.strip():
            ref_names.add(vca_attr.strip().lower())
    return ref_uids, ref_names


def _collect_group_bus_candidates(buf: SongBuffer) -> tuple[set[str], set[str]]:
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return set(), set()
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    uids: set[str] = set()
    names: set[str] = set()
    for s, e, tag, ot in find_channel_blocks(xml_text):
        if tag not in _GROUP_BUS_TAGS:
            continue
        uid = extract_direct_channel_uid(xml_text[s:e], ot)
        if uid and uid.strip():
            uids.add(uid.strip().lower())
        else:
            lbl = (extract_xml_attr(ot, "label") or extract_xml_attr(ot, "name") or "").strip().lower()
            if lbl:
                names.add(lbl)
    return uids, names


def _prune_candidate_buses_fixed_point(
    buf: SongBuffer,
    candidate_bus_uids: set[str],
    *,
    candidate_bus_names: set[str] | None = None,
    cascade_downstream: bool = True,
) -> tuple[set[str], tuple[str, ...]]:
    dropped_uids: set[str] = set()
    dropped_names: list[str] = []
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return dropped_uids, ()
    rem_uids = {u.strip().lower() for u in candidate_bus_uids if u and u.strip()}
    rem_names = {n.strip().lower() for n in (candidate_bus_names or set()) if n and n.strip()}
    while rem_uids or rem_names:
        ref_uids, ref_names = _referenced_audio_targets(buf)
        xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
        drop_spans: list[tuple[int, int, str]] = []
        pass_uids: set[str] = set()
        pass_names: set[str] = set()
        next_uids: set[str] = set()
        next_names: set[str] = set()
        for s, e, tag, ot in find_channel_blocks(xml_text):
            if tag not in _GROUP_BUS_TAGS:
                continue
            blk = xml_text[s:e]
            uid_raw = extract_direct_channel_uid(blk, ot)
            uid_lc = uid_raw.strip().lower() if uid_raw else ""
            label_raw = extract_xml_attr(ot, "label") or ""
            name_raw = extract_xml_attr(ot, "name") or ""
            label_lc, name_lc = label_raw.strip().lower(), name_raw.strip().lower()
            is_cand = (
                (bool(uid_lc) and uid_lc in rem_uids)
                or (bool(label_lc) and label_lc in rem_names)
                or (bool(name_lc) and name_lc in rem_names)
            )
            if not is_cand:
                continue
            if (uid_lc and uid_lc in ref_uids) or (label_lc and label_lc in ref_names) or (name_lc and name_lc in ref_names):
                continue
            drop_spans.append((s, e, ""))
            if uid_lc:
                dropped_uids.add(uid_lc)
                pass_uids.add(uid_lc)
            dropped_names.append(label_raw or name_raw or uid_raw)
            if label_lc:
                pass_names.add(label_lc)
            if name_lc:
                pass_names.add(name_lc)
            if cascade_downstream:
                du, dn = _extract_audio_connection_targets(blk)
                next_uids.update(du)
                next_names.update(dn)
        if not drop_spans:
            break
        buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, coalesce_spans(drop_spans)))
        rem_uids = (rem_uids - pass_uids) | (next_uids - dropped_uids)
        rem_names = (rem_names - pass_names) | next_names
    return dropped_uids, tuple(dropped_names)


def _prune_empty_folders_detailed(
    buf: SongBuffer,
    *,
    prune_unused_folder_buses: bool = True,
    prune_orphan_downstream_buses: bool = True,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not buf.has_entry(_SONG_XML_ENTRY):
        raise SongNotFoundError(f"Missing {_SONG_XML_ENTRY} in archive")
    xml_text = buf.read_text(_SONG_XML_ENTRY)
    pruned_names: list[str] = []
    pruned_track_ids: set[str] = set()
    candidate_bus_uids: set[str] = set()

    while True:
        parent_refs: set[str] = set()
        for tag in _TRACK_TAGS:
            for _s, _e, ot in find_all_balanced_blocks(xml_text, tag):
                pf = extract_xml_attr(ot, "parentFolder")
                if pf:
                    parent_refs.add(pf)

        edits: list[tuple[int, int, str]] = []
        folders = find_all_balanced_blocks(xml_text, "FolderTrack")
        folders.sort(key=lambda item: (item[1] - item[0], item[0]))
        for s, e, ot in folders:
            tid = extract_xml_attr(ot, "trackID") or ""
            if tid and tid in parent_refs:
                continue
            blk = xml_text[s:e]
            if _folder_has_nested_tracks(blk, ot):
                continue
            pruned_names.append(extract_xml_attr(ot, "name") or tid)
            if tid:
                pruned_track_ids.add(tid)
            cuid = _direct_folder_channel_uid(blk, ot)
            if cuid:
                candidate_bus_uids.add(cuid)
            edits.append((s, e, ""))
        if not edits:
            break
        xml_text = replace_spans(xml_text, coalesce_spans(edits))

    pruned_buses: tuple[str, ...] = ()
    if pruned_names:
        buf.write_text(_SONG_XML_ENTRY, xml_text)
        drop_uids: set[str] = set()
        if prune_unused_folder_buses:
            drop_uids, pruned_buses = _prune_candidate_buses_fixed_point(
                buf,
                candidate_bus_uids,
                cascade_downstream=prune_orphan_downstream_buses,
            )
        _strip_notepad_and_console_ids(buf, pruned_track_ids | drop_uids)
    return tuple(pruned_names), pruned_buses


def prune_empty_folders(
    buf: SongBuffer,
    *,
    prune_unused_folder_buses: bool = True,
    prune_orphan_downstream_buses: bool = True,
) -> tuple[str, ...]:
    """Recursively remove ``FolderTrack`` elements (flat or nested) that have zero child tracks.

    When *prune_unused_folder_buses* is True, any linked bus channel (``AudioGroupChannel`` /
    ``BusChannel``) not targeted by any remaining channel destination/send is also removed.
    When *prune_orphan_downstream_buses* is also True, bus pruning cascades downstream through
    standalone group/bus channels orphaned by the deleted folder buses while preserving FX
    channels (``AudioEffectChannel`` / ``FXChannel``) and outputs (``AudioOutputChannel``).
    """
    folders, _buses = _prune_empty_folders_detailed(
        buf,
        prune_unused_folder_buses=prune_unused_folder_buses,
        prune_orphan_downstream_buses=prune_orphan_downstream_buses,
    )
    return folders


def prune_orphan_buses(
    buf: SongBuffer,
    *,
    candidate_bus_uids: set[str] | None = None,
    candidate_bus_names: set[str] | None = None,
) -> tuple[str, ...]:
    """Iteratively remove unreferenced ``AudioGroupChannel`` / ``BusChannel`` buses to a fixed point.

    Preserves buses linked to surviving tracks/folders in ``Song/song.xml``, buses fed by
    remaining mixer outputs or sends, FX channels, and output channels.
    """
    if candidate_bus_uids is None and candidate_bus_names is None:
        seed_uids, seed_names = _collect_group_bus_candidates(buf)
    else:
        seed_uids = set(candidate_bus_uids or set())
        seed_names = set(candidate_bus_names or set())
    drop_uids, dropped_names = _prune_candidate_buses_fixed_point(
        buf,
        seed_uids,
        candidate_bus_names=seed_names,
        cascade_downstream=True,
    )
    if drop_uids:
        _strip_notepad_and_console_ids(buf, drop_uids)
    return dropped_names


def prune_empty_folders_and_orphans(
    buf: SongBuffer,
    *,
    prune_unused_buses: bool = True,
    prune_orphan_downstream_buses: bool | None = None,
    prune_unused_vcas: bool = True,
) -> SongPruneResult:
    """Prune empty folders, cascading orphaned downstream group buses, and unused VCAs."""
    cascade = prune_unused_buses if prune_orphan_downstream_buses is None else prune_orphan_downstream_buses
    folders, buses = _prune_empty_folders_detailed(
        buf,
        prune_unused_folder_buses=prune_unused_buses,
        prune_orphan_downstream_buses=cascade,
    )
    vcas = _prune_unused_vcas_impl(buf) if prune_unused_vcas else ()
    return SongPruneResult(folders_removed=folders, buses_removed=buses, vcas_removed=vcas)


def _prune_unused_vcas_impl(buf: SongBuffer) -> tuple[str, ...]:
    """Recursively remove ``AudioVCAChannel`` / ``VCAChannel`` elements with zero controlled channels."""
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return ()
    pruned_labels: list[str] = []
    pruned_uids: set[str] = set()
    while True:
        xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
        ref_uids, ref_names = _referenced_mixer_targets(buf)
        drop_spans: list[tuple[int, int, str]] = []
        for s, e, tag, ot in find_channel_blocks(xml_text):
            if tag not in ("AudioVCAChannel", "VCAChannel"):
                continue
            uid = extract_direct_channel_uid(xml_text[s:e], ot)
            uid_lc = uid.strip().lower() if uid else ""
            label = extract_xml_attr(ot, "label") or extract_xml_attr(ot, "name") or uid
            name = extract_xml_attr(ot, "name") or ""
            if (uid_lc and uid_lc in ref_uids) or (label and label.strip().lower() in ref_names) or (name and name.strip().lower() in ref_names):
                continue
            if uid_lc:
                pruned_uids.add(uid_lc)
            pruned_labels.append(label)
            drop_spans.append((s, e, ""))
        if not drop_spans:
            break
        buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, coalesce_spans(drop_spans)))
    if pruned_uids:
        _strip_notepad_and_console_ids(buf, pruned_uids)
    return tuple(pruned_labels)


def prune_unused_vcas(buf: SongBuffer) -> tuple[str, ...]:
    """Recursively remove ``AudioVCAChannel`` / ``VCAChannel`` elements with zero controlled channels."""
    return _prune_unused_vcas_impl(buf)
