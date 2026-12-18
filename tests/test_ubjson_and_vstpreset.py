"""Unit tests for L1 UBJSON, .vstpreset, XML codec, units, and audio media utilities."""

from __future__ import annotations

from pathlib import Path
import struct

import pytest

from songlib import SongCorruptFileError, SongValidationError
from songlib.lowlevel import (
    build_vstpreset,
    classify_plugin_format,
    db_from_gain,
    dump_ubjson,
    env_from_db,
    file_url_to_path,
    format_s1_float32,
    gain_from_db,
    gain_from_env,
    is_unsafe_local_path,
    normalize_color,
    pan_from_stored,
    pan_to_stored,
    parse_presonus_xml,
    parse_ubjson,
    parse_vstpreset,
    path_to_file_url,
    probe_wav_header,
    read_preset_settings,
    set_xml_attr,
    write_placeholder_wav,
)


def test_ubjson_round_trip_all_value_types() -> None:
    payload = {
        "timeFormat": 2,
        "bipolar": False,
        "flag": True,
        "empty": None,
        "ints": [0, 1, 255, -1, -128, 300, -40000, 100000, -(1 << 40), (1 << 40)],
        "events": [
            {"start": 0.0, "pitch": 60, "noteId": 1, "length": 1.5, "velocity": 0.85},
            {"start": 2.0, "pitch": 64, "noteId": 2, "length": 0.5, "velocity": 0.72},
        ],
        "unicode": "Klavier — Übung",
    }
    raw = dump_ubjson(payload)
    decoded = parse_ubjson(raw)
    assert decoded == payload


def test_ubjson_reads_counted_typed_arrays_and_noop_padding() -> None:
    # Typed counted float32 array: [$d#U\x02 <1.5> <2.5>] with leading 'N' no-op
    raw = b"N[$d#U\x02" + struct.pack(">ff", 1.5, 2.5)
    assert parse_ubjson(raw) == [1.5, 2.5]


def test_ubjson_rejects_truncated_and_invalid_streams() -> None:
    with pytest.raises(SongCorruptFileError):
        parse_ubjson(b"")
    with pytest.raises(SongCorruptFileError):
        parse_ubjson(b"{U\x04name")
    with pytest.raises(SongCorruptFileError):
        parse_ubjson(b"\x99")
    with pytest.raises(SongValidationError):
        dump_ubjson({"x": float("nan")})


def test_vstpreset_build_parse_and_chunk_replacement() -> None:
    class_id = "0123456789ABCDEF0123456789ABCDEF"
    raw = build_vstpreset(class_id, [("Comp", b"comp-state-v1"), ("Info", b"<meta/>")])
    preset = parse_vstpreset(raw)
    assert preset.version == 1
    assert preset.class_id == class_id
    assert preset.chunk_data("Comp") == b"comp-state-v1"
    assert preset.chunk_data("Info") == b"<meta/>"

    updated = preset.with_chunk("Comp", b"comp-state-v2-longer")
    assert updated.chunk_data("Comp") == b"comp-state-v2-longer"
    assert updated.chunk_data("Info") == b"<meta/>"

    appended = updated.with_chunk("Cont", b"ctrl")
    assert appended.chunk_data("Cont") == b"ctrl"


def test_vstpreset_rejects_corrupt_header() -> None:
    with pytest.raises(SongCorruptFileError):
        parse_vstpreset(b"NOPE" + b"\x00" * 60)
    with pytest.raises(SongCorruptFileError):
        parse_vstpreset(b"VST3" + b"\x00" * 10)


def test_read_preset_settings_supports_vstpreset_json_and_xml() -> None:
    vst_raw = build_vstpreset("ABCDEF0123456789ABCDEF0123456789", [("Comp", b"abc")])
    fmt, data = read_preset_settings(vst_raw)
    assert fmt == "vstpreset"
    assert data["chunks"] == {"Comp": 3}

    json_raw = b'{"parameters": {"gain": {"value": -6.0}, "invert": {"value": true}}}'
    fmt_j, data_j = read_preset_settings(json_raw)
    assert fmt_j == "json"
    assert data_j == {"gain": -6.0, "invert": True}

    xml_raw = b'<Preset><Attributes x:id="ParameterData" gain="0.5" bypass="0"/></Preset>'
    fmt_x, data_x = read_preset_settings(xml_raw)
    assert fmt_x == "xml"
    assert data_x["gain"] == "0.5"


