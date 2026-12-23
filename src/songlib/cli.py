"""Command-line interface for inspecting, graphing, diffing, unpacking, and safely patching ``.song`` files (L5)."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any

from ._core.archive import SongArchive, normalize_zip_member_name, sha256_bytes, verify_song_archive
from ._core.io import atomic_write_bytes, is_unsafe_local_path, read_file_bounded
from ._core.models import (
    SongCorruptFileError,
    SongEnvelopePoint,
    SongError,
    SongMidiNote,
    SongValidationError,
)
from ._core.xml_codec import pretty_xml
from ._parsing.graph_export import (
    build_routing_graph,
    export_routing_graphml,
    export_routing_json,
    export_routing_mermaid,
    filter_graph_focus,
)
from ._parsing.graph_html import RoutingHtmlView, export_routing_html
from ._version import __version__
from ._writing.specs import SongInsertSpec
from .builder import SongSessionBuilder
from .diagnostics import check_song_archive, diff_songs, generate_missing_audio_report
from .editor import ChannelEditor, SongSessionEditor
from .session import SongSession

_MAX_RECIPE_BYTES = 16 * 1024 * 1024
_MAX_RECIPE_JSON_DEPTH = 128
_KNOWN_RECIPE_KEYS: frozenset[str] = frozenset({
    "suffix", "description", "metainfo", "notes", "audio_format", "transport",
    "reset_arrange_view_top", "add_folders", "add_bus_folders", "add_tracks",
    "rename_tracks", "folders", "channels", "inserts", "presets", "relink",
    "prune_empty_folders", "prune_orphan_buses", "prune_unused_vcas", "midi", "automation",
})
_ADD_FOLDER_KEYS = frozenset({"name", "parent_folder", "color", "expanded"})
_ADD_BUS_FOLDER_KEYS = frozenset({"name", "volume_db", "pan", "output_name", "color", "expanded", "parent_folder"})
_ADD_TRACK_KEYS = frozenset({
    "name", "format", "volume_db", "pan", "input_gain_db", "output_name",
    "vca_parent", "color", "parent_folder", "document_path",
})
_RENAME_TRACK_KEYS = frozenset({"old_name", "new_name", "rename_channel"})
_FOLDER_STATE_KEYS = frozenset({"name", "expanded"})
_CHANNEL_OP_KEYS = frozenset({
    "channel", "label", "uid", "index", "volume_db", "gain_linear", "pan",
    "muted", "solo", "color", "input_gain_db", "invert_phase_l", "invert_phase_r",
    "clear_hardware_input",
})
_INSERT_OP_KEYS = frozenset({
    "channel", "label", "uid", "index", "action", "slot", "bypassed", "post_fader",
    "gain_db", "invert_phase_l", "invert_phase_r", "name", "class_id",
    "preset_type", "category", "sub_category",
})
_PRESET_OP_KEYS = frozenset({"entry", "kind", "param_path", "value", "attr_name", "xid"})
_RELINK_OP_KEYS = frozenset({"action", "media_id", "new_path", "old_prefix", "new_prefix"})
_MIDI_OP_KEYS = frozenset({"entry", "action", "semitones", "grid_beats", "strength", "factor", "notes"})
_MIDI_NOTE_KEYS = frozenset({"start", "length", "pitch", "velocity", "note_id"})
_AUTO_OP_KEYS = frozenset({"entry", "action", "breakpoints_db", "points", "bipolar"})
_AUTO_PT_KEYS = frozenset({"start", "value"})
_AUDIO_FMT_KEYS = frozenset({"sample_rate", "bit_depth"})
_TRANSPORT_KEYS = frozenset({"position_seconds", "loop_start_seconds", "loop_end_seconds", "loop_active"})
_RESET_VIEW_KEYS = frozenset({"selected_track", "close_console", "reset_transport"})
_PRUNE_FOLDER_KEYS = frozenset({"prune_unused_folder_buses", "prune_orphan_downstream_buses"})


def _slugify(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-") or "patched"


def _ensure_safe_output_parent(dst: Path) -> None:
    if is_unsafe_local_path(dst):
        raise SongValidationError(f"Refusing to write unsafe or network path: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)


def _json_safe(val: Any) -> Any:
    if isinstance(val, float) and not math.isfinite(val):
        return "-inf" if val < 0 else ("inf" if val > 0 else "nan")
    if isinstance(val, Path):
        return str(val)
    if isinstance(val, tuple):
        return [_json_safe(v) for v in val]
    if isinstance(val, list):
        return [_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    return val


def _print_json(data: object) -> None:
    print(json.dumps(_json_safe(data), indent=2, default=str, allow_nan=False))


def _exceeds_json_depth(text: str, max_depth: int = _MAX_RECIPE_JSON_DEPTH) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                return True
        elif ch in "}]":
            depth = max(0, depth - 1)
    return False


def _reject_json_constant(token: str) -> Any:
    raise SongValidationError(f"Non-standard JSON numeric constant is forbidden: {token!r}")


def _check_keys(op: Mapping[str, Any], allowed: frozenset[str], ctx: str) -> None:
    unknown = sorted(set(op) - allowed)
    if unknown:
        raise SongValidationError(f"{ctx}: unknown key(s): {', '.join(unknown)}")


def _req_mapping(val: Any, ctx: str) -> Mapping[str, Any]:
    if not isinstance(val, Mapping):
        raise SongValidationError(f"{ctx}: expected JSON object, got {type(val).__name__}")
    return val


def _req_list(val: Any, ctx: str) -> list[Any]:
    if not isinstance(val, list):
        raise SongValidationError(f"{ctx}: expected JSON array, got {type(val).__name__}")
    return val


def _req_str(op: Mapping[str, Any], key: str, ctx: str) -> str:
    if key not in op or not isinstance(op[key], str):
        raise SongValidationError(f"{ctx}: required string field {key!r}")
    return op[key]


def _opt_str(op: Mapping[str, Any], key: str, ctx: str) -> str | None:
    val = op.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise SongValidationError(f"{ctx}: field {key!r} must be a string")
    return val


def _req_bool(val: Any, ctx: str) -> bool:
    if not isinstance(val, bool):
        raise SongValidationError(f"{ctx}: expected boolean, got {type(val).__name__}")
    return val


def _req_int(val: Any, ctx: str) -> int:
    if not isinstance(val, int) or isinstance(val, bool):
        raise SongValidationError(f"{ctx}: expected integer, got {type(val).__name__}")
    return val


def _req_float(val: Any, ctx: str) -> float:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise SongValidationError(f"{ctx}: expected number, got {type(val).__name__}")
    fval = float(val)
    if not math.isfinite(fval):
        raise SongValidationError(f"{ctx}: expected finite number, got {val!r}")
    return fval


def _cmd_info(args: argparse.Namespace) -> int:
    song_path = Path(args.song)
    archive = SongArchive.from_file(song_path)
    sess = SongSession.from_bytes(archive.raw_bytes, source_path=str(song_path))
    summary = sess.summarize_arrangement()
    chk = verify_song_archive(archive.raw_bytes, check_crc=False)
    sha = sha256_bytes(archive.raw_bytes)
    insert_count = sum(len(ch.inserts) for ch in sess.channels)
    send_count = sum(len(ch.sends) for ch in sess.channels)
    payload = {
        "file": song_path.name,
        "sha256": sha,
        "info": asdict(sess.info),
        "summary": asdict(summary),
        "inserts": insert_count,
        "sends": send_count,
        "media_clips": len(sess.media),
        "archive_valid": chk.is_valid,
        "warnings": list(sess.warnings),
    }
    if args.json:
        _print_json(payload)
        return 0
    print(f"File:        {song_path.name} (sha256={sha[:12]})")
    print(f"Title:       {sess.info.title or song_path.stem}")
    print(f"Generator:   {sess.info.generator or 'Unknown'}")
    print(f"Format:      {sess.info.sample_rate or '?'} Hz / {sess.info.bit_depth or '?'}-bit")
    print(f"Tempo:       {sess.info.tempo_bpm:.2f} BPM")
    print(f"Tracks:      {summary.track_count} ({summary.audio_track_count} audio, {summary.instrument_track_count} inst, {summary.folder_track_count} folders)")
    print(f"Channels:    {summary.channel_count} | Inserts: {insert_count} | Sends: {send_count}")
    print(f"Events/MIDI: {summary.total_events} events, {summary.total_notes} notes | Media clips: {len(sess.media)}")
    print(f"Archive OK:  {chk.is_valid} | Warnings: {len(sess.warnings)}")
    return 0


def _cmd_tracks(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    if args.json:
        _print_json([asdict(t) for t in sess.tracks])
        return 0
    for trk in sess.tracks:
        folder = f" [folder: {trk.parent_folder}]" if trk.parent_folder else ""
        kind = trk.media_type or trk.tag
        print(f"{trk.index:3d}  {trk.name:<28}  {kind:<12}  events={len(trk.events)}{folder}")
    return 0


def _cmd_mixer(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    if args.json:
        _print_json([asdict(ch) for ch in sess.channels])
        return 0
    for ch in sess.channels:
        vol = f"{ch.volume_db:+6.1f} dB" if ch.volume_db is not None else "  -inf dB"
        pan = f"{ch.pan:+.2f}" if ch.pan is not None else "  n/a"
        flags = ("M" if ch.muted else "-") + ("S" if ch.solo else "-")
        out = ch.output_name or "-"
        print(f"{ch.index:3d}  {ch.label:<24}  {ch.kind:<18}  {vol}  pan={pan}  {flags}  -> {out}  fx={len(ch.inserts)}")
    return 0


def _collect_plugin_records(
    sess: SongSession,
    *,
    plugin_filters: Sequence[str],
    channel_filter: str | None,
) -> list[dict[str, Any]]:
    needles = [p.lower() for p in plugin_filters]
    ch_needle = channel_filter.lower() if channel_filter else None
    records: list[dict[str, Any]] = []
    for ch in sess.channels:
        ch_label = ch.label or ch.name
        if ch_needle and ch_needle not in ch_label.lower() and ch_needle not in ch.name.lower():
            continue
        for ins in ch.inserts:
            if needles and not any(n in ins.name.lower() for n in needles):
                continue
            records.append({
                "channel": ch_label,
                "slot": ins.slot_name,
                "post_fader": ins.post_fader,
                "plugin": ins.name,
                "format": ins.plugin_format,
                "category": ins.category,
                "class_id": ins.class_id,
                "disabled": ins.disabled,
                "bypassed": ins.bypassed,
                "sidechain_active": ins.sidechain_active,
                "preset_path": ins.preset_path,
                "preset_format": ins.preset_format,
                "preset_missing": ins.preset_missing,
                "state_hash": ins.state_hash or "no-preset",
                "parameters": dict(ins.parameters),
            })
    return records


def _summarize_plugin_records(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_name = Counter(str(r["plugin"]) for r in records)
    by_fmt = Counter(str(r["format"] or "Unknown") for r in records)
    disabled = sum(1 for r in records if r["disabled"])
    bypassed = sum(1 for r in records if r["bypassed"])
    return {
        "total_instances": len(records),
        "unique_plugins": len(by_name),
        "disabled_instances": disabled,
        "bypassed_instances": bypassed,
        "by_format": dict(sorted(by_fmt.items())),
        "by_name": dict(sorted(by_name.items(), key=lambda kv: (-kv[1], kv[0].lower()))),
    }


def _cmd_plugins(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    records = _collect_plugin_records(sess, plugin_filters=args.plugin or (), channel_filter=args.channel)
    by_plug: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_plug[rec["plugin"]].append(rec)
    if args.diffs_only:
        differing = {plug for plug, items in by_plug.items() if len({it["state_hash"] for it in items}) > 1}
        records = [r for r in records if r["plugin"] in differing]
        by_plug = {plug: items for plug, items in by_plug.items() if plug in differing}
    if args.summary:
        summary = _summarize_plugin_records(records)
        if args.json:
            _print_json(summary)
            return 0
        print(
            f"Total plugin instances: {summary['total_instances']} ({summary['unique_plugins']} unique, "
            f"{summary['disabled_instances']} disabled, {summary['bypassed_instances']} bypassed)"
        )
        for fmt, cnt in summary["by_format"].items():
            print(f"  {fmt:<8} {cnt}")
        for name, cnt in summary["by_name"].items():
            print(f"  {cnt:3d}x  {name}")
        return 0
    if args.json:
        _print_json(records)
        return 0
    for plug, items in sorted(by_plug.items()):
        by_hash: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in items:
            by_hash[it["state_hash"]].append(it)
        fmt = items[0]["format"]
        print(f"## {plug} [{fmt}] ({len(items)} instances, {len(by_hash)} distinct states)")
        for h, grp in sorted(by_hash.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            locs = ", ".join(f"{x['channel']}:{x['slot']}{'[POST]' if x['post_fader'] else ''}" for x in grp)
            print(f"  - {len(grp)}x {h} ({locs}): {grp[0]['parameters']}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    res = check_song_archive(args.song, check_crc=not args.no_crc)
    if args.json:
        _print_json(asdict(res))
    else:
        status = "OK" if res.is_valid else "INVALID"
        print(f"{status}: {res.entry_count} archive entries")
        for err in res.errors:
            print(f"  ERROR: {err}")
        for warn in res.warnings:
            print(f"  WARN:  {warn}")
    return 0 if res.is_valid else 2


def _cmd_health(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    rep = sess.health_report()
    if args.json:
        _print_json(asdict(rep))
        return 0
    print(f"Health report for '{rep.song_title}': {rep.track_count} tracks, {rep.channel_count} channels, {len(rep.flags)} flags")
    for fl in rep.flags:
        print(f"  [{fl.level.upper()}] {fl.kind}: {fl.detail}")
    return 0


def _cmd_relink(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    rep = sess.relink_check(search_dirs=args.search_dir or ())
    if args.json:
        _print_json(asdict(rep))
        return 0
    print(f"Media clips: {rep.total_clips} total, {rep.resolved_count} resolved, {rep.missing_count} missing, {rep.external_count} external")
    for issue in rep.issues:
        cand = f" -> {issue.resolved_path}" if issue.resolved_path else ""
        print(f"  [{issue.status.upper()}] {issue.filename} ({issue.reference_path}){cand}")
    return 0 if rep.missing_count == 0 else 1


def _cmd_diff(args: argparse.Namespace) -> int:
    d = diff_songs(args.song_a, args.song_b)
    if args.json:
        _print_json(asdict(d))
        return 0
    print(f"Archive entries changed: {len(d.entry_diffs)}")
    for ed in d.entry_diffs:
        print(f"  [{ed.status.upper():8s}] {ed.entry_name}")
    if d.info_changes:
        print("Info changes:")
        for k, (va, vb) in d.info_changes.items():
            print(f"  {k}: {va!r} -> {vb!r}")
    if d.tracks_added or d.tracks_removed:
        print(f"Tracks added: {list(d.tracks_added)} | removed: {list(d.tracks_removed)}")
    if d.channels_added or d.channels_removed:
        print(f"Channels added: {list(d.channels_added)} | removed: {list(d.channels_removed)}")
    if d.channel_changes:
        print("Channel changes:")
        for name, delta in d.channel_changes.items():
            print(f"  {name}: {delta}")
    if d.insert_changes:
        print(f"Insert changes ({len(d.insert_changes)}):")
        for chg in d.insert_changes:
            print(f"  - {chg}")
    return 0


def _cmd_graph(args: argparse.Namespace) -> int:
    song_path = Path(args.song)
    if is_unsafe_local_path(song_path):
        raise SongValidationError(f"Refusing unsafe or network source path: {song_path}")
    out_path: Path | None = Path(args.out) if args.out else None
    if out_path is not None:
        if is_unsafe_local_path(out_path):
            raise SongValidationError(f"Refusing to write unsafe or network path: {out_path}")
        if out_path.resolve(strict=False) == song_path.resolve(strict=False):
            raise SongValidationError(f"Refusing to overwrite source .song file with graph output: {song_path}")

    sess = SongSession.open(song_path)
    fmt: str = args.format
    focus: list[str] | None = args.focus or None
    inc_sends = not args.no_sends
    inc_vcas = True if fmt in ("html", "graphml", "json") and not args.no_vcas else (args.include_vcas and not args.no_vcas)
    inc_folders = args.folders or fmt in ("html", "json")

    if fmt == "html":
        view: RoutingHtmlView = args.view
        text = export_routing_html(
            sess, title=args.title or song_path.name, include_sends=inc_sends,
            include_vcas=inc_vcas, include_folders=inc_folders, default_view=view, focus_channels=focus,
        )
    elif fmt == "mermaid":
        text = export_routing_mermaid(
            sess, include_sends=inc_sends, include_vcas=inc_vcas, include_folders=args.folders, focus_channels=focus,
        )
    else:
        graph = build_routing_graph(sess, include_sends=inc_sends, include_vcas=inc_vcas, include_folders=inc_folders)
        if focus:
            graph = filter_graph_focus(graph, focus)
        text = export_routing_graphml(graph) if fmt == "graphml" else export_routing_json(graph)

    if out_path is not None:
        _ensure_safe_output_parent(out_path)
        atomic_write_bytes(out_path, text.encode("utf-8"))
        print(f"Wrote {fmt} routing graph to: {out_path}")
    else:
        print(text, end="")
    return 0


def _cmd_new(args: argparse.Namespace) -> int:
    dst = Path(args.output)
    if is_unsafe_local_path(dst):
        raise SongValidationError(f"Refusing to write unsafe or network path: {dst}")
    builder = SongSessionBuilder(
        title=args.title, sample_rate=args.sample_rate, bit_depth=args.bit_depth, tempo_bpm=args.bpm,
    )
    out = builder.save(dst)
    print(f"Created blank .song at {out}")
    return 0


def _cmd_gen_missing(args: argparse.Namespace) -> int:
    song_path = Path(args.song)
    if is_unsafe_local_path(song_path):
        raise SongValidationError(f"Refusing unsafe or network source path: {song_path}")
    out_dir = Path(args.out_dir) if args.out_dir else song_path.parent / "Media"
    sess = SongSession.open(song_path)
    rep = generate_missing_audio_report(
        sess, out_dir, mode=args.mode, frequency_hz=args.freq, gain_db=args.gain_db,
        default_duration_seconds=args.duration, dry_run=args.dry_run, overwrite=args.overwrite,
    )
    payload = {
        "output_dir": str(rep.output_dir),
        "created_files": [str(p) for p in rep.created_files],
        "skipped_existing": list(rep.skipped_existing),
        "dry_run": rep.dry_run,
    }
    if args.json:
        _print_json(payload)
        return 0
    action = "Would create" if rep.dry_run else "Created"
    print(f"{action} {len(rep.created_files)} placeholder WAV file(s) in: {rep.output_dir}")
    print(f"  Skipped existing: {len(rep.skipped_existing)}")
    return 0


def _check_no_symlink_components(out_root: Path, rel_parts: Sequence[str], raw_name: str) -> None:
    cur = out_root
    for part in rel_parts:
        cur = cur / part
        if os.path.lexists(cur) and cur.is_symlink():
            raise SongValidationError(f"Refusing to unpack through symlink path for {raw_name!r}: {cur}")


def _plan_unpack_targets(
    archive: SongArchive,
    out_root: Path,
    src_resolved: Path,
    *,
    overwrite: bool,
) -> list[tuple[str, Path]]:
    planned: list[tuple[str, Path]] = []
    seen_files_lc: set[str] = set()
    seen_dirs_lc: set[str] = set()
    for raw_name in archive.names:
        if raw_name.endswith(("/", "\\")):
            continue
        rel_name = normalize_zip_member_name(raw_name)
        parts = rel_name.split("/")
        if any(part.endswith((".", " ")) for part in parts):
            raise SongValidationError(f"Unsafe trailing dot/space in archive member path: {raw_name!r}")
        rel_lc = rel_name.lower()
        dir_prefixes = ["/".join(parts[:i]).lower() for i in range(1, len(parts))]
        if rel_lc in seen_files_lc or rel_lc in seen_dirs_lc or any(d in seen_files_lc for d in dir_prefixes):
            raise SongValidationError(f"Duplicate or conflicting archive member path: {raw_name!r}")
        seen_files_lc.add(rel_lc)
        seen_dirs_lc.update(dir_prefixes)

        raw_target = out_root / rel_name
        if is_unsafe_local_path(raw_target):
            raise SongValidationError(f"Unsafe unpack target path for member {raw_name!r}: {raw_target}")
        _check_no_symlink_components(out_root, parts, raw_name)
        target = raw_target.resolve(strict=False)
        try:
            target.relative_to(out_root)
        except ValueError as exc:
            raise SongValidationError(f"Archive member escapes output directory: {raw_name!r}") from exc
        if target == src_resolved:
            raise SongValidationError(f"Refusing to overwrite source .song file via member {raw_name!r}")
        if raw_target.is_dir():
            raise SongValidationError(f"Cannot unpack file over existing directory: {raw_target}")
        if os.path.lexists(raw_target) and not overwrite:
            raise FileExistsError(f"Output file already exists: {raw_target} (pass --overwrite)")
        planned.append((raw_name, raw_target))
    return planned


def _cmd_unpack(args: argparse.Namespace) -> int:
    src = Path(args.song)
    out_dir = Path(args.out)
    if is_unsafe_local_path(src) or is_unsafe_local_path(out_dir):
        raise SongValidationError(f"Refusing unsafe or network path: src={src}, out={out_dir}")
    if os.path.lexists(out_dir) and (out_dir.is_symlink() or not out_dir.is_dir()):
        raise SongValidationError(f"Unpack output path must be a non-symlink directory: {out_dir}")
    src_resolved = src.resolve(strict=False)
    out_root = out_dir.resolve(strict=False)
    if out_root == src_resolved:
        raise SongValidationError(f"Refusing to overwrite source .song file: {src}")

    archive = SongArchive.from_file(src)
    chk = verify_song_archive(archive.raw_bytes, check_crc=True)
    if not chk.is_valid:
        raise SongCorruptFileError(f"Archive failed verification: {'; '.join(chk.errors)}")
    planned = _plan_unpack_targets(archive, out_root, src_resolved, overwrite=bool(args.overwrite))
    for raw_name, target in planned:
        data = archive.read_bytes(raw_name)
        if args.pretty_xml and raw_name.lower().endswith((".xml", ".fxpreset")):
            try:
                data = pretty_xml(data.decode("utf-8", errors="replace")).encode("utf-8")
            except SongCorruptFileError:
                pass
        atomic_write_bytes(target, data)
    print(f"Unpacked {len(planned)} entry(ies) from {src.name} to: {out_dir}")
    return 0


def _validate_recipe(raw_recipe: Any) -> dict[str, Any]:
    if not isinstance(raw_recipe, dict):
        raise SongValidationError(f"Recipe JSON root must be an object, got {type(raw_recipe).__name__}")
    _check_keys(raw_recipe, _KNOWN_RECIPE_KEYS, "recipe")
    return raw_recipe


def _select_channel_editor(ed: SongSessionEditor, op: Mapping[str, Any], ctx: str) -> ChannelEditor:
    if op.get("uid") is not None:
        return ed.channel_by_uid(_req_str(op, "uid", ctx))
    if op.get("index") is not None:
        return ed.channel(_req_int(op["index"], f"{ctx}.index"))
    target = op.get("channel") if op.get("channel") is not None else op.get("label")
    if target is None:
        raise SongValidationError(f"{ctx}: must specify 'channel', 'label', 'uid', or 'index'")
    if isinstance(target, bool) or not isinstance(target, (str, int)):
        raise SongValidationError(f"{ctx}: channel selector must be string or integer")
    return ed.channel(target)


def _apply_channel_recipe_op(ed: SongSessionEditor, raw_op: Any, idx: int) -> None:
    ctx = f"channels[{idx}]"
    op = _req_mapping(raw_op, ctx)
    _check_keys(op, _CHANNEL_OP_KEYS, ctx)
    ch = _select_channel_editor(ed, op, ctx)
    if op.get("volume_db") is not None:
        ch.set_volume_db(_req_float(op["volume_db"], f"{ctx}.volume_db"))
    if op.get("gain_linear") is not None:
        ch.set_gain(_req_float(op["gain_linear"], f"{ctx}.gain_linear"))
    if op.get("pan") is not None:
        ch.set_pan(_req_float(op["pan"], f"{ctx}.pan"))
    if op.get("muted") is not None:
        ch.set_mute(_req_bool(op["muted"], f"{ctx}.muted"))
    if op.get("solo") is not None:
        ch.set_solo(_req_bool(op["solo"], f"{ctx}.solo"))
    if op.get("color") is not None:
        ch.set_color(_req_str(op, "color", ctx))
    if op.get("input_gain_db") is not None:
        ch.set_input_gain_db(_req_float(op["input_gain_db"], f"{ctx}.input_gain_db"))
    if "invert_phase_l" in op or "invert_phase_r" in op:
        inv_l = _req_bool(op["invert_phase_l"], f"{ctx}.invert_phase_l") if op.get("invert_phase_l") is not None else None
        inv_r = _req_bool(op["invert_phase_r"], f"{ctx}.invert_phase_r") if op.get("invert_phase_r") is not None else None
        ch.set_phase_invert(left=inv_l, right=inv_r)
    if op.get("clear_hardware_input") is not None and _req_bool(op["clear_hardware_input"], f"{ctx}.clear_hardware_input"):
        ch.clear_hardware_input()


def _apply_insert_recipe_op(ed: SongSessionEditor, raw_op: Any, idx: int) -> None:
    ctx = f"inserts[{idx}]"
    op = _req_mapping(raw_op, ctx)
    _check_keys(op, _INSERT_OP_KEYS, ctx)
    ch = _select_channel_editor(ed, op, ctx)
    action = _opt_str(op, "action", ctx) or "bypass"
    if action == "bypass":
        post = _req_bool(op["post_fader"], f"{ctx}.post_fader") if op.get("post_fader") is not None else False
        ch.set_insert_bypass(_req_str(op, "slot", ctx), _req_bool(op.get("bypassed"), f"{ctx}.bypassed"), post_fader=post)
    elif action == "inject_mixtool":
        ch.inject_mixtool_trim(
            gain_db=_req_float(op["gain_db"], f"{ctx}.gain_db") if op.get("gain_db") is not None else 0.0,
            invert_phase_l=_req_bool(op["invert_phase_l"], f"{ctx}.invert_phase_l") if op.get("invert_phase_l") is not None else False,
            invert_phase_r=_req_bool(op["invert_phase_r"], f"{ctx}.invert_phase_r") if op.get("invert_phase_r") is not None else False,
            bypassed=_req_bool(op["bypassed"], f"{ctx}.bypassed") if op.get("bypassed") is not None else False,
        )
    elif action == "inject_slot1":
        spec = SongInsertSpec(
            name=_req_str(op, "name", ctx),
            class_id=_opt_str(op, "class_id", ctx) or "",
            bypassed=_req_bool(op["bypassed"], f"{ctx}.bypassed") if op.get("bypassed") is not None else False,
            post_fader=_req_bool(op["post_fader"], f"{ctx}.post_fader") if op.get("post_fader") is not None else False,
            preset_type=_opt_str(op, "preset_type", ctx) or "",
            category=_opt_str(op, "category", ctx) or "AudioEffect",
            sub_category=_opt_str(op, "sub_category", ctx) or "",
        )
        ch.inject_insert_slot1(spec, post_fader=spec.post_fader)
    else:
        raise SongValidationError(f"{ctx}: unsupported insert action {action!r}")


def _apply_folder_recipe_ops(ed: SongSessionEditor, recipe: Mapping[str, Any]) -> None:
    for idx, raw_op in enumerate(_req_list(recipe.get("add_folders", []), "add_folders")):
        ctx = f"add_folders[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _ADD_FOLDER_KEYS, ctx)
        ed.add_folder(
            _req_str(op, "name", ctx),
            parent_folder=_opt_str(op, "parent_folder", ctx),
            color=_opt_str(op, "color", ctx),
            expanded=_req_bool(op["expanded"], f"{ctx}.expanded") if op.get("expanded") is not None else True,
        )
    for idx, raw_op in enumerate(_req_list(recipe.get("add_bus_folders", []), "add_bus_folders")):
        ctx = f"add_bus_folders[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _ADD_BUS_FOLDER_KEYS, ctx)
        ed.add_bus_folder(
            _req_str(op, "name", ctx),
            volume_db=_req_float(op["volume_db"], f"{ctx}.volume_db") if op.get("volume_db") is not None else 0.0,
            pan=_req_float(op["pan"], f"{ctx}.pan") if op.get("pan") is not None else 0.0,
            output_name=_opt_str(op, "output_name", ctx) or "Main",
            color=_opt_str(op, "color", ctx),
            expanded=_req_bool(op["expanded"], f"{ctx}.expanded") if op.get("expanded") is not None else True,
            parent_folder=_opt_str(op, "parent_folder", ctx),
        )
    for idx, raw_op in enumerate(_req_list(recipe.get("folders", []), "folders")):
        ctx = f"folders[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _FOLDER_STATE_KEYS, ctx)
        ed.set_folder_expanded(_req_str(op, "name", ctx), expanded=_req_bool(op.get("expanded"), f"{ctx}.expanded"))


def _apply_track_recipe_ops(ed: SongSessionEditor, recipe: Mapping[str, Any]) -> None:
    for idx, raw_op in enumerate(_req_list(recipe.get("add_tracks", []), "add_tracks")):
        ctx = f"add_tracks[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _ADD_TRACK_KEYS, ctx)
        ed.add_audio_track(
            _req_str(op, "name", ctx),
            format=_opt_str(op, "format", ctx) or "Stereo",
            volume_db=_req_float(op["volume_db"], f"{ctx}.volume_db") if op.get("volume_db") is not None else 0.0,
            pan=_req_float(op["pan"], f"{ctx}.pan") if op.get("pan") is not None else 0.0,
            input_gain_db=_req_float(op["input_gain_db"], f"{ctx}.input_gain_db") if op.get("input_gain_db") is not None else 0.0,
            output_name=_opt_str(op, "output_name", ctx),
            vca_parent=_opt_str(op, "vca_parent", ctx),
            color=_opt_str(op, "color", ctx),
            parent_folder=_opt_str(op, "parent_folder", ctx),
            document_path=_opt_str(op, "document_path", ctx),
        )
    for idx, raw_op in enumerate(_req_list(recipe.get("rename_tracks", []), "rename_tracks")):
        ctx = f"rename_tracks[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _RENAME_TRACK_KEYS, ctx)
        ren_ch = _req_bool(op["rename_channel"], f"{ctx}.rename_channel") if op.get("rename_channel") is not None else True
        ed.rename_track(_req_str(op, "old_name", ctx), _req_str(op, "new_name", ctx), rename_channel=ren_ch)


def _apply_preset_and_relink_ops(ed: SongSessionEditor, recipe: Mapping[str, Any]) -> None:
    for idx, raw_op in enumerate(_req_list(recipe.get("presets", []), "presets")):
        ctx = f"presets[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _PRESET_OP_KEYS, ctx)
        kind = _opt_str(op, "kind", ctx) or "json"
        if kind == "json":
            if "value" not in op:
                raise SongValidationError(f"{ctx}: missing required field 'value'")
            ed.patch_json_preset(_req_str(op, "entry", ctx), param_path=_req_str(op, "param_path", ctx), value=op["value"])
        elif kind == "xml":
            ed.patch_xml_preset(
                _req_str(op, "entry", ctx),
                attr_name=_req_str(op, "attr_name", ctx),
                value=_req_str(op, "value", ctx),
                xid=_opt_str(op, "xid", ctx) or "ParameterData",
            )
        else:
            raise SongValidationError(f"{ctx}: unsupported preset kind {kind!r}")
    for idx, raw_op in enumerate(_req_list(recipe.get("relink", []), "relink")):
        ctx = f"relink[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _RELINK_OP_KEYS, ctx)
        action = _opt_str(op, "action", ctx) or "prefix"
        if action == "clip":
            ed.relink_clip(media_id=_req_str(op, "media_id", ctx), new_path=_req_str(op, "new_path", ctx))
        elif action == "prefix":
            ed.relink_prefix(old_prefix=_req_str(op, "old_prefix", ctx), new_prefix=_req_str(op, "new_prefix", ctx))
        else:
            raise SongValidationError(f"{ctx}: unsupported relink action {action!r}")


def _apply_midi_and_automation_ops(ed: SongSessionEditor, recipe: Mapping[str, Any]) -> None:
    for idx, raw_op in enumerate(_req_list(recipe.get("midi", []), "midi")):
        ctx = f"midi[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _MIDI_OP_KEYS, ctx)
        action = _req_str(op, "action", ctx)
        entry = _req_str(op, "entry", ctx)
        if action == "transpose":
            ed.transpose_notes(entry, _req_int(op.get("semitones"), f"{ctx}.semitones"))
        elif action == "quantize":
            grid = _req_float(op["grid_beats"], f"{ctx}.grid_beats") if op.get("grid_beats") is not None else 0.25
            strength = _req_float(op["strength"], f"{ctx}.strength") if op.get("strength") is not None else 1.0
            ed.quantize_notes(entry, grid_beats=grid, strength=strength)
        elif action == "scale_velocity":
            ed.scale_velocity(entry, _req_float(op.get("factor"), f"{ctx}.factor"))
        elif action == "add_notes":
            notes: list[SongMidiNote] = []
            for n_idx, raw_n in enumerate(_req_list(op.get("notes"), f"{ctx}.notes")):
                nctx = f"{ctx}.notes[{n_idx}]"
                nm = _req_mapping(raw_n, nctx)
                _check_keys(nm, _MIDI_NOTE_KEYS, nctx)
                notes.append(
                    SongMidiNote(
                        start=_req_float(nm.get("start"), f"{nctx}.start"),
                        pitch=_req_int(nm.get("pitch"), f"{nctx}.pitch"),
                        note_id=_req_int(nm["note_id"], f"{nctx}.note_id") if nm.get("note_id") is not None else n_idx + 1,
                        length=_req_float(nm.get("length"), f"{nctx}.length"),
                        velocity=_req_float(nm["velocity"], f"{nctx}.velocity") if nm.get("velocity") is not None else 0.8,
                    )
                )
            ed.add_notes(entry, notes)
        else:
            raise SongValidationError(f"{ctx}: unsupported midi action {action!r}")

    for idx, raw_op in enumerate(_req_list(recipe.get("automation", []), "automation")):
        ctx = f"automation[{idx}]"
        op = _req_mapping(raw_op, ctx)
        _check_keys(op, _AUTO_OP_KEYS, ctx)
        action = _opt_str(op, "action", ctx) or "volume_db"
        entry = _req_str(op, "entry", ctx)
        if action == "volume_db":
            pts: list[tuple[float | None, float]] = []
            for p_idx, raw_p in enumerate(_req_list(op.get("breakpoints_db"), f"{ctx}.breakpoints_db")):
                pair = _req_list(raw_p, f"{ctx}.breakpoints_db[{p_idx}]")
                if len(pair) != 2:
                    raise SongValidationError(f"{ctx}.breakpoints_db[{p_idx}]: expected [start_or_null, db]")
                st = None if pair[0] is None else _req_float(pair[0], f"{ctx}.breakpoints_db[{p_idx}][0]")
                pts.append((st, _req_float(pair[1], f"{ctx}.breakpoints_db[{p_idx}][1]")))
            ed.set_volume_automation_db(entry, pts)
        elif action == "points":
            env_pts: list[SongEnvelopePoint] = []
            for p_idx, raw_p in enumerate(_req_list(op.get("points"), f"{ctx}.points")):
                pctx = f"{ctx}.points[{p_idx}]"
                pm = _req_mapping(raw_p, pctx)
                _check_keys(pm, _AUTO_PT_KEYS, pctx)
                st = None if pm.get("start") is None else _req_float(pm["start"], f"{pctx}.start")
                env_pts.append(SongEnvelopePoint(value=_req_float(pm.get("value"), f"{pctx}.value"), start=st))
            bip = _req_bool(op["bipolar"], f"{ctx}.bipolar") if op.get("bipolar") is not None else None
            ed.set_automation(entry, env_pts, bipolar=bip)
        else:
            raise SongValidationError(f"{ctx}: unsupported automation action {action!r}")


def _apply_meta_and_prune_ops(ed: SongSessionEditor, recipe: Mapping[str, Any]) -> None:
    if "metainfo" in recipe:
        meta = _req_mapping(recipe["metainfo"], "metainfo")
        for k, v in meta.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise SongValidationError("metainfo entries must map string keys to string values")
            ed.set_metainfo(k, v)
    if "notes" in recipe and recipe["notes"] is not None:
        ed.set_notes(_req_str(recipe, "notes", "recipe"))
    if recipe.get("audio_format") is not None:
        fmt = _req_mapping(recipe["audio_format"], "audio_format")
        _check_keys(fmt, _AUDIO_FMT_KEYS, "audio_format")
        sr = _req_int(fmt["sample_rate"], "audio_format.sample_rate") if fmt.get("sample_rate") is not None else None
        bd = _req_int(fmt["bit_depth"], "audio_format.bit_depth") if fmt.get("bit_depth") is not None else None
        ed.set_session_audio_format(sample_rate=sr, bit_depth=bd)
    if recipe.get("transport") is not None:
        tr = _req_mapping(recipe["transport"], "transport")
        _check_keys(tr, _TRANSPORT_KEYS, "transport")
        ed.set_transport(
            position_seconds=_req_float(tr["position_seconds"], "transport.position_seconds") if tr.get("position_seconds") is not None else None,
            loop_start_seconds=_req_float(tr["loop_start_seconds"], "transport.loop_start_seconds") if tr.get("loop_start_seconds") is not None else None,
            loop_end_seconds=_req_float(tr["loop_end_seconds"], "transport.loop_end_seconds") if tr.get("loop_end_seconds") is not None else None,
            loop_active=_req_bool(tr["loop_active"], "transport.loop_active") if tr.get("loop_active") is not None else None,
        )
    if "prune_empty_folders" in recipe and recipe["prune_empty_folders"] is not None:
        prune = recipe["prune_empty_folders"]
        if isinstance(prune, bool):
            if prune:
                ed.prune_empty_folders(prune_unused_folder_buses=True)
        else:
            pm = _req_mapping(prune, "prune_empty_folders")
            _check_keys(pm, _PRUNE_FOLDER_KEYS, "prune_empty_folders")
            pb = _req_bool(pm["prune_unused_folder_buses"], "prune_empty_folders.prune_unused_folder_buses") if pm.get("prune_unused_folder_buses") is not None else True
            pc = _req_bool(pm["prune_orphan_downstream_buses"], "prune_empty_folders.prune_orphan_downstream_buses") if pm.get("prune_orphan_downstream_buses") is not None else True
            ed.prune_empty_folders(prune_unused_folder_buses=pb, prune_orphan_downstream_buses=pc)
    if "prune_orphan_buses" in recipe and recipe["prune_orphan_buses"] is not None:
        if _req_bool(recipe["prune_orphan_buses"], "prune_orphan_buses"):
            ed.prune_orphan_buses()
    if "prune_unused_vcas" in recipe and recipe["prune_unused_vcas"] is not None:
        if _req_bool(recipe["prune_unused_vcas"], "prune_unused_vcas"):
            ed.prune_unused_vcas()
    if "reset_arrange_view_top" in recipe and recipe["reset_arrange_view_top"] is not None:
        rv = recipe["reset_arrange_view_top"]
        if isinstance(rv, bool):
            if rv:
                ed.reset_arrange_view_top()
        else:
            rm = _req_mapping(rv, "reset_arrange_view_top")
            _check_keys(rm, _RESET_VIEW_KEYS, "reset_arrange_view_top")
            ed.reset_arrange_view_top(
                selected_track=_req_int(rm["selected_track"], "reset_arrange_view_top.selected_track") if rm.get("selected_track") is not None else 0,
                close_console=_req_bool(rm["close_console"], "reset_arrange_view_top.close_console") if rm.get("close_console") is not None else True,
                reset_transport=_req_bool(rm["reset_transport"], "reset_arrange_view_top.reset_transport") if rm.get("reset_transport") is not None else True,
            )


def _apply_recipe(raw_song: bytes, source_path: Path, recipe: Mapping[str, Any]) -> bytes:
    with SongSessionEditor.from_bytes(raw_song, source_path=str(source_path)) as ed:
        _apply_folder_recipe_ops(ed, recipe)
        _apply_track_recipe_ops(ed, recipe)
        for idx, raw_op in enumerate(_req_list(recipe.get("channels", []), "channels")):
            _apply_channel_recipe_op(ed, raw_op, idx)
        for idx, raw_op in enumerate(_req_list(recipe.get("inserts", []), "inserts")):
            _apply_insert_recipe_op(ed, raw_op, idx)
        _apply_preset_and_relink_ops(ed, recipe)
        _apply_midi_and_automation_ops(ed, recipe)
        _apply_meta_and_prune_ops(ed, recipe)
        return ed.to_bytes(verify=True)


def _cmd_patch(args: argparse.Namespace) -> int:
    src = Path(args.source_song)
    recipe_path = Path(args.recipe_json)
    if is_unsafe_local_path(src) or is_unsafe_local_path(recipe_path):
        raise SongValidationError(f"Refusing unsafe or network input path: src={src}, recipe={recipe_path}")
    recipe_text = read_file_bounded(recipe_path, max_bytes=_MAX_RECIPE_BYTES, label="Recipe JSON").decode("utf-8")
    if _exceeds_json_depth(recipe_text, _MAX_RECIPE_JSON_DEPTH):
        raise SongValidationError(f"Recipe JSON exceeds maximum nesting depth ({_MAX_RECIPE_JSON_DEPTH})")
    recipe = _validate_recipe(json.loads(recipe_text, parse_constant=_reject_json_constant))

    recipe_suffix = _opt_str(recipe, "suffix", "recipe")
    suffix = args.suffix or recipe_suffix or recipe_path.stem
    dst = Path(args.out) if args.out is not None else src.parent / f"{src.stem}_{_slugify(str(suffix))}{src.suffix}"
    if is_unsafe_local_path(dst):
        raise SongValidationError(f"Refusing to write unsafe or network path: {dst}")
    if dst.resolve(strict=False) == src.resolve(strict=False):
        raise SongValidationError(f"Refusing to overwrite source .song file in place: {src}")
    if dst.exists() and not args.overwrite_derived:
        raise FileExistsError(f"Output already exists: {dst} (pass --overwrite-derived or choose a new --suffix)")

    raw_song = read_file_bounded(src, label=".song file")
    before_sha = sha256_bytes(raw_song)
    patched = _apply_recipe(raw_song, src, recipe)
    _ensure_safe_output_parent(dst)
    atomic_write_bytes(dst, patched)
    after_sha = sha256_bytes(read_file_bounded(src, label=".song file"))
    if before_sha != after_sha:
        raise SongCorruptFileError("Source file SHA-256 changed during patch!")
    print(f"Wrote patched song: {dst}")
    print(f"Source immutability verified: {src.name} (sha256={after_sha[:12]})")
    return 0


def _add_inspection_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    for name, fn, help_text in (
        ("info", _cmd_info, "Show song metadata, integrity, and arrangement summary"),
        ("tracks", _cmd_tracks, "List arrange tracks"),
        ("mixer", _cmd_mixer, "List mixer channels"),
        ("health", _cmd_health, "Run session health checks"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("song", help="Path to .song file")
        p.add_argument("--json", action="store_true", help="Emit JSON output")
        p.set_defaults(func=fn)

    p_plug = sub.add_parser("plugins", help="Inspect decoded insert plugin states and state clusters")
    p_plug.add_argument("song", help="Path to .song file")
    p_plug.add_argument("--plugin", action="append", default=None, help="Filter by plugin name substring (repeatable)")
    p_plug.add_argument("--channel", "--track", dest="channel", type=str, default=None, help="Filter by channel name/label substring")
    p_plug.add_argument("--diffs-only", action="store_true", help="Only show plugins with >1 distinct preset state")
    p_plug.add_argument("--summary", action="store_true", help="Show aggregate format and plugin counts")
    p_plug.add_argument("--json", action="store_true", help="Emit JSON output")
    p_plug.set_defaults(func=_cmd_plugins)

    p_ver = sub.add_parser("verify", help="Verify .song ZIP structure and CRC integrity")
    p_ver.add_argument("song")
    p_ver.add_argument("--no-crc", action="store_true")
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    p_rel = sub.add_parser("relink", help="Audit media pool paths and search for missing files")
    p_rel.add_argument("song")
    p_rel.add_argument("--search-dir", action="append", default=[])
    p_rel.add_argument("--json", action="store_true")
    p_rel.set_defaults(func=_cmd_relink)

    p_diff = sub.add_parser("diff", help="Diff two .song files semantically and by ZIP entry")
    p_diff.add_argument("song_a")
    p_diff.add_argument("song_b")
    p_diff.add_argument("--json", action="store_true")
    p_diff.set_defaults(func=_cmd_diff)

    p_gr = sub.add_parser("graph", help="Export signal-flow routing graph (HTML, Mermaid, GraphML, or JSON)")
    p_gr.add_argument("song")
    p_gr.add_argument("--format", choices=("html", "mermaid", "graphml", "json"), default="html")
    p_gr.add_argument("--view", choices=("main", "sends", "vca"), default="main")
    p_gr.add_argument("--title", type=str, default=None)
    p_gr.add_argument("--focus", action="append", default=None)
    p_gr.add_argument("--no-sends", action="store_true")
    vca_grp = p_gr.add_mutually_exclusive_group()
    vca_grp.add_argument("--include-vcas", "--vcas", dest="include_vcas", action="store_true")
    vca_grp.add_argument("--no-vcas", action="store_true")
    p_gr.add_argument("--folders", action="store_true")
    p_gr.add_argument("-o", "--out", "--output", dest="out", default=None)
    p_gr.set_defaults(func=_cmd_graph)


def _add_mutation_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_patch = sub.add_parser("patch", help="Apply a declarative JSON recipe into a new suffixed .song file")
    p_patch.add_argument("source_song", type=Path)
    p_patch.add_argument("recipe_json", type=Path)
    p_patch.add_argument("--suffix", type=str, default=None)
    p_patch.add_argument("-o", "--out", type=Path, default=None)
    p_patch.add_argument("--overwrite-derived", action="store_true")
    p_patch.set_defaults(func=_cmd_patch)

    p_gen = sub.add_parser("gen-missing", help="Synthesize placeholder WAV files for missing session media")
    p_gen.add_argument("song", type=Path)
    p_gen.add_argument("--out-dir", type=Path, default=None)
    p_gen.add_argument("--mode", choices=("silence", "sine"), default="silence")
    p_gen.add_argument("--freq", type=float, default=1000.0)
    p_gen.add_argument("--gain-db", type=float, default=-18.0)
    p_gen.add_argument("--duration", type=float, default=1.0)
    p_gen.add_argument("--dry-run", action="store_true")
    p_gen.add_argument("--overwrite", action="store_true")
    p_gen.add_argument("--json", action="store_true")
    p_gen.set_defaults(func=_cmd_gen_missing)

    p_unp = sub.add_parser("unpack", help="Safely unpack .song archive entries into a directory for inspection")
    p_unp.add_argument("song", type=Path)
    p_unp.add_argument("-o", "--out", type=Path, required=True)
    p_unp.add_argument("--pretty-xml", action="store_true", help="Pretty-print extracted XML/.fxpreset files")
    p_unp.add_argument("--overwrite", action="store_true", help="Allow overwriting existing files in output directory")
    p_unp.set_defaults(func=_cmd_unpack)

    p_new = sub.add_parser("new", help="Synthesize a blank .song file with zero donors")
    p_new.add_argument("output")
    p_new.add_argument("--title", default="Untitled Song")
    p_new.add_argument("--sample-rate", type=int, default=48000)
    p_new.add_argument("--bit-depth", type=int, default=24)
    p_new.add_argument("--bpm", type=float, default=120.0)
    p_new.set_defaults(func=_cmd_new)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="songlib",
        description="Inspect, graph, diff, unpack, synthesize, and safely patch Fender Studio Pro / Studio One .song files.",
    )
    parser.add_argument("--version", action="version", version=f"songlib {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    _add_inspection_parsers(sub)
    _add_mutation_parsers(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (SongError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
