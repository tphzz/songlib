"""Surgical text-span patching on ``Devices/audiomixer.xml`` (L3)."""

from __future__ import annotations

from collections.abc import Sequence
import math
import re
from typing import Any

from .._core.models import (
    CHANNEL_TAGS,
    SongChannelPatch,
    SongNotFoundError,
    SongValidationError,
)
from .._core.units import format_s1_float32, gain_from_db, pan_to_stored, rgb_to_presonus_color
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

_AUDIOMIXER_ENTRY = "Devices/audiomixer.xml"
_VALID_SELECTOR_KEYS: frozenset[str] = frozenset({"index", "kind", "name", "label", "uid"})
_CHANNEL_TAG_SET: frozenset[str] = frozenset(CHANNEL_TAGS)
_ANY_CHANNEL_TAG_RE = re.compile(r"<([A-Za-z_][\w.:-]*Channel)(?=[\s/>])")


def find_channel_blocks(xml_text: str) -> list[tuple[int, int, str, str]]:
    """Return ``(start, end, tag_name, open_tag)`` matching ``parse_audiomixer`` order."""
    discovered_tags = set(_CHANNEL_TAG_SET)
    discovered_tags.update(_ANY_CHANNEL_TAG_RE.findall(xml_text))

    grouped: list[tuple[int, int, str, str]] = []
    grouped_spans: set[tuple[int, int]] = set()
    for g_start, g_end, _g_open in find_balanced_blocks(xml_text, "ChannelGroup"):
        sub = xml_text[g_start:g_end]
        local: list[tuple[int, int, str, str]] = []
        for tag in sorted(discovered_tags):
            for s, e, open_tag in find_balanced_blocks(sub, tag):
                local.append((g_start + s, g_start + e, tag, open_tag))
        local.sort(key=lambda item: item[0])
        for item in local:
            grouped.append(item)
            grouped_spans.add((item[0], item[1]))

    ungrouped: list[tuple[int, int, str, str]] = []
    for tag in sorted(discovered_tags):
        for s, e, open_tag in find_balanced_blocks(xml_text, tag):
            if (s, e) not in grouped_spans:
                ungrouped.append((s, e, tag, open_tag))
    ungrouped.sort(key=lambda item: item[0])
    return grouped + ungrouped


def extract_direct_channel_uid(block_text: str, open_tag: str) -> str:
    """Return the channel's direct-child ``uniqueID`` (falling back to opening-tag ``uid``)."""
    for _s, _e, _tag, child_ot in iter_direct_child_blocks(block_text, open_tag):
        if extract_xml_attr(child_ot, "x:id") == "uniqueID":
            uid = extract_xml_attr(child_ot, "uid")
            if uid is not None:
                return uid
    return extract_xml_attr(open_tag, "uid") or ""


def _block_matches_selector(
    xml_text: str,
    block: tuple[int, int, str, str],
    index: int,
    selector: dict[str, Any],
) -> bool:
    start, end, tag, open_tag = block
    if "index" in selector and index != selector["index"]:
        return False
    if "kind" in selector and tag.lower() != str(selector["kind"]).lower():
        return False
    if "name" in selector:
        name = extract_xml_attr(open_tag, "name") or ""
        if name.lower() != str(selector["name"]).lower():
            return False
    if "label" in selector:
        label = extract_xml_attr(open_tag, "label") or extract_xml_attr(open_tag, "name") or ""
        if label.lower() != str(selector["label"]).lower():
            return False
    if "uid" in selector:
        if extract_direct_channel_uid(xml_text[start:end], open_tag) != selector["uid"]:
            return False
    return True


def resolve_channel_targets(
    xml_text: str,
    selector: dict[str, Any],
) -> list[tuple[int, int, str, str]]:
    """Resolve *selector* against ``Devices/audiomixer.xml`` in canonical channel index order."""
    if not selector:
        raise SongValidationError("Channel selector cannot be empty")
    unknown = set(selector) - _VALID_SELECTOR_KEYS
    if unknown:
        raise SongValidationError(f"Unknown channel selector key(s): {sorted(unknown)}")
    blocks = find_channel_blocks(xml_text)
    matched = [
        blk for idx, blk in enumerate(blocks) if _block_matches_selector(xml_text, blk, idx, selector)
    ]
    if not matched:
        raise SongNotFoundError(f"No mixer channel matches selector: {selector!r}")
    return matched


