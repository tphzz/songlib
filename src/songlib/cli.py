"""Command-line interface for inspecting, verifying, diffing, and graphing ``.song`` files (L5)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import asdict
import json
from pathlib import Path
import sys

from ._core.io import atomic_write_bytes
from ._core.models import SongError
from ._version import __version__
from .builder import SongSessionBuilder
from .diagnostics import check_song_archive, diff_songs
from .session import SongSession


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, default=str))


def _cmd_info(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    summary = sess.summarize_arrangement()
    if args.json:
        _print_json({"info": asdict(sess.info), "summary": asdict(summary)})
        return 0
    print(f"Title:       {sess.info.title or Path(args.song).stem}")
    print(f"Generator:   {sess.info.generator or 'Unknown'}")
    print(f"Format:      {sess.info.sample_rate or '?'} Hz / {sess.info.bit_depth or '?'}-bit")
    print(f"Tempo:       {sess.info.tempo_bpm:.2f} BPM")
    print(f"Tracks:      {summary.track_count} ({summary.audio_track_count} audio, {summary.instrument_track_count} inst, {summary.folder_track_count} folders)")
    print(f"Channels:    {summary.channel_count}")
    print(f"Events/MIDI: {summary.total_events} events, {summary.total_notes} notes")
    print(f"Media clips: {len(sess.media)}")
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


def _cmd_plugins(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    summary = sess.summarize_plugins()
    if args.json:
        _print_json(summary)
        return 0
    print(f"Total plugin instances: {summary['total_instances']} ({summary['unique_plugins']} unique, {summary['bypassed_instances']} bypassed)")
    for fmt, cnt in summary["by_format"].items():
        print(f"  {fmt:<8} {cnt}")
    for name, cnt in summary["by_name"].items():
        print(f"  {cnt:3d}x  {name}")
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
    if d.channel_changes:
        print("Channel changes:")
        for name, delta in d.channel_changes.items():
            print(f"  {name}: {delta}")
    return 0


def _cmd_graph(args: argparse.Namespace) -> int:
    sess = SongSession.open(args.song)
    fmt = args.format
    if fmt == "mermaid":
        text = sess.to_mermaid(include_sends=not args.no_sends, include_vcas=args.vcas, include_folders=args.folders)
    elif fmt == "graphml":
        text = sess.to_graphml(include_sends=not args.no_sends, include_vcas=args.vcas, include_folders=args.folders)
    elif fmt == "json":
        text = sess.to_routing_json(include_sends=not args.no_sends, include_vcas=args.vcas, include_folders=args.folders)
    else:
        text = sess.to_routing_html(include_sends=not args.no_sends, include_vcas=args.vcas, include_folders=args.folders)
    if args.output:
        atomic_write_bytes(args.output, text.encode("utf-8"))
        print(f"Wrote {fmt} routing graph to {args.output}")
    else:
        print(text, end="")
    return 0


def _cmd_new(args: argparse.Namespace) -> int:
    builder = SongSessionBuilder(
        title=args.title,
        sample_rate=args.sample_rate,
        bit_depth=args.bit_depth,
        tempo_bpm=args.bpm,
    )
    out = builder.save(args.output)
    print(f"Created blank .song at {out}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="songlib", description="Fender Studio Pro / Studio One .song CLI")
    parser.add_argument("--version", action="version", version=f"songlib {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, fn, help_text in (
        ("info", _cmd_info, "Show song metadata and arrangement summary"),
        ("tracks", _cmd_tracks, "List arrange tracks"),
        ("mixer", _cmd_mixer, "List mixer channels"),
        ("plugins", _cmd_plugins, "Summarize insert plugins"),
        ("health", _cmd_health, "Run session health checks"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("song", help="Path to .song file")
        p.add_argument("--json", action="store_true", help="Emit JSON output")
        p.set_defaults(func=fn)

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

    p_gr = sub.add_parser("graph", help="Export signal-flow routing graph")
    p_gr.add_argument("song")
    p_gr.add_argument("--format", choices=("mermaid", "graphml", "json", "html"), default="mermaid")
    p_gr.add_argument("--output", "-o", default=None)
    p_gr.add_argument("--no-sends", action="store_true")
    p_gr.add_argument("--vcas", action="store_true")
    p_gr.add_argument("--folders", action="store_true")
    p_gr.set_defaults(func=_cmd_graph)

    p_new = sub.add_parser("new", help="Synthesize a blank .song file with zero donors")
    p_new.add_argument("output")
    p_new.add_argument("--title", default="Untitled Song")
    p_new.add_argument("--sample-rate", type=int, default=48000)
    p_new.add_argument("--bit-depth", type=int, default=24)
    p_new.add_argument("--bpm", type=float, default=120.0)
    p_new.set_defaults(func=_cmd_new)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (SongError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
