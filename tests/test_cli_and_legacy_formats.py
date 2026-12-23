"""Unit tests for the ptxlib-parity CLI subcommands and Studio One 4-7 legacy .song compatibility."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

from songlib import (
    SongClipSpec,
    SongInsertSpec,
    SongSendSpec,
    SongSession,
    SongSessionBuilder,
)
from songlib.cli import main as cli_main
from songlib.lowlevel import build_mixtool_fxpreset_bytes


def _build_rich_song(path: Path) -> Path:
    mix_a = build_mixtool_fxpreset_bytes(gain_db=-3.0)
    mix_b = build_mixtool_fxpreset_bytes(gain_db=-6.0)
    (
        SongSessionBuilder(title="CLI Mix", sample_rate=48000, bit_depth=24, tempo_bpm=120.0)
        .add_bus_folder("Drums", volume_db=-1.0)
        .add_bus("Hall", kind="FXChannel", output_name="Main")
        .add_vca("VCA All")
        .add_audio_track(
            "Kick",
            format="Mono",
            parent_folder="Drums",
            vca_parent="VCA All",
            clips=(
                SongClipSpec(
                    name="kick_take",
                    file_path="C:/MissingMedia/kick_take.wav",
                    start_seconds=0.0,
                    length_seconds=0.1,
                    sample_rate=48000,
                    bit_depth=24,
                    channels=1,
                    frame_count=4800,
                ),
            ),
            inserts=(
                SongInsertSpec(
                    name="Mixtool",
                    class_id="{E4380A6C-D394-4C94-9E90-4A3114620407}",
                    preset_type="fxpreset",
                    sub_category="(Native)/Tool",
                    preset_bytes=mix_a,
                ),
                SongInsertSpec(
                    name="FabFilter Pro-Q 4",
                    class_id="{8A1B2C3D-1111-5555-8888-1234567890AB}",
                    preset_type="clappreset",
                    sub_category="CLAP/Equalizer",
                    preset_bytes=b"STATE_SAME",
                ),
            ),
            sends=(SongSendSpec(destination_name="Hall", level_db=-12.0),),
        )
        .add_audio_track(
            "Snare",
            format="Mono",
            parent_folder="Drums",
            inserts=(
                SongInsertSpec(
                    name="Mixtool",
                    class_id="{E4380A6C-D394-4C94-9E90-4A3114620407}",
                    preset_type="fxpreset",
                    sub_category="(Native)/Tool",
                    preset_bytes=mix_b,
                ),
                SongInsertSpec(
                    name="FabFilter Pro-Q 4",
                    class_id="{8A1B2C3D-1111-5555-8888-1234567890AB}",
                    preset_type="clappreset",
                    sub_category="CLAP/Equalizer",
                    preset_bytes=b"STATE_SAME",
                ),
            ),
        )
        .save(path)
    )
    return path


def test_cli_info_plugins_clustering_graph_and_error_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    song_path = _build_rich_song(tmp_path / "mix.song")

    assert cli_main(["info", str(song_path), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["file"] == "mix.song"
    assert len(info["sha256"]) == 64
    assert info["archive_valid"] is True
    assert info["inserts"] == 4
    assert info["sends"] == 1

    # Plugins clustering: --diffs-only keeps Mixtool (2 states) and drops Pro-Q 4 (1 identical state)
    assert cli_main(["plugins", str(song_path), "--diffs-only", "--json"]) == 0
    diff_recs = json.loads(capsys.readouterr().out)
    assert {r["plugin"] for r in diff_recs} == {"Mixtool"}

    assert cli_main(["plugins", str(song_path), "--plugin", "Pro-Q", "--channel", "Kick", "--json"]) == 0
    filtered = json.loads(capsys.readouterr().out)
    assert len(filtered) == 1 and filtered[0]["format"] == "CLAP" and filtered[0]["channel"] == "Kick"

    assert cli_main(["plugins", str(song_path)]) == 0
    text_out = capsys.readouterr().out
    assert "## FabFilter Pro-Q 4 [CLAP] (2 instances, 1 distinct states)" in text_out
    assert "## Mixtool [Stock] (2 instances, 2 distinct states)" in text_out

    # Graph defaults to HTML, supports --focus/--view/--title, and refuses overwriting source .song
    html_out = tmp_path / "signal_flow.html"
    assert cli_main(["graph", str(song_path), "--view", "sends", "--focus", "Kick", "--title", "Kick Flow", "-o", str(html_out)]) == 0
    html_txt = html_out.read_text(encoding="utf-8")
    assert "Kick Flow" in html_txt and '"default_view":"sends"' in html_txt
    capsys.readouterr()

    assert cli_main(["graph", str(song_path), "-o", str(song_path)]) == 2
    assert "Refusing to overwrite source" in capsys.readouterr().err

    # Verify corrupt archive returns exit code 2
    bad_zip = tmp_path / "corrupt.song"
    bad_zip.write_bytes(b"not a zip")
    assert cli_main(["verify", str(bad_zip), "--no-crc"]) == 2
    assert "INVALID:" in capsys.readouterr().out


def test_cli_patch_recipe_immutable_source_and_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = _build_rich_song(tmp_path / "template.song")
    orig_sha = hashlib.sha256(src.read_bytes()).hexdigest()

    recipe = {
        "suffix": "mix prep",
        "description": "Prepare mix template",
        "metainfo": {"Document:Title": "Mix Prep Title"},
        "notes": "Prepared via CLI recipe",
        "audio_format": {"sample_rate": 48000, "bit_depth": 24},
        "add_bus_folders": [{"name": "Bass", "volume_db": -2.0}],
        "add_tracks": [{"name": "Bass DI", "format": "Mono", "parent_folder": "Bass"}],
        "rename_tracks": [{"old_name": "Snare", "new_name": "Snare Top"}],
        "channels": [{"channel": "Kick", "volume_db": -4.5, "pan": -0.25, "input_gain_db": 2.0}],
        "inserts": [{"channel": "Bass DI", "action": "inject_mixtool", "gain_db": -3.5}],
        "relink": [{"action": "prefix", "old_prefix": "C:/MissingMedia", "new_prefix": "D:/StudioAudio"}],
        "reset_arrange_view_top": True,
    }
    recipe_path = tmp_path / "recipe.json"
    recipe_path.write_text(json.dumps(recipe), encoding="utf-8")

    assert cli_main(["patch", str(src), str(recipe_path)]) == 0
    out_msg = capsys.readouterr().out
    derived = tmp_path / "template_mix-prep.song"
    assert derived.is_file()
    assert "Source immutability verified" in out_msg
    assert hashlib.sha256(src.read_bytes()).hexdigest() == orig_sha

    patched = SongSession.open(derived)
    assert patched.info.title == "Mix Prep Title"
    assert patched.notes_text == "Prepared via CLI recipe"
    assert patched.find_channel("Kick").volume_db == pytest.approx(-4.5, abs=1e-2)
    assert patched.find_channel("Kick").input_gain_db == pytest.approx(2.0, abs=1e-2)
    assert patched.find_track("Snare Top").name == "Snare Top"
    assert patched.find_channel("Bass DI").inserts[0].name == "Mixtool"
    assert patched.media[0].file_path == "D:/StudioAudio/kick_take.wav"

    # Existing derived file refused without --overwrite-derived, accepted with it
    assert cli_main(["patch", str(src), str(recipe_path)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert cli_main(["patch", str(src), str(recipe_path), "--overwrite-derived"]) == 0
    capsys.readouterr()

    # Unknown top-level key and excessive JSON nesting depth rejected
    bad_key_path = tmp_path / "bad_key.json"
    bad_key_path.write_text(json.dumps({"not_a_key": 1}), encoding="utf-8")
    assert cli_main(["patch", str(src), str(bad_key_path), "--suffix", "x"]) == 2
    assert "unknown key" in capsys.readouterr().err

    deep_path = tmp_path / "deep.json"
    deep_path.write_text("[" * 140 + "]" * 140, encoding="utf-8")
    assert cli_main(["patch", str(src), str(deep_path), "--suffix", "y"]) == 2
    assert "nesting depth" in capsys.readouterr().err


def test_cli_gen_missing_relink_and_unpack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    song_path = _build_rich_song(tmp_path / "session.song")
    assert cli_main(["relink", str(song_path)]) == 1
    assert "[MISSING]" in capsys.readouterr().out

    # Dry-run gen-missing into a custom directory creates nothing
    custom_dir = tmp_path / "placeholders"
    assert cli_main(["gen-missing", str(song_path), "--out-dir", str(custom_dir), "--dry-run", "--json"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True and len(dry["created_files"]) == 1
    assert not (custom_dir / "kick_take.wav").exists()

    # Real run creates sine placeholder; second run skips existing unless --overwrite
    assert cli_main(["gen-missing", str(song_path), "--out-dir", str(custom_dir), "--mode", "sine", "--freq", "440", "--json"]) == 0
    real = json.loads(capsys.readouterr().out)
    assert len(real["created_files"]) == 1 and (custom_dir / "kick_take.wav").is_file()

    assert cli_main(["gen-missing", str(song_path), "--out-dir", str(custom_dir), "--json"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["created_files"] == [] and len(again["skipped_existing"]) == 1

    assert cli_main(["gen-missing", str(song_path), "--out-dir", str(custom_dir), "--overwrite", "--json"]) == 0
    overwritten = json.loads(capsys.readouterr().out)
    assert len(overwritten["created_files"]) == 1

    # Generating into song's Media/ folder makes relink resolve automatically
    assert cli_main(["gen-missing", str(song_path), "--json"]) == 0
    capsys.readouterr()
    assert cli_main(["relink", str(song_path)]) == 0
    capsys.readouterr()

    # Unpack with --pretty-xml extracts safely and refuses overwrite unless --overwrite
    unpack_dir = tmp_path / "unpacked"
    assert cli_main(["unpack", str(song_path), "-o", str(unpack_dir), "--pretty-xml"]) == 0
    assert (unpack_dir / "Song" / "song.xml").is_file()
    assert "  <Attributes" in (unpack_dir / "Song" / "song.xml").read_text(encoding="utf-8")
    capsys.readouterr()

    assert cli_main(["unpack", str(song_path), "-o", str(unpack_dir)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert cli_main(["unpack", str(song_path), "-o", str(unpack_dir), "--overwrite"]) == 0
    capsys.readouterr()


def test_legacy_studio_one_v4_to_v7_xml_variants_read_and_surgical_patch() -> None:
    metainfo_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MetaInformation>\n'
        '  <Attribute id="Document:Title" value="Legacy S1v5 Mix"/>\n'
        '  <Attribute id="Document:Generator" value="Studio One/5.5.2"/>\n'
        '  <Attribute id="Media:SampleRate" value="44100"/>\n'
        '  <Attribute id="Media:BitDepth" value="24"/>\n'
        '</MetaInformation>\n'
    )
    song_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Song>\n'
        '  <Attributes x:id="Root">\n'
        '    <Attributes x:id="timeContext" sampleRate="44100">\n'
        '      <TempoMap><TempoMapSegment tempo="0.5"/></TempoMap>\n'
        '    </Attributes>\n'
        '    <List x:id="Tracks">\n'
        '      <FolderTrack name="LegacyDrums">\n'
        '        <List x:id="Tracks">\n'
        '          <MediaTrack name="OldKick" mediaType="Audio" channelID="{11111111-1111-1111-1111-111111111111}"/>\n'
        '        </List>\n'
        '      </FolderTrack>\n'
        '    </List>\n'
        '  </Attributes>\n'
        '</Song>\n'
    )
    mixer_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<AudioMixer>\n'
        '  <AudioChannel name="OldKick" label="OldKick" uid="{11111111-1111-1111-1111-111111111111}" gain="0.5" pan="0.75" mute="0" solo="0">\n'
        '    <Connection x:id="destination" friendlyName="DrumBus" objectID="{22222222-2222-2222-2222-222222222222}/Input"/>\n'
        '    <Connection x:id="vca" friendlyName="LegacyVCA" objectID="{33333333-3333-3333-3333-333333333333}/Output"/>\n'
        '  </AudioChannel>\n'
        '  <BusChannel name="DrumBus" label="DrumBus" uid="{22222222-2222-2222-2222-222222222222}" gain="1.0" pan="0.5"/>\n'
        '  <VCAChannel name="LegacyVCA" label="LegacyVCA" uid="{33333333-3333-3333-3333-333333333333}" gain="1.0"/>\n'
        '</AudioMixer>\n'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metainfo.xml", metainfo_xml)
        zf.writestr("Song/song.xml", song_xml)
        zf.writestr("Devices/audiomixer.xml", mixer_xml)
    raw = buf.getvalue()

    sess = SongSession.from_bytes(raw)
    assert sess.info.title == "Legacy S1v5 Mix"
    assert sess.info.sample_rate == 44100
    assert sess.warnings == ()
    assert sess.find_track("OldKick").parent_folder == "LegacyDrums"

    kick = sess.find_channel("OldKick")
    assert kick.kind == "AudioChannel"
    assert kick.has_panner_node is False
    assert kick.pan == pytest.approx(-0.5, abs=1e-4)
    assert kick.output_name == "DrumBus"
    assert kick.vca_parent == "LegacyVCA"

    # Surgical edit on legacy attribute-pan channel works cleanly without optional XML entries
    with sess.edit() as ed:
        ed.channel("OldKick").set_volume_db(-3.0).set_pan(0.5).set_mute(True)
        patched_bytes = ed.to_bytes(verify=True)

    patched = SongSession.from_bytes(patched_bytes)
    pk = patched.find_channel("OldKick")
    assert pk.volume_db == pytest.approx(-3.0, abs=1e-2)
    assert pk.pan == pytest.approx(0.5, abs=1e-3)
    assert pk.muted is True


def test_cli_recipe_strict_validation_and_extended_sections(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = _build_rich_song(tmp_path / "strict.song")

    malformed_cases = [
        '{"add_tracks": [{}]}',
        '{"channels": "Kick"}',
        '{"metainfo": null}',
        '{"channels": [{"channel": "Kick", "muted": "false"}]}',
        '{"channels": [{"index": true, "volume_db": -1.0}]}',
        '{"channels": [{"channel": "Kick", "volume_db": [1]}]}',
        '{"channels": [{"channel": "Kick", "vol_db": -6.0}]}',
        '{"channels": [{"channel": "Kick", "volume_db": NaN}]}',
        '{"automation": [{"entry": "Envelopes/a.envelopex", "breakpoints_db": [[]]}]}',
    ]
    for idx, payload in enumerate(malformed_cases):
        rpath = tmp_path / f"bad_{idx}.json"
        rpath.write_text(payload, encoding="utf-8")
        assert cli_main(["patch", str(src), str(rpath), "--suffix", f"bad{idx}"]) == 2
        assert capsys.readouterr().err.startswith("Error:")

    # Extended valid sections: transport, inserts bypass, plugins --summary with filter, new invalid bpm leaves no dirs
    ext_recipe = {
        "suffix": "ext",
        "transport": {"position_seconds": 4.0, "loop_active": True},
        "inserts": [{"channel": "Kick", "action": "bypass", "slot": "FX01", "bypassed": True}],
        "prune_empty_folders": {"prune_unused_folder_buses": True},
        "prune_unused_vcas": True,
    }
    ext_path = tmp_path / "ext.json"
    ext_path.write_text(json.dumps(ext_recipe), encoding="utf-8")
    assert cli_main(["patch", str(src), str(ext_path)]) == 0
    capsys.readouterr()
    ext_sess = SongSession.open(tmp_path / "strict_ext.song")
    assert ext_sess.find_channel("Kick").inserts[0].bypassed is True
    assert ext_sess.info.transport is not None and ext_sess.info.transport.loop_active is True

    # plugins --summary honors --plugin filter
    assert cli_main(["plugins", str(src), "--plugin", "Pro-Q", "--summary", "--json"]) == 0
    filt_summary = json.loads(capsys.readouterr().out)
    assert filt_summary["total_instances"] == 2 and filt_summary["by_format"] == {"CLAP": 2}

    # new with invalid --bpm must not create parent directories
    bad_new_dir = tmp_path / "never_created"
    assert cli_main(["new", str(bad_new_dir / "bad.song"), "--bpm", "-5"]) == 2
    assert not bad_new_dir.exists()
    capsys.readouterr()

    # gen-missing with extreme --gain-db returns clean exit code 2 (no OverflowError)
    assert cli_main(["gen-missing", str(src), "--out-dir", str(tmp_path / "gm"), "--mode", "sine", "--gain-db", "10000"]) == 2
    assert "gain_db" in capsys.readouterr().err

    # Fallback Windows reserved media_id ('CON') generates safe clip_CON.wav instead of crashing
    res_song = tmp_path / "reserved_media.song"
    (
        SongSessionBuilder(title="Reserved Media")
        .add_audio_track(
            "Track",
            clips=(
                SongClipSpec(
                    name="CON",
                    file_path="C:/Missing/CON.wav",
                    sample_rate=48000,
                    bit_depth=24,
                    channels=1,
                    frame_count=480,
                ),
            ),
        )
        .save(res_song)
    )
    res_out = tmp_path / "res_out"
    assert cli_main(["gen-missing", str(res_song), "--out-dir", str(res_out), "--json"]) == 0
    res_json = json.loads(capsys.readouterr().out)
    assert len(res_json["created_files"]) == 1 and Path(res_json["created_files"][0]).is_file()


def test_cli_unpack_blocks_source_overwrite_reserved_names_and_collisions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base_bytes = SongSessionBuilder(title="Unpack Guard").add_audio_track("Kick").to_bytes()

    def _add_entries(dest: Path, extras: list[tuple[str, bytes]]) -> Path:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(base_bytes), "r") as zin:
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    zout.writestr(info, zin.read(info.filename))
                for name, data in extras:
                    zout.writestr(name, data)
        dest.write_bytes(out.getvalue())
        return dest

    # 1. Member matching source filename must never overwrite source .song even with --overwrite
    evil_dir = tmp_path / "evil_case"
    evil_dir.mkdir()
    evil_song = _add_entries(evil_dir / "evil.song", [("evil.song", b"CLOBBER")])
    orig_sha = hashlib.sha256(evil_song.read_bytes()).hexdigest()
    assert cli_main(["unpack", str(evil_song), "-o", str(evil_dir), "--overwrite"]) == 2
    assert hashlib.sha256(evil_song.read_bytes()).hexdigest() == orig_sha
    capsys.readouterr()

    # 2. Windows reserved device name rejected BEFORE any file is written (no partial unpack)
    con_song = _add_entries(tmp_path / "con.song", [("Presets/CON.xml", b"<x/>")])
    con_out = tmp_path / "con_out"
    assert cli_main(["unpack", str(con_song), "-o", str(con_out)]) == 2
    assert not con_out.exists()
    capsys.readouterr()

    # 3. Case-colliding members rejected without clobbering
    case_song = _add_entries(tmp_path / "case.song", [("Presets/Mix.xml", b"<a/>"), ("Presets/mix.xml", b"<b/>")])
    case_out = tmp_path / "case_out"
    assert cli_main(["unpack", str(case_song), "-o", str(case_out)]) == 2
    assert not case_out.exists()
    capsys.readouterr()

    # 4. File vs directory prefix conflict rejected
    conflict_song = _add_entries(tmp_path / "conflict.song", [("Sub", b"file"), ("Sub/child.xml", b"<c/>")])
    conflict_out = tmp_path / "conflict_out"
    assert cli_main(["unpack", str(conflict_song), "-o", str(conflict_out)]) == 2
    assert not conflict_out.exists()
    capsys.readouterr()

    # 5. Unpacking over an existing regular file target directory rejected
    reg_file = tmp_path / "not_a_dir.txt"
    reg_file.write_text("hi", encoding="utf-8")
    assert cli_main(["unpack", str(con_song), "-o", str(reg_file)]) == 2
    capsys.readouterr()


def test_legacy_studio_one_v4_to_v7_orphan_bus_pruning_and_cli_recipe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from songlib.patches import SongBuffer, prune_orphan_buses

    metainfo_xml = (
        '<?xml version="1.0" encoding="UTF-8"?><MetaInformation>'
        '<Attribute id="Document:Title" value="Legacy Prune"/>'
        '<Attribute id="Media:SampleRate" value="48000"/>'
        "</MetaInformation>"
    )
    song_xml = (
        '<?xml version="1.0" encoding="UTF-8"?><Song><Attributes x:id="Root"><List x:id="Tracks">'
        '<FolderTrack name="LegBus" channelID="{22222222-2222-2222-2222-222222222222}">'
        '<List x:id="Tracks"><MediaTrack name="OldKick" channelID="{11111111-1111-1111-1111-111111111111}"/></List>'
        "</FolderTrack></List></Attributes></Song>"
    )
    mixer_xml = (
        '<?xml version="1.0" encoding="UTF-8"?><AudioMixer>'
        '<AudioChannel name="OldKick" label="OldKick" uid="{11111111-1111-1111-1111-111111111111}">'
        '<Connection x:id="vca" friendlyName="OrphanBus" objectID="{33333333-3333-3333-3333-333333333333}/Output"/>'
        "</AudioChannel>"
        '<BusChannel name="LegBus" label="LegBus" uid="{22222222-2222-2222-2222-222222222222}"/>'
        '<BusChannel name="OrphanBus" label="OrphanBus" uid="{44444444-4444-4444-4444-444444444444}"/>'
        '<VCAChannel name="LegacyVCA" label="LegacyVCA" uid="{33333333-3333-3333-3333-333333333333}"/>'
        "</AudioMixer>"
    )
    raw_io = io.BytesIO()
    with zipfile.ZipFile(raw_io, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metainfo.xml", metainfo_xml)
        zf.writestr("Song/song.xml", song_xml)
        zf.writestr("Devices/audiomixer.xml", mixer_xml)
    buf = SongBuffer.from_bytes(raw_io.getvalue())
    dropped = prune_orphan_buses(buf)
    assert dropped == ("OrphanBus",)
    remaining = {c.label for c in SongSession.from_bytes(buf.to_bytes()).channels}
    assert {"OldKick", "LegBus", "LegacyVCA"} <= remaining
    assert "OrphanBus" not in remaining

    # CLI recipe supports prune_orphan_downstream_buses=False and standalone prune_orphan_buses=True
    src = tmp_path / "cli_prune.song"
    (
        SongSessionBuilder(title="CLI Prune")
        .add_bus("cSNR", kind="AudioGroupChannel", output_name="Main")
        .add_bus("UnusedBus", kind="AudioGroupChannel", output_name="Main")
        .add_bus_folder("SNR", output_name="cSNR")
        .add_audio_track("Kick", output_name="Main")
        .save(src)
    )
    r1 = tmp_path / "r1.json"
    r1.write_text(json.dumps({"suffix": "nocascade", "prune_empty_folders": {"prune_unused_folder_buses": True, "prune_orphan_downstream_buses": False}}), encoding="utf-8")
    assert cli_main(["patch", str(src), str(r1)]) == 0
    capsys.readouterr()
    ch1 = {c.label for c in SongSession.open(tmp_path / "cli_prune_nocascade.song").channels}
    assert "SNR" not in ch1 and {"cSNR", "UnusedBus"} <= ch1

    r2 = tmp_path / "r2.json"
    r2.write_text(json.dumps({"suffix": "sweep", "prune_orphan_buses": True}), encoding="utf-8")
    assert cli_main(["patch", str(tmp_path / "cli_prune_nocascade.song"), str(r2)]) == 0
    capsys.readouterr()
    ch2 = {c.label for c in SongSession.open(tmp_path / "cli_prune_nocascade_sweep.song").channels}
    assert ch2.isdisjoint({"cSNR", "UnusedBus"}) and "Kick" in ch2
