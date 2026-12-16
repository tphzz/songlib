"""Surgical patching for ``metainfo.xml``, ``notes.txt``, transport, and view state (L3)."""

from __future__ import annotations

import re

from .._core.models import (
    VALID_SONG_BIT_DEPTHS,
    VALID_SONG_SAMPLE_RATES,
    SongNotFoundError,
    SongValidationError,
)
from .._core.units import format_s1_float32
from .._core.xml_codec import (
    expand_self_closing_block,
    extract_xml_attr,
    find_all_balanced_blocks,
    find_balanced_blocks,
    iter_direct_child_blocks,
    set_xml_attr,
    xml_escape_attr,
)
from .document import SongBuffer

_METAINFO_ENTRY = "metainfo.xml"
_SONG_XML_ENTRY = "Song/song.xml"
_TRANSPORT_ENTRY = "Devices/transportdevice.xml"
_NOTES_ENTRY = "notes.txt"
_PERSPECTIVE_ENTRY = "Workspace/perspective.xml"
_EDITOR_ENTRY = "Song/editor.xml"
_META_SELF_CLOSE_RE = re.compile(r"<MetaInformation(\b[^>]*)/>")
_TRANSPORT_TAG_RE = re.compile(r"<TransportDevice\b[^>]*/?>")
_SCROLL_SECTION_PATH = "TrackList47TrackList47TrackListScrollView"


def set_metainfo_attr(buf: SongBuffer, attr_id: str, value: str) -> None:
    """Set or insert ``<Attribute id="..." value="..."/>`` in ``metainfo.xml``."""
    if not buf.has_entry(_METAINFO_ENTRY):
        escaped = xml_escape_attr(value)
        buf.write_text(
            _METAINFO_ENTRY,
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<MetaInformation>\n"
            f'  <Attribute id="{xml_escape_attr(attr_id)}" value="{escaped}"/>\n'
            "</MetaInformation>\n",
        )
        return
    xml_text = buf.read_text(_METAINFO_ENTRY)
    for start, _end, open_tag in find_all_balanced_blocks(xml_text, "Attribute"):
        if extract_xml_attr(open_tag, "id") == attr_id:
            new_tag = set_xml_attr(open_tag, "value", value)
            buf.write_text(_METAINFO_ENTRY, xml_text[:start] + new_tag + xml_text[start + len(open_tag) :])
            return

    tag = f'  <Attribute id="{xml_escape_attr(attr_id)}" value="{xml_escape_attr(value)}"/>\n'
    idx = xml_text.rfind("</MetaInformation>")
    if idx >= 0:
        updated = xml_text[:idx] + tag + xml_text[idx:]
    elif _META_SELF_CLOSE_RE.search(xml_text) is not None:
        updated = _META_SELF_CLOSE_RE.sub(
            lambda m: f"<MetaInformation{m.group(1)}>\n{tag}</MetaInformation>",
            xml_text,
            count=1,
        )
    else:
        raise SongNotFoundError("Could not locate <MetaInformation> root element in metainfo.xml")
    buf.write_text(_METAINFO_ENTRY, updated)


def set_notes_text(buf: SongBuffer, text: str) -> None:
    """Set the song's free-form ``notes.txt`` content."""
    buf.write_text(_NOTES_ENTRY, text)