def _patch_direct_panner(block_text: str, open_tag: str, stored_pan_str: str) -> str:
    for cs, _ce, _ctag, c_ot in iter_direct_child_blocks(block_text, open_tag, "Attributes"):
        if extract_xml_attr(c_ot, "x:id") == "Panner":
            new_ot = set_xml_attr(c_ot, "panX1", stored_pan_str)
            return block_text[:cs] + new_ot + block_text[cs + len(c_ot) :]
    return block_text


def _patch_input_fx(block_text: str, open_tag: str, patch: SongChannelPatch) -> str:
    for cs, _ce, _ctag, c_ot in iter_direct_child_blocks(block_text, open_tag, "Attributes"):
        if extract_xml_attr(c_ot, "x:id") != "InputFX":
            continue
        new_ot = c_ot
        if patch.input_gain_db is not None:
            new_ot = set_xml_attr(new_ot, "gain", format_s1_float32(patch.input_gain_db))
        if patch.invert_phase_l is not None:
            new_ot = set_xml_attr(new_ot, "invertPhaseL", "1" if patch.invert_phase_l else "0")
        if patch.invert_phase_r is not None:
            new_ot = set_xml_attr(new_ot, "invertPhaseR", "1" if patch.invert_phase_r else "0")
        return block_text[:cs] + new_ot + block_text[cs + len(c_ot) :]

    gain_s = format_s1_float32(patch.input_gain_db or 0.0)
    inv_l = "1" if patch.invert_phase_l else "0"
    inv_r = "1" if patch.invert_phase_r else "0"
    tag_xml = f'\t<Attributes x:id="InputFX" gain="{gain_s}" invertPhaseL="{inv_l}" invertPhaseR="{inv_r}"/>\r\n'
    if open_tag.endswith("/>"):
        return expand_self_closing_block(open_tag, tag_xml)
    close_idx = block_text.rfind("</")
    if close_idx > 0:
        return block_text[:close_idx] + tag_xml + block_text[close_idx:]
    return block_text


def _patch_block_text(block_text: str, open_tag: str, patch: SongChannelPatch) -> str:
    new_open = open_tag
    if patch.gain_linear is not None and patch.volume_db is not None:
        raise SongValidationError("Specify either gain_linear or volume_db, not both")
    if patch.gain_linear is not None:
        if not math.isfinite(patch.gain_linear) or patch.gain_linear < 0.0:
            raise SongValidationError(f"gain_linear must be finite and >= 0, got {patch.gain_linear}")
        new_open = set_xml_attr(new_open, "gain", format_s1_float32(patch.gain_linear))
    elif patch.volume_db is not None:
        new_open = set_xml_attr(new_open, "gain", format_s1_float32(gain_from_db(patch.volume_db)))

    stored_pan_str: str | None = None
    if patch.pan is not None:
        stored_pan_str = format_s1_float32(pan_to_stored(patch.pan))
        new_open = set_xml_attr(new_open, "pan", stored_pan_str)

    if patch.muted is not None:
        new_open = set_xml_attr(new_open, "mute", "1" if patch.muted else "0")
    if patch.solo is not None:
        new_open = set_xml_attr(new_open, "solo", "1" if patch.solo else "0")
    if patch.color is not None:
        new_open = set_xml_attr(new_open, "color", rgb_to_presonus_color(patch.color) or patch.color)

    patched = new_open + block_text[len(open_tag) :]
    if stored_pan_str is not None:
        patched = _patch_direct_panner(patched, new_open, stored_pan_str)

    if patch.input_gain_db is not None or patch.invert_phase_l is not None or patch.invert_phase_r is not None:
        if patch.input_gain_db is not None and not math.isfinite(patch.input_gain_db):
            raise SongValidationError(f"input_gain_db must be finite, got {patch.input_gain_db!r}")
        patched = _patch_input_fx(patched, new_open, patch)
    return patched


def apply_channel_patches(buf: SongBuffer, patches: Sequence[SongChannelPatch]) -> int:
    """Apply declarative mixer channel patches surgically to ``Devices/audiomixer.xml``."""
    if not patches:
        return 0
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    total_modified = 0
    for patch in patches:
        targets = resolve_channel_targets(xml_text, patch.selector)
        edits: list[tuple[int, int, str]] = []
        for start, end, _tag, open_tag in targets:
            new_blk = _patch_block_text(xml_text[start:end], open_tag, patch)
            edits.append((start, end, new_blk))
            total_modified += 1
        xml_text = replace_spans(xml_text, edits)
    buf.write_text(_AUDIOMIXER_ENTRY, xml_text)
    return total_modified