def test_units_gain_pan_urls_and_xml_tolerance() -> None:
    assert gain_from_db(0.0) == pytest.approx(1.0)
    assert db_from_gain(1.0) == 0.0
    assert db_from_gain(0.0) is None
    assert gain_from_db(-200.0) == 0.0

    # Inverted Studio One pan convention: stored 1.0=L (-1.0), 0.5=C (0.0), 0.0=R (+1.0)
    assert pan_from_stored(1.0) == -1.0
    assert pan_from_stored(0.5) == 0.0
    assert pan_from_stored(0.0) == 1.0
    assert pan_to_stored(-1.0) == pytest.approx(1.0)
    assert pan_to_stored(0.0) == pytest.approx(0.5)
    assert pan_to_stored(1.0) == pytest.approx(0.0)

    assert format_s1_float32(0.0) == "0"
    assert format_s1_float32(1.0) == "1"
    assert gain_from_env(env_from_db(-6.0)) == pytest.approx(gain_from_db(-6.0), rel=1e-5)

    win_url = path_to_file_url(r"D:\Sessions\My Song\Media\01 Kick.wav")
    assert win_url == "file:///D:/Sessions/My Song/Media/01 Kick.wav"
    assert file_url_to_path(win_url) == "D:/Sessions/My Song/Media/01 Kick.wav"

    assert classify_plugin_format("Mixtool", "") == "Stock"
    assert classify_plugin_format("SomeVST2", "{56535441-0000-0000-0000-000000000000}") == "VST2"
    assert classify_plugin_format("Example EQ", "{AABBCCDD-0000-0000-0000-000000000000}") == "VST3"
    # PreSonus 8-digit colors use AABBGGRR byte order (e.g. FF2A72FF -> #ff722a)
    assert normalize_color("FF2A2AFF") == "#ff2a2a"
    assert normalize_color("FF2A72FF") == "#ff722a"
    assert normalize_color("\ufff900000000") is None

    # Undeclared x:id namespace tolerance + surgical attr edit
    root = parse_presonus_xml('<Song><List x:id="Tracks"/></Song>')
    assert root.tag == "Song"
    assert set_xml_attr('<AudioTrackChannel name="Kick" gain="1">', "gain", "0.5") == (
        '<AudioTrackChannel name="Kick" gain="0.5">'
    )
    assert is_unsafe_local_path(r"\\server\share\test.song")


def test_placeholder_wav_synthesis_and_header_probe(tmp_path: Path) -> None:
    wav_path = tmp_path / "kick_24bit.wav"
    write_placeholder_wav(wav_path, sample_rate=48000, channels=2, bit_depth=24, frames=4800, mode="sine")
    probe = probe_wav_header(wav_path)
    assert probe is not None
    assert (probe.sample_rate, probe.channels, probe.bit_depth, probe.frames) == (48000, 2, 24, 4800)
    assert probe.duration_seconds == pytest.approx(0.1)