def set_transport_state(
    buf: SongBuffer,
    *,
    position_seconds: float | None = None,
    loop_start_seconds: float | None = None,
    loop_end_seconds: float | None = None,
    loop_active: bool | None = None,
) -> None:
    """Surgically update playhead and loop locators in ``Devices/transportdevice.xml``."""
    if not buf.has_entry(_TRANSPORT_ENTRY):
        pos = format_s1_float32(0.0 if position_seconds is None else position_seconds)
        ls = format_s1_float32(0.0 if loop_start_seconds is None else loop_start_seconds)
        le = format_s1_float32(16.0 if loop_end_seconds is None else loop_end_seconds)
        la = "1" if loop_active else "0"
        buf.write_text(
            _TRANSPORT_ENTRY,
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<TransportDevice position="{pos}" loopStart="{ls}" loopEnd="{le}" loopActive="{la}"/>\n',
        )
        return
    xml_text = buf.read_text(_TRANSPORT_ENTRY)
    matched = False

    def _repl(m: re.Match[str]) -> str:
        nonlocal matched
        matched = True
        tag = m.group(0)
        if position_seconds is not None:
            tag = set_xml_attr(tag, "position", format_s1_float32(position_seconds))
        if loop_start_seconds is not None:
            tag = set_xml_attr(tag, "loopStart", format_s1_float32(loop_start_seconds))
        if loop_end_seconds is not None:
            tag = set_xml_attr(tag, "loopEnd", format_s1_float32(loop_end_seconds))
        if loop_active is not None:
            tag = set_xml_attr(tag, "loopActive", "1" if loop_active else "0")
        return tag

    updated = _TRANSPORT_TAG_RE.sub(_repl, xml_text, count=1)
    if not matched:
        raise SongNotFoundError(f"Missing <TransportDevice> element in {_TRANSPORT_ENTRY}")
    buf.write_text(_TRANSPORT_ENTRY, updated)


def _patch_perspective_xml(txt: str, *, close_console: bool) -> str:
    if close_console:
        for s, _e, ot in find_balanced_blocks(txt, "PerspectiveFrameState"):
            if extract_xml_attr(ot, "name") == "EditorZone":
                new_ot = set_xml_attr(set_xml_attr(ot, "visible", "0"), "windowID", "")
                txt = txt[:s] + new_ot + txt[s + len(ot) :]
                break
    for s, e, ot in find_all_balanced_blocks(txt, "Section"):
        if extract_xml_attr(ot, "path") != _SCROLL_SECTION_PATH or ot.endswith("/>"):
            continue
        blk = txt[s:e]
        for cs, _ce, _ctag, c_ot in iter_direct_child_blocks(blk, ot, "Attributes"):
            new_c = set_xml_attr(set_xml_attr(c_ot, "h", "0"), "v", "0")
            new_blk = blk[:cs] + new_c + blk[cs + len(c_ot) :]
            txt = txt[:s] + new_blk + txt[e:]
            break
        break
    return txt


def _patch_editor_xml(txt: str, *, selected_track: int) -> str:
    for s, _e, ot in find_all_balanced_blocks(txt, "Attributes"):
        if extract_xml_attr(ot, "x:id") == "TrackList":
            new_ot = set_xml_attr(set_xml_attr(ot, "selectedTrack", str(selected_track)), "selectedTrackList", "0")
            txt = txt[:s] + new_ot + txt[s + len(ot) :]
            break
    edits: list[tuple[int, int, str]] = []
    for s, _e, ot in find_all_balanced_blocks(txt, "Attributes"):
        if extract_xml_attr(ot, "x:id") == "TimeLine1":
            new_ot = set_xml_attr(ot, "timeOffset", "0")
            if new_ot != ot:
                edits.append((s, s + len(ot), new_ot))
    for s, e, repl in reversed(edits):
        txt = txt[:s] + repl + txt[e:]
    return txt


def reset_arrange_view_top(
    buf: SongBuffer,
    *,
    selected_track: int = 0,
    close_console: bool = True,
    reset_transport: bool = True,
) -> dict[str, bool]:
    """Reset Arrange view to top track, Bar 1 horizontal scroll, and closed Console."""
    if selected_track < 0:
        raise SongValidationError(f"selected_track must be >= 0, got {selected_track}")
    changed = {"perspective": False, "editor": False, "transport": False}

    if buf.has_entry(_PERSPECTIVE_ENTRY):
        orig = buf.read_text(_PERSPECTIVE_ENTRY)
        txt = _patch_perspective_xml(orig, close_console=close_console)
        if txt != orig:
            buf.write_text(_PERSPECTIVE_ENTRY, txt)
            changed["perspective"] = True

    if buf.has_entry(_EDITOR_ENTRY):
        orig = buf.read_text(_EDITOR_ENTRY)
        txt = _patch_editor_xml(orig, selected_track=selected_track)
        if txt != orig:
            buf.write_text(_EDITOR_ENTRY, txt)
            changed["editor"] = True

    if reset_transport and buf.has_entry(_TRANSPORT_ENTRY):
        orig_t = buf.read_text(_TRANSPORT_ENTRY)
        def _zero_pos(m: re.Match[str]) -> str:
            return set_xml_attr(m.group(0), "position", "0")

        new_t = _TRANSPORT_TAG_RE.sub(_zero_pos, orig_t, count=1)
        if new_t != orig_t:
            buf.write_text(_TRANSPORT_ENTRY, new_t)
            changed["transport"] = True
    return changed


