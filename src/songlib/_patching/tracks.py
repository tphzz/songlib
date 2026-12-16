"""Surgical track, folder, and VCA lifecycle patching on ``Song/song.xml`` and ``Devices/audiomixer.xml`` (L3)."""

from __future__ import annotations

import re

from .._core.models import SongCorruptFileError, SongNotFoundError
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
                return uid
    return None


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


def _strip_mixer_channels_by_uid(buf: SongBuffer, uids: set[str]) -> int:
    if not uids or not buf.has_entry(_AUDIOMIXER_ENTRY):
        return 0
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    edits: list[tuple[int, int, str]] = []
    for start, end, _tag, open_tag in find_channel_blocks(xml_text):
        ch_uid = extract_direct_channel_uid(xml_text[start:end], open_tag)
        if ch_uid and ch_uid in uids:
            edits.append((start, end, ""))
    if edits:
        buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, coalesce_spans(edits)))
    return len(edits)


def _strip_notepad_and_console_ids(buf: SongBuffer, ids: set[str]) -> None:
    if not ids:
        return
    if buf.has_entry(_NOTEPAD_ENTRY):
        np_text = buf.read_text(_NOTEPAD_ENTRY)
        edits = [
            (s, e, "")
            for s, e, ot in find_balanced_blocks(np_text, "NotepadItem")
            if (extract_xml_attr(ot, "id") or "") in ids
        ]
        if edits:
            buf.write_text(_NOTEPAD_ENTRY, replace_spans(np_text, coalesce_spans(edits)))
    if buf.has_entry(_MIXERCONSOLE_ENTRY):
        mc_text = buf.read_text(_MIXERCONSOLE_ENTRY)
        hex_ids = {u.strip("{}").replace("-", "").upper() for u in ids}
        mc_edits: list[tuple[int, int, str]] = []
        for s, e, ot in find_all_balanced_blocks(mc_text, "Section"):
            if (extract_xml_attr(ot, "path") or "").upper() in hex_ids:
                mc_edits.append((s, e, ""))
        for s, e, ot in find_all_balanced_blocks(mc_text, "UID"):
            if (extract_xml_attr(ot, "uid") or "") in ids:
                mc_edits.append((s, e, ""))
        cleaned = coalesce_spans(mc_edits)
        if cleaned:
            buf.write_text(_MIXERCONSOLE_ENTRY, replace_spans(mc_text, cleaned))


def _referenced_mixer_targets(buf: SongBuffer) -> tuple[set[str], set[str]]:
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        return set(), set()
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    ref_uids: set[str] = set()
    ref_names: set[str] = set()
    for _s, _e, ot in find_all_balanced_blocks(xml_text, "Connection"):
        oid = extract_xml_attr(ot, "objectID")
        if oid:
            ref_uids.add(oid.split("/", 1)[0])
        fname = extract_xml_attr(ot, "friendlyName")
        if fname:
            ref_names.add(fname.lower())
    for _s, _e, ot in find_all_balanced_blocks(xml_text, "Attributes"):
        if extract_xml_attr(ot, "x:id") in ("vca", "vcaChannel"):
            oid = extract_xml_attr(ot, "objectID")
            if oid:
                ref_uids.add(oid.split("/", 1)[0])
            fname = extract_xml_attr(ot, "friendlyName")
            if fname:
                ref_names.add(fname.lower())
    for _s, _e, _tag, ot in find_channel_blocks(xml_text):
        vca_attr = extract_xml_attr(ot, "vca")
        if vca_attr:
            ref_names.add(vca_attr.lower())
    return ref_uids, ref_names


def _prune_candidate_buses_fixed_point(buf: SongBuffer, candidate_bus_uids: set[str]) -> set[str]:
    dropped: set[str] = set()
    if not candidate_bus_uids or not buf.has_entry(_AUDIOMIXER_ENTRY):
        return dropped
    remaining = set(candidate_bus_uids)
    while remaining:
        ref_uids, ref_names = _referenced_mixer_targets(buf)
        xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
        drop_now: set[str] = set()
        for s, e, _tag, ot in find_channel_blocks(xml_text):
            uid = extract_direct_channel_uid(xml_text[s:e], ot)
            if not uid or uid not in remaining:
                continue
            label = (extract_xml_attr(ot, "label") or "").lower()
            name = (extract_xml_attr(ot, "name") or "").lower()
            if uid in ref_uids or (label and label in ref_names) or (name and name in ref_names):
                continue
            drop_now.add(uid)
        if not drop_now:
            break
        _strip_mixer_channels_by_uid(buf, drop_now)
        dropped.update(drop_now)
        remaining -= drop_now
    return dropped


def prune_empty_folders(buf: SongBuffer, *, prune_unused_folder_buses: bool = True) -> tuple[str, ...]:
    """Recursively remove ``FolderTrack`` elements (flat or nested) that have zero child tracks.

    When *prune_unused_folder_buses* is True, any linked bus channel (``AudioGroupChannel``)
    that is not targeted by any remaining channel destination/send is also removed (cascading).
    """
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

    if pruned_names:
        buf.write_text(_SONG_XML_ENTRY, xml_text)
        drop_uids = (
            _prune_candidate_buses_fixed_point(buf, candidate_bus_uids)
            if prune_unused_folder_buses
            else set()
        )
        _strip_notepad_and_console_ids(buf, pruned_track_ids | drop_uids)
    return tuple(pruned_names)


def prune_unused_vcas(buf: SongBuffer) -> tuple[str, ...]:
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
            label = extract_xml_attr(ot, "label") or extract_xml_attr(ot, "name") or uid
            name = extract_xml_attr(ot, "name") or ""
            if (uid and uid in ref_uids) or (label and label.lower() in ref_names) or (name and name.lower() in ref_names):
                continue
            if uid:
                pruned_uids.add(uid)
            pruned_labels.append(label)
            drop_spans.append((s, e, ""))
        if not drop_spans:
            break
        buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, coalesce_spans(drop_spans)))
    if pruned_uids:
        _strip_notepad_and_console_ids(buf, pruned_uids)
    return tuple(pruned_labels)
