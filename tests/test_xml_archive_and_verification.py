"""Unit tests for CDATA XML tokenization, SongArchive caching, baseline-aware verification, and plugin formats."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import warnings
import zipfile

import pytest

from songlib import (
    SongBuffer,
    SongCorruptFileError,
    SongInsertSpec,
    SongNotFoundError,
    SongPatchBuilder,
    SongSession,
    SongSessionBuilder,
    build_offline_song_bytes,
)
import songlib._core.archive as archive_mod
from songlib._core.xml_codec import find_all_balanced_blocks, iter_direct_child_blocks
from songlib.lowlevel import (
    SongArchive,
    classify_plugin_format,
    find_balanced_blocks,
    pretty_xml,
    verify_song_archive,
)
from songlib.writer import verify_song_round_trip


def test_xml_balanced_block_matching_skips_tags_inside_cdata_sections() -> None:
    xml = (
        '<Root>\n'
        '  <AudioTrackChannel name="Kick">\n'
        '    <String x:id="blob"><![CDATA[<AudioTrackChannel name="Fake"><Child/></AudioTrackChannel></Root>]]></String>\n'
        '    <Attributes x:id="Panner" panX1="0.5"/>\n'
        '  </AudioTrackChannel>\n'
        '  <AudioTrackChannel name="Snare"/>\n'
        '</Root>'
    )
    top = find_balanced_blocks(xml, "AudioTrackChannel")
    assert len(top) == 2
    assert 'name="Kick"' in top[0][2]
    assert 'name="Snare"' in top[1][2]

    all_blocks = find_all_balanced_blocks(xml, "AudioTrackChannel")
    assert len(all_blocks) == 2

    kick_start, kick_end, kick_open = top[0]
    children = iter_direct_child_blocks(xml[kick_start:kick_end], kick_open)
    assert [(tag, ot.startswith("<")) for _s, _e, tag, ot in children] == [
        ("String", True),
        ("Attributes", True),
    ]


def test_song_archive_cached_zipfile_supports_repeated_and_concurrent_reads() -> None:
    builder = SongSessionBuilder(title="Concurrent Reads")
    for idx in range(12):
        builder.add_audio_track(f"Track {idx}", format="Mono", volume_db=-float(idx))
    raw = builder.to_bytes()
    archive = SongArchive(raw)

    assert archive.has("Song/song.xml")
    with pytest.raises(SongNotFoundError):
        archive.read_bytes("Does/Not/Exist.xml")

    hashes_first = archive.entry_hashes()
    hashes_second = archive.entry_hashes()
    assert hashes_first == hashes_second
    assert "Song/song.xml" in hashes_first

    names = [n for n in archive.names if not n.endswith("/")]
    expected = {n: archive.read_bytes(n) for n in names}

    def _read_cycle(entry: str) -> tuple[str, bytes]:
        return entry, archive.read_bytes(entry)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_read_cycle, names * 6))
    for entry, payload in results:
        assert payload == expected[entry]


def test_baseline_aware_round_trip_tolerates_preexisting_warnings_and_rejects_new_ones() -> None:
    raw_with_bad_env = (
        SongSessionBuilder(title="Preexisting Warning")
        .add_audio_track("Kick", format="Mono", volume_db=-2.0)
        .add_extra_entry("Envelopes/legacy_corrupt.envelopex", b"\xff\xff\xffNOT_UBJSON")
        .to_bytes()
    )
    orig_sess = SongSession.from_bytes(raw_with_bad_env)
    assert len(orig_sess.warnings) == 1
    assert "Envelopes/legacy_corrupt.envelopex" in orig_sess.warnings[0]

    # Standalone verify without baseline still rejects any warning
    with pytest.raises(SongCorruptFileError, match="Envelopes/legacy_corrupt.envelopex"):
        verify_song_round_trip(raw_with_bad_env)

    # Editing an unrelated mixer channel succeeds via both SongSessionEditor and build_offline_song_bytes
    with orig_sess.edit() as ed:
        ed.channel("Kick").set_volume_db(-5.0)
        patched_editor = ed.to_bytes(verify=True)
    assert SongSession.from_bytes(patched_editor).find_channel("Kick").volume_db == pytest.approx(-5.0, abs=1e-2)

    res = build_offline_song_bytes(
        raw_with_bad_env,
        lambda pb: pb.set_channel({"label": "Kick"}, pan=-0.5),
        verify=True,
    )
    assert SongSession.from_bytes(res.output_bytes).find_channel("Kick").pan == pytest.approx(-0.5, abs=1e-3)

    # Introducing a new warning on top of a pre-existing warning still fails verification
    buf = SongBuffer.from_bytes(raw_with_bad_env)
    buf.write_bytes("Envelopes/newly_broken.envelopex", b"\xff\xfeINVALID")
    with pytest.raises(SongCorruptFileError, match="Envelopes/newly_broken.envelopex"):
        verify_song_round_trip(buf.to_bytes(), baseline_bytes=raw_with_bad_env)

    # Corrupting Devices/audiomixer.xml during a patch also fails verification
    bad_builder = SongPatchBuilder()
    bad_buf = SongBuffer.from_bytes(raw_with_bad_env)
    bad_buf.write_text("Devices/audiomixer.xml", "<AudioMixer><Unclosed>")
    with pytest.raises(SongCorruptFileError):
        verify_song_round_trip(bad_builder.apply(bad_buf).output_bytes, baseline_bytes=raw_with_bad_env)


def test_plugin_format_classification_handles_clap_legacy_vst3_vst2_au_and_stock() -> None:
    assert classify_plugin_format("FabFilter Pro-Q 4", "{8A1B2C3D-1111-5555-8888-1234567890AB}", preset_type="clappreset") == "CLAP"
    assert classify_plugin_format("FabFilter Pro-C 3", "{AABBCCDD-0000-0000-0000-000000000000}", sub_category="CLAP/Dynamics") == "CLAP"
    # VST3 plugin carrying a legacy 565354 ("VST") compatibility FUID must classify as VST3 via metadata
    assert (
        classify_plugin_format(
            "Waves SSLChannel",
            "{56535453-534C-4348-0000-000000000000}",
            preset_type="vstpreset",
            sub_category="VST3/Channel Strip",
        )
        == "VST3"
    )
    assert classify_plugin_format("Legacy Synth", "{56535441-0000-0000-0000-000000000000}") == "VST2"
    assert classify_plugin_format("SomeAU", "{11111111-2222-3333-4444-555555555555}", sub_category="AudioUnit/EQ") == "AU"
    assert classify_plugin_format("CustomNative", "{11111111-2222-3333-4444-555555555555}", sub_category="(Native)/Tool") == "Stock"
    # Generic default fxpreset without native sub_category preserves class_id heuristic
    assert classify_plugin_format("ThirdParty", "{AABBCCDD-0000-0000-0000-000000000000}", preset_type="fxpreset") == "VST3"

    raw = (
        SongSessionBuilder(title="Plugin Formats")
        .add_audio_track(
            "Lead",
            inserts=(
                SongInsertSpec(
                    name="FabFilter Pro-Q 4",
                    class_id="{8A1B2C3D-1111-5555-8888-1234567890AB}",
                    preset_type="clappreset",
                    sub_category="CLAP/Equalizer",
                    preset_path="Presets/Inserts/Lead/ProQ4.clappreset",
                    preset_bytes=b"CLAP_STATE",
                ),
                SongInsertSpec(
                    name="SSL E-Channel",
                    class_id="{56535453-534C-4348-0000-000000000000}",
                    preset_type="vstpreset",
                    sub_category="VST3/Channel Strip",
                ),
                SongInsertSpec(
                    name="Pro EQ",
                    class_id="{D9AE9ACD-69B4-4B43-B8D5-983E39C559A5}",
                    preset_type="dsppreset",
                    sub_category="(Native)/Equalizer",
                ),
            ),
        )
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    inserts = sess.find_channel("Lead").inserts
    assert [(ins.name, ins.plugin_format) for ins in inserts] == [
        ("FabFilter Pro-Q 4", "CLAP"),
        ("SSL E-Channel", "VST3"),
        ("Pro EQ", "Stock"),
    ]
    assert sess.summarize_plugins()["by_format"] == {"CLAP": 1, "Stock": 1, "VST3": 1}

    # Injecting a CLAP insert via inject_insert_slot1 with only .clappreset path must still classify as CLAP
    with sess.edit() as ed:
        ed.channel("Lead").inject_insert_slot1(
            SongInsertSpec(
                name="Pro-C 3",
                class_id="{9A1B2C3D-1111-5555-8888-1234567890AB}",
                preset_path="Presets/Inserts/Lead/ProC3.clappreset",
                preset_bytes=b"CLAP_PROC3",
            )
        )
        injected = SongSession.from_bytes(ed.to_bytes())
    assert injected.find_channel("Lead").inserts[0].plugin_format == "CLAP"


def test_corrupt_deflate_duplicate_entries_and_cumulative_hash_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = SongSessionBuilder(title="Corrupt Deflate").add_audio_track("Kick").to_bytes()
    # Flip bytes inside Song/song.xml compressed payload while leaving central directory intact
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        info = zf.getinfo("Song/song.xml")
        data_offset = info.header_offset + 30 + len(info.filename) + len(info.extra)
    corrupt = bytearray(raw)
    for i in range(data_offset, min(len(corrupt), data_offset + max(4, info.compress_size // 2))):
        corrupt[i] ^= 0xFF
    corrupt_bytes = bytes(corrupt)

    chk = verify_song_archive(corrupt_bytes, check_crc=True)
    assert chk.is_valid is False
    assert chk.errors
    with pytest.raises(SongCorruptFileError):
        SongArchive(corrupt_bytes).read_bytes("Song/song.xml")

    # Duplicate archive members are rejected by verify_song_archive
    dup_buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(dup_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Song/song.xml", "<Song/>")
            zf.writestr("Song/song.xml", "<Song/>")
    dup_chk = verify_song_archive(dup_buf.getvalue(), check_crc=True)
    assert dup_chk.is_valid is False
    assert any("Duplicate archive entry" in e for e in dup_chk.errors)

    # entry_hashes enforces cumulative uncompressed byte limit
    monkeypatch.setattr(archive_mod, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 500)
    with pytest.raises(SongCorruptFileError, match="limit"):
        SongArchive(raw).entry_hashes()


def test_round_trip_never_excuses_modified_entry_warnings_and_pretty_xml_preserves_x_prefix() -> None:
    raw_bad = (
        SongSessionBuilder(title="Modified Entry Warning")
        .add_extra_entry("Envelopes/bad.envelopex", b"\xff\xfeBAD")
        .to_bytes()
    )
    # Same warning on a modified entry must NOT be excused
    with pytest.raises(SongCorruptFileError, match="Envelopes/bad.envelopex"):
        verify_song_round_trip(raw_bad, baseline_bytes=raw_bad, changed_entries=("Envelopes/bad.envelopex",))

    # Empty baseline_warnings=() still rejects warnings; corrupt baseline_bytes gives baseline context
    with pytest.raises(SongCorruptFileError):
        verify_song_round_trip(raw_bad, baseline_warnings=())
    with pytest.raises(SongCorruptFileError, match="baseline .song"):
        verify_song_round_trip(raw_bad, baseline_bytes=b"not a zip")

    # pretty_xml preserves x:id instead of emitting ns0:id
    formatted = pretty_xml('<Song><Attributes x:id="Root"><List x:id="Tracks"/></Attributes></Song>')
    assert 'x:id="Root"' in formatted
    assert "ns0:" not in formatted