def _patch_song_root_audio_format(song_xml: str, sample_rate: int | None, bit_depth: int | None) -> str:
    for r_s, r_e, r_ot in find_all_balanced_blocks(song_xml, "Attributes"):
        if extract_xml_attr(r_ot, "x:id") != "Root":
            continue
        blk = song_xml[r_s:r_e]
        if sample_rate is not None:
            for cs, _ce, _ctag, c_ot in iter_direct_child_blocks(blk, r_ot, "Attributes"):
                if extract_xml_attr(c_ot, "x:id") == "timeContext":
                    new_ot = set_xml_attr(c_ot, "sampleRate", str(sample_rate))
                    blk = blk[:cs] + new_ot + blk[cs + len(c_ot) :]
                    break
        if bit_depth is not None:
            found_attr = False
            for cs, ce, _ctag, c_ot in iter_direct_child_blocks(blk, r_ot, "Attributes"):
                if extract_xml_attr(c_ot, "x:id") != "attributes":
                    continue
                found_attr = True
                val = None if bit_depth == 24 else str(bit_depth)
                new_ot = set_xml_attr(c_ot, "recordResolution", val)
                if re.fullmatch(r'<Attributes\s+x:id=["\']attributes["\']\s*/>', new_ot.strip()):
                    blk = blk[:cs] + blk[ce:]
                else:
                    blk = blk[:cs] + new_ot + blk[cs + len(c_ot) :]
                break
            if not found_attr and bit_depth != 24:
                attr_tag = f'\t\t<Attributes x:id="attributes" recordResolution="{bit_depth}"/>\r\n'
                if r_ot.endswith("/>"):
                    blk = expand_self_closing_block(r_ot, attr_tag, close_indent="\t")
                else:
                    ci = blk.rfind("</Attributes>")
                    blk = blk[:ci] + attr_tag + blk[ci:]
        return song_xml[:r_s] + blk + song_xml[r_e:]
    return song_xml


def set_session_audio_format(
    buf: SongBuffer,
    *,
    sample_rate: int | None = None,
    bit_depth: int | None = None,
) -> None:
    """Update sample rate and/or bit depth across ``metainfo.xml`` and ``Song/song.xml``."""
    if sample_rate is not None and sample_rate not in VALID_SONG_SAMPLE_RATES:
        raise SongValidationError(
            f"Unsupported sample_rate {sample_rate}; expected one of {VALID_SONG_SAMPLE_RATES}"
        )
    if bit_depth is not None and bit_depth not in VALID_SONG_BIT_DEPTHS:
        raise SongValidationError(
            f"Unsupported bit_depth {bit_depth}; expected one of {VALID_SONG_BIT_DEPTHS}"
        )
    if sample_rate is None and bit_depth is None:
        return
    if buf.has_entry(_SONG_XML_ENTRY):
        orig_song = buf.read_text(_SONG_XML_ENTRY)
        upd_song = _patch_song_root_audio_format(orig_song, sample_rate, bit_depth)
        if upd_song != orig_song:
            buf.write_text(_SONG_XML_ENTRY, upd_song)
    if sample_rate is not None:
        set_metainfo_attr(buf, "Media:SampleRate", str(sample_rate))
    if bit_depth is not None:
        set_metainfo_attr(buf, "Media:BitDepth", str(bit_depth))