def _set_slot_attr_in_container(
    block_text: str,
    open_tag: str,
    *,
    container_xid: str,
    want_slot: str,
    attr_name: str,
    attr_value: str | None,
) -> tuple[str, bool]:
    if not want_slot:
        return block_text, False
    for c_start, c_end, _ctag, c_open in iter_direct_child_blocks(block_text, open_tag, "Attributes"):
        if extract_xml_attr(c_open, "x:id") != container_xid:
            continue
        sub = block_text[c_start:c_end]
        for s_start, _s_end, _stag, s_open in iter_direct_child_blocks(sub, c_open, "Attributes"):
            slot_attr = extract_xml_attr(s_open, "name")
            if slot_attr and slot_attr.upper() == want_slot:
                new_slot_open = set_xml_attr(s_open, attr_name, attr_value)
                new_sub = sub[:s_start] + new_slot_open + sub[s_start + len(s_open) :]
                return block_text[:c_start] + new_sub + block_text[c_end:], True
    return block_text, False


def _set_insert_slot_flag(
    buf: SongBuffer,
    selector: dict[str, Any],
    *,
    slot_name: str,
    attr_name: str,
    attr_value: str | None,
    post_fader: bool = False,
) -> int:
    if not isinstance(slot_name, str) or not slot_name.strip():
        raise SongValidationError(f"Insert slot_name must be a non-empty string, got {slot_name!r}")
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    targets = resolve_channel_targets(xml_text, selector)
    container_xid = "PostFaderInserts" if post_fader else "Inserts"
    want = slot_name.strip().upper()
    edits: list[tuple[int, int, str]] = []
    changed = 0
    for start, end, _tag, open_tag in targets:
        new_blk, ok = _set_slot_attr_in_container(
            xml_text[start:end],
            open_tag,
            container_xid=container_xid,
            want_slot=want,
            attr_name=attr_name,
            attr_value=attr_value,
        )
        if ok:
            edits.append((start, end, new_blk))
            changed += 1
    if changed == 0:
        raise SongNotFoundError(
            f"Insert slot {slot_name!r} not found in {container_xid} on selector {selector!r}"
        )
    buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, edits))
    return changed


def set_insert_bypass(
    buf: SongBuffer,
    selector: dict[str, Any],
    *,
    slot_name: str,
    bypassed: bool,
    post_fader: bool = False,
) -> int:
    """Toggle ``bypass="0|1"`` on insert slot *slot_name* inside pre- or post-fader inserts."""
    return _set_insert_slot_flag(
        buf,
        selector,
        slot_name=slot_name,
        attr_name="bypass",
        attr_value="1" if bypassed else "0",
        post_fader=post_fader,
    )


def set_insert_disabled(
    buf: SongBuffer,
    selector: dict[str, Any],
    *,
    slot_name: str,
    disabled: bool,
    post_fader: bool = False,
) -> int:
    """Toggle ``disabled="1"`` (unloaded on open) on insert slot *slot_name*."""
    return _set_insert_slot_flag(
        buf,
        selector,
        slot_name=slot_name,
        attr_name="disabled",
        attr_value="1" if disabled else None,
        post_fader=post_fader,
    )


def clear_hardware_input(buf: SongBuffer, selector: dict[str, Any]) -> int:
    """Strip ``RecordUnit`` (tag or ``x:id="RecordUnit"`` at any depth) so Input = ``None``."""
    if not buf.has_entry(_AUDIOMIXER_ENTRY):
        raise SongNotFoundError(f"Missing {_AUDIOMIXER_ENTRY} in archive")
    xml_text = buf.read_text(_AUDIOMIXER_ENTRY)
    targets = resolve_channel_targets(xml_text, selector)
    edits: list[tuple[int, int, str]] = []
    for start, end, _tag, _open_tag in targets:
        blk = xml_text[start:end]
        rec_spans: list[tuple[int, int, str]] = [
            (rs, re_, "") for rs, re_, _ in find_all_balanced_blocks(blk, "RecordUnit")
        ]
        for rs, re_, ot in find_all_balanced_blocks(blk, "Attributes"):
            if extract_xml_attr(ot, "x:id") == "RecordUnit":
                rec_spans.append((rs, re_, ""))
        cleaned = coalesce_spans(rec_spans)
        if cleaned:
            edits.append((start, end, replace_spans(blk, cleaned)))
    if edits:
        buf.write_text(_AUDIOMIXER_ENTRY, replace_spans(xml_text, edits))
    return len(edits)