def test_file_url_preserves_literal_spaces_special_chars_and_relink_roundtrip(tmp_path: Path) -> None:
    from songlib import SongClipSpec, SongSession, SongSessionBuilder, relink_check
    from songlib.lowlevel import SongBuffer

    cases = [
        (r"D:\My Mix\My Mix Stems\Media\Bass drum_01.wav",
         "file:///D:/My Mix/My Mix Stems/Media/Bass drum_01.wav",
         "D:/My Mix/My Mix Stems/Media/Bass drum_01.wav"),
        ("/Users/artist/Studio One/My Song/Media/Lead & Vox (2).wav",
         "file:///Users/artist/Studio One/My Song/Media/Lead & Vox (2).wav",
         "/Users/artist/Studio One/My Song/Media/Lead & Vox (2).wav"),
        (r"D:\+++ Archive\Café 100% Mix\Lead Vox copy _01 [v2].wav",
         "file:///D:/+++ Archive/Café 100% Mix/Lead Vox copy _01 [v2].wav",
         "D:/+++ Archive/Café 100% Mix/Lead Vox copy _01 [v2].wav"),
        (r"D:\Mix\Literal%20Name\Take%201.wav",
         "file:///D:/Mix/Literal%20Name/Take%201.wav",
         "D:/Mix/Literal%20Name/Take%201.wav"),
        (r"\\fileserver\Mix Share\My Song\Media\Bass drum.wav",
         "file:////fileserver/Mix Share/My Song/Media/Bass drum.wav",
         "//fileserver/Mix Share/My Song/Media/Bass drum.wav"),
    ]
    for raw_path, expected_url, expected_decoded in cases:
        url = path_to_file_url(raw_path)
        assert url == expected_url
        assert file_url_to_path(url) == expected_decoded

    # Zero-donor synthesis & template patching into a folder with spaces and special chars
    song_dir = tmp_path / "My Mix Stems"
    media_dir = song_dir / "Media"
    media_dir.mkdir(parents=True)
    wav1 = media_dir / "Bass drum_01.wav"
    wav2 = media_dir / "Chorus & Verse Harms (2).wav"
    wav3 = media_dir / "Café 100% url='take'.wav"
    for w in (wav1, wav2, wav3):
        write_placeholder_wav(w, sample_rate=48000, channels=2, bit_depth=24, frames=4800, mode="sine")

    song_path = song_dir / "My Mix Stems.song"
    b = SongSessionBuilder(title="My Mix Stems", sample_rate=48000, bit_depth=24)
    b.add_audio_track(
        "Bass drum_01",
        clips=(SongClipSpec(name="Bass drum_01", file_path=wav1.as_posix(), length_seconds=0.1),),
    )
    b.save(song_path)

    # Patch in spaced, ampersand, Unicode/percent, and attribute-like url='...' clips (+ dedup check)
    with SongSession.open(song_path).edit() as ed:
        ed.add_audio_track(
            "Chorus & Verse Harms",
            clips=(SongClipSpec(name="Chorus & Verse Harms", file_path=wav2.as_posix(), length_seconds=0.1),),
            document_path=song_path.as_posix(),
        )
        ed.add_audio_track(
            "Café Lead",
            clips=(SongClipSpec(name="Café Lead", file_path=wav3.as_posix(), length_seconds=0.1),),
            document_path=song_path.as_posix(),
        )
        ed.add_audio_track(
            "Café Lead Dup",
            clips=(SongClipSpec(name="Café Lead Dup", file_path=wav3.as_posix(), length_seconds=0.1),),
            document_path=song_path.as_posix(),
        )
        patched_path = song_dir / "My Mix Stems Patched.song"
        ed.save(patched_path)

    raw_mp = SongBuffer.from_bytes(patched_path.read_bytes()).read_text("Song/mediapool.xml")
    assert "%20" not in raw_mp
    assert "My Mix Stems/Media/Bass drum_01.wav" in raw_mp
    assert "My Mix Stems/Media/Chorus &amp; Verse Harms (2).wav" in raw_mp
    assert "My Mix Stems/Media/Café 100% url='take'.wav" in raw_mp
    assert "My Mix Stems/My Mix Stems.song" in raw_mp

    reopened = SongSession.open(patched_path)
    assert [c.file_path for c in reopened.media] == [wav1.as_posix(), wav2.as_posix(), wav3.as_posix()]
    assert reopened.media[2].use_count == 2
    rep = relink_check(reopened)
    assert rep.total_clips == 3 and rep.resolved_count == 3 and rep.missing_count == 0

    # relink_prefix and relink_clip preserve literal spaces, url='...', and XML escaping without %20
    new_root = (tmp_path / "Moved Mix & Master").as_posix()
    with reopened.edit() as ed2:
        ed2.relink_prefix(old_prefix=song_dir.as_posix(), new_prefix=new_root)
        ed2.relink_clip(media_id=reopened.media[0].media_id, new_path=f"{new_root}/Media/Bass drum renamed.wav")
        moved_bytes = ed2.to_bytes()
    moved_mp = SongBuffer.from_bytes(moved_bytes).read_text("Song/mediapool.xml")
    assert "%20" not in moved_mp
    assert "Moved Mix &amp; Master/Media/Bass drum renamed.wav" in moved_mp
    assert "Moved Mix &amp; Master/Media/Chorus &amp; Verse Harms (2).wav" in moved_mp
    assert "Moved Mix &amp; Master/Media/Café 100% url='take'.wav" in moved_mp
    assert "Moved Mix &amp; Master/My Mix Stems.song" in moved_mp

    # A percent-encoded %20 URL must NOT be silently unquoted — relink_check flags it missing
    broken_buf = SongBuffer.from_bytes(patched_path.read_bytes())
    broken_buf.write_text("Song/mediapool.xml", raw_mp.replace("Bass drum_01.wav", "Bass%20drum_01.wav"))
    broken_path = song_dir / "Broken Encoded.song"
    broken_path.write_bytes(broken_buf.to_bytes())
    broken_rep = relink_check(SongSession.open(broken_path))
    assert broken_rep.missing_count == 1
    assert broken_rep.issues[0].filename == "Bass%20drum_01.wav"
