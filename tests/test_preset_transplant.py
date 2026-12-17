"""Unit tests for ``.clappreset`` (``ClPr``), Studio Pro ``.vstpreset``, and surgical preset transplanting."""

from __future__ import annotations

import struct

import pytest

import songlib
from songlib.lowlevel import (
    CLAPPRESET_MAGIC,
    build_clappreset,
    build_studiopro_vstpreset,
    build_vstpreset,
    build_vstpreset_info_xml,
    normalize_preset_class_id,
    parse_clappreset,
    parse_vstpreset,
    read_preset_settings,
)
from songlib.patches import (
    SongBuffer,
    SongChannelSpec,
    SongInsertSpec,
    SongSessionSpec,
    SongTrackSpec,
    add_audio_track,
    add_folder,
    build_song_bytes_from_spec,
    replace_clappreset_state,
    set_insert_preset,
    set_vstpreset_state,
)

_SAMPLE_GUID = "{01234567-89AB-CDEF-0123-456789ABCDEF}"
_SAMPLE_UID32 = "0123456789ABCDEF0123456789ABCDEF"
_CLAP_GUID = "{AABBCCDD-EEFF-5011-8233-445566778899}"
_CLAP_UID32 = "AABBCCDDEEFF50118233445566778899"


def test_normalize_preset_class_id_validates_guid_and_hex32_strictly() -> None:
    assert normalize_preset_class_id(_SAMPLE_GUID) == _SAMPLE_UID32
    assert normalize_preset_class_id(_SAMPLE_UID32.lower()) == _SAMPLE_UID32
    assert normalize_preset_class_id(f"  {_CLAP_GUID.lower()}  ") == _CLAP_UID32
    assert normalize_preset_class_id("{" + _SAMPLE_UID32 + "}") == _SAMPLE_UID32

    bad_inputs: tuple[object, ...] = (
        "",
        "short",
        "{not-hex-characters-here-at-all!!}",
        "G" * 32,
        "{" + _SAMPLE_UID32,
        _SAMPLE_UID32 + "}",
        "{{" + _SAMPLE_UID32 + "}}",
        "0-1-2-3-456789ABCDEF0123456789ABCDEF",
        12345,
    )
    for bad in bad_inputs:
        with pytest.raises(songlib.SongValidationError):
            normalize_preset_class_id(bad)  # type: ignore[arg-type]


def test_build_and_parse_clappreset_round_trip_and_with_state() -> None:
    payload = b"STATE_BYTES\x00\x01\x02\xff"
    blob = build_clappreset("org.example.eq", _CLAP_GUID, payload)

    assert blob[:4] == CLAPPRESET_MAGIC
    ver, hlen = struct.unpack_from("<II", blob, 4)
    assert ver == 1
    expected_hdr = (
        '{\r\n\t"clapId": "org.example.eq",\r\n\t"classId": "' + _CLAP_UID32 + '"\r\n}'
    ).encode()
    assert hlen == len(expected_hdr)
    assert blob[12 : 12 + hlen] == expected_hdr
    assert blob[12 + hlen :] == payload

    parsed = parse_clappreset(blob)
    assert parsed.version == 1
    assert parsed.clap_id == "org.example.eq"
    assert parsed.class_id == _CLAP_UID32
    assert parsed.state_bytes == payload
    assert parsed.extra_header == ()

    updated = parsed.with_state(b"NEW_STATE")
    assert updated.clap_id == "org.example.eq"
    assert updated.class_id == _CLAP_UID32
    assert updated.state_bytes == b"NEW_STATE"


def test_clappreset_preserves_extra_header_fields_and_rejects_invalid() -> None:
    blob = build_clappreset(
        "org.example.comp",
        _CLAP_UID32,
        b"abc",
        extra_header={"presetName": "Warm Bus"},
    )
    parsed = parse_clappreset(blob)
    assert dict(parsed.extra_header) == {"presetName": "Warm Bus"}
    rebuilt = parsed.with_state(b"xyz")
    assert dict(rebuilt.extra_header) == {"presetName": "Warm Bus"}
    assert rebuilt.state_bytes == b"xyz"

    with pytest.raises(songlib.SongValidationError):
        build_clappreset("", _CLAP_UID32, b"")
    with pytest.raises(songlib.SongValidationError):
        build_clappreset("org.example.comp", _CLAP_UID32, b"", extra_header={"clapId": "dup"})
    with pytest.raises(songlib.SongCorruptFileError):
        parse_clappreset(b"ClPr\x01\x00")
    with pytest.raises(songlib.SongCorruptFileError):
        parse_clappreset(b"BAD!" + struct.pack("<II", 1, 2) + b"{}")
    with pytest.raises(songlib.SongCorruptFileError):
        parse_clappreset(b"ClPr" + struct.pack("<II", 1, 999) + b"{}")
    with pytest.raises(songlib.SongCorruptFileError):
        parse_clappreset(b"ClPr" + struct.pack("<II", 1, 2) + b"{}")


def test_build_studiopro_vstpreset_and_version_validation() -> None:
    info_xml = build_vstpreset_info_xml(_SAMPLE_GUID)
    assert info_xml == (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        "<MetaInfo>\r\n"
        f'\t<Attribute id="VST3UniqueID" value="{_SAMPLE_UID32}" type="string"/>\r\n'
        "</MetaInfo>\r\n"
    ).encode()

    blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"COMP_DATA", b"CONT_DATA")
    parsed = parse_vstpreset(blob)
    assert parsed.version == 1
    assert parsed.class_id == _SAMPLE_UID32
    assert [c.chunk_id for c in parsed.chunks] == ["Comp", "Cont", "Info"]
    assert parsed.chunk_data("Comp") == b"COMP_DATA"
    assert parsed.chunk_data("Cont") == b"CONT_DATA"
    assert parsed.chunk_data("Info") == info_xml

    blob_no_info = build_studiopro_vstpreset(_SAMPLE_UID32, b"COMP_ONLY", include_info=False)
    parsed_no_info = parse_vstpreset(blob_no_info)
    assert [c.chunk_id for c in parsed_no_info.chunks] == ["Comp", "Cont"]
    assert parsed_no_info.chunk_data("Cont") == b""

    with pytest.raises(songlib.SongValidationError):
        build_vstpreset(_SAMPLE_UID32, [("Comp", b"x")], version=True)  # type: ignore[arg-type]
    with pytest.raises(songlib.SongValidationError):
        build_studiopro_vstpreset(_SAMPLE_GUID, b"x", version=2**31)


def test_read_preset_settings_decodes_clappreset_and_preserves_numeric_class_id() -> None:
    numeric_uid = "12345678901234567890123456789012"
    clap_blob = build_clappreset("org.example.synth", numeric_uid, b"\xaa\xbb\xcc\xdd")
    fmt, params = read_preset_settings(clap_blob)
    assert fmt == "clappreset"
    assert params == {
        "clap_id": "org.example.synth",
        "class_id": numeric_uid,
        "version": 1,
        "state_size": 4,
    }

    braced = (
        f"{{{numeric_uid[:8]}-{numeric_uid[8:12]}-{numeric_uid[12:16]}"
        f"-{numeric_uid[16:20]}-{numeric_uid[20:]}}}"
    )
    spec = SongSessionSpec(
        title="PresetDecode",
        tracks=(
            SongTrackSpec(
                name="Lead",
                channel=SongChannelSpec(
                    name="Lead",
                    inserts=(
                        SongInsertSpec(
                            name="Example CLAP",
                            class_id=braced,
                            preset_type="clappreset",
                            sub_category="CLAP/EQ",
                            preset_bytes=clap_blob,
                        ),
                    ),
                ),
            ),
        ),
    )
    session = songlib.SongSession.from_bytes(build_song_bytes_from_spec(spec))
    ins = session.channels[0].inserts[0]
    assert ins.plugin_format == "CLAP"
    assert ins.preset_format == "clappreset"
    assert ins.preset_missing is False
    assert ins.parameters["class_id"] == numeric_uid
    assert ins.parameters["clap_id"] == "org.example.synth"
    assert ins.parameters["state_size"] == 4


def test_surgical_replace_clappreset_vstpreset_state_and_chunk_on_existing_song() -> None:
    clap_blob = build_clappreset("org.example.eq", _CLAP_GUID, b"OLD_CLAP")
    vst_blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"OLD_COMP", b"KEEP_CONT")
    spec = SongSessionSpec(
        title="SurgicalState",
        tracks=(
            SongTrackSpec(
                name="Bus",
                channel=SongChannelSpec(
                    name="Bus",
                    inserts=(
                        SongInsertSpec(
                            name="EQ",
                            class_id=_CLAP_GUID,
                            preset_type="clappreset",
                            sub_category="CLAP/EQ",
                            preset_bytes=clap_blob,
                        ),
                        SongInsertSpec(
                            name="Limiter",
                            class_id=_SAMPLE_GUID,
                            preset_type="vstpreset",
                            sub_category="VST3",
                            preset_bytes=vst_blob,
                        ),
                    ),
                ),
            ),
        ),
    )
    raw = build_song_bytes_from_spec(spec)
    parsed0 = songlib.SongSession.from_bytes(raw)
    clap_entry = parsed0.channels[0].inserts[0].preset_path
    vst_entry = parsed0.channels[0].inserts[1].preset_path
    assert clap_entry is not None
    assert vst_entry is not None

    with songlib.SongSessionEditor.from_bytes(raw) as ed:
        ed.replace_clappreset_state(clap_entry, state_bytes=b"NEW_CLAP_STATE")
        ed.set_vstpreset_state(vst_entry, audio_component=b"NEW_COMP_ONLY")
        out1 = ed.to_bytes(verify=True)

    buf1 = SongBuffer.from_bytes(out1)
    assert parse_clappreset(buf1.read_bytes(clap_entry)).state_bytes == b"NEW_CLAP_STATE"
    re_vst1 = parse_vstpreset(buf1.read_bytes(vst_entry))
    assert re_vst1.chunk_data("Comp") == b"NEW_COMP_ONLY"
    assert re_vst1.chunk_data("Cont") == b"KEEP_CONT"
    assert re_vst1.chunk_data("Info") == build_vstpreset_info_xml(_SAMPLE_GUID)

    with songlib.SongSessionEditor.from_bytes(out1) as ed2:
        ed2.replace_vstpreset_chunk(vst_entry, chunk_id="Cont", new_data=b"REPLACED_CONT")
        out2 = ed2.to_bytes(verify=True)
    re_vst2 = parse_vstpreset(SongBuffer.from_bytes(out2).read_bytes(vst_entry))
    assert re_vst2.chunk_data("Cont") == b"REPLACED_CONT"


def test_set_insert_preset_attaches_pre_and_post_fader_and_overwrites() -> None:
    spec = SongSessionSpec(
        title="AttachPreset",
        tracks=(
            SongTrackSpec(
                name="Drums",
                channel=SongChannelSpec(
                    name="Drums",
                    inserts=(
                        SongInsertSpec(name="BusComp", class_id=_SAMPLE_GUID, preset_type="vstpreset", sub_category="VST3"),
                        SongInsertSpec(name="ChannelEQ", class_id=_CLAP_GUID, preset_type="clappreset", sub_category="CLAP/EQ"),
                        SongInsertSpec(
                            name="PostLimiter",
                            class_id=_SAMPLE_GUID,
                            post_fader=True,
                            preset_type="vstpreset",
                            sub_category="VST3",
                        ),
                    ),
                ),
            ),
        ),
    )
    raw = build_song_bytes_from_spec(spec)
    vst_blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"VST_TRANSPLANT")
    clap_blob = build_clappreset("org.example.eq", _CLAP_GUID, b"CLAP_TRANSPLANT")
    post_blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"POST_FADER_COMP")

    with songlib.SongSessionEditor.from_bytes(raw) as ed:
        (
            ed.channel("Drums")
            .set_insert_preset("FX01", vst_blob)
            .set_insert_preset("FX02", clap_blob)
            .set_insert_preset("FX01", post_blob, post_fader=True)
        )
        out1 = ed.to_bytes(verify=True)

    after1 = songlib.SongSession.from_bytes(out1)
    ins_pre0, ins_pre1, ins_post0 = after1.channels[0].inserts
    assert ins_pre0.preset_path == "Presets/Channels/Drums/1 - BusComp.vstpreset"
    assert ins_pre1.preset_path == "Presets/Channels/Drums/2 - ChannelEQ.clappreset"
    assert ins_post0.post_fader is True
    assert ins_post0.preset_path == "Presets/Channels/Drums/PostFader/1 - PostLimiter.vstpreset"
    assert all(not ins.preset_missing for ins in (ins_pre0, ins_pre1, ins_post0))

    vst_blob2 = build_studiopro_vstpreset(_SAMPLE_GUID, b"VST_UPDATED", b"CTRL_UPDATED")
    buf = SongBuffer.from_bytes(out1)
    assert set_insert_preset(buf, {"label": "Drums"}, slot_name="FX01", preset_bytes=vst_blob2) == 1
    assert parse_vstpreset(buf.read_bytes(ins_pre0.preset_path)).chunk_data("Comp") == b"VST_UPDATED"
    assert parse_vstpreset(buf.read_bytes(ins_pre0.preset_path)).chunk_data("Cont") == b"CTRL_UPDATED"


def test_set_insert_preset_validates_blank_slot_corrupt_blobs_and_aliasing() -> None:
    spec = SongSessionSpec(
        title="ValidationChecks",
        tracks=(
            SongTrackSpec(
                name="ChA",
                channel=SongChannelSpec(
                    name="ChA",
                    inserts=(SongInsertSpec(name="Plug", class_id=_SAMPLE_GUID, preset_type="vstpreset"),),
                ),
            ),
            SongTrackSpec(
                name="ChB",
                channel=SongChannelSpec(
                    name="ChB",
                    inserts=(SongInsertSpec(name="Plug", class_id=_SAMPLE_GUID, preset_type="vstpreset"),),
                ),
            ),
        ),
    )
    raw = build_song_bytes_from_spec(spec)
    buf = SongBuffer.from_bytes(raw)
    blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"DATA")

    for bad_slot in ("", "   "):
        with pytest.raises(songlib.SongValidationError):
            set_insert_preset(buf, {"label": "ChA"}, slot_name=bad_slot, preset_bytes=blob)
    with pytest.raises(songlib.SongValidationError):
        set_insert_preset(buf, {"label": "ChA"}, slot_name="FX01", preset_bytes=b"")
    with pytest.raises(songlib.SongCorruptFileError):
        set_insert_preset(buf, {"label": "ChA"}, slot_name="FX01", preset_bytes=b"ClPr\x01\x00")
    with pytest.raises(songlib.SongCorruptFileError):
        set_insert_preset(buf, {"label": "ChA"}, slot_name="FX01", preset_bytes=b"VST3_BROKEN")
    with pytest.raises(songlib.SongNotFoundError):
        set_insert_preset(buf, {"label": "ChA"}, slot_name="FX99", preset_bytes=blob)
    with pytest.raises(songlib.SongValidationError):
        set_insert_preset(
            buf,
            {"kind": "AudioTrackChannel"},
            slot_name="FX01",
            preset_bytes=blob,
            preset_path="Presets/shared.vstpreset",
        )

    assert set_insert_preset(buf, {"kind": "AudioTrackChannel"}, slot_name="FX01", preset_bytes=blob) == 2
    assert buf.has_entry("Presets/Channels/ChA/1 - Plug.vstpreset")
    assert buf.has_entry("Presets/Channels/ChB/1 - Plug.vstpreset")


def test_case_insensitive_preset_collisions_and_vca_insert_skipping() -> None:
    b1 = build_studiopro_vstpreset(_SAMPLE_GUID, b"FIRST")
    b2 = build_studiopro_vstpreset(_SAMPLE_GUID, b"SECOND")
    b3 = build_studiopro_vstpreset(_SAMPLE_GUID, b"THIRD")
    b4 = build_studiopro_vstpreset(_SAMPLE_GUID, b"FOURTH")

    # Explicit preset_path + case-variant auto-generated path + VCA with bogus insert in synthesis
    spec = SongSessionSpec(
        title="CollisionAndVca",
        tracks=(
            SongTrackSpec(
                name="Drums",
                channel=SongChannelSpec(
                    name="Drums",
                    inserts=(
                        SongInsertSpec(
                            name="EQ",
                            class_id=_SAMPLE_GUID,
                            preset_type="vstpreset",
                            preset_path="Presets/Channels/Drums/1 - EQ.vstpreset",
                            preset_bytes=b1,
                        ),
                    ),
                ),
            ),
            SongTrackSpec(
                name="drums",
                channel=SongChannelSpec(
                    name="drums",
                    inserts=(SongInsertSpec(name="EQ", class_id=_SAMPLE_GUID, preset_type="vstpreset", preset_bytes=b2),),
                ),
            ),
        ),
        extra_channels=(
            SongChannelSpec(
                name="VCA1",
                kind="AudioVCAChannel",
                group_name="AudioVCA",
                output_name="",
                inserts=(SongInsertSpec(name="Ignored", class_id=_SAMPLE_GUID, preset_type="vstpreset", preset_bytes=b4),),
            ),
        ),
    )
    raw = build_song_bytes_from_spec(spec)
    buf = SongBuffer.from_bytes(raw)
    assert buf.has_entry("Presets/Channels/Drums/1 - EQ.vstpreset")
    assert buf.has_entry("Presets/Channels/drums/1 - EQ (2).vstpreset")
    assert not any("Ignored" in name for name in buf.list_entries())
    assert parse_vstpreset(buf.read_bytes("Presets/Channels/Drums/1 - EQ.vstpreset")).chunk_data("Comp") == b"FIRST"

    # add_audio_track and add_folder(..., bus_channel=...) must avoid overwriting existing case-variant presets
    add_audio_track(
        buf,
        SongTrackSpec(
            name="DRUMS",
            channel=SongChannelSpec(
                name="DRUMS",
                inserts=(SongInsertSpec(name="EQ", class_id=_SAMPLE_GUID, preset_type="vstpreset", preset_bytes=b3),),
            ),
        ),
    )
    add_folder(
        buf,
        "Drums",
        bus_channel=SongChannelSpec(
            name="Drums",
            kind="AudioGroupChannel",
            group_name="AudioGroup",
            inserts=(SongInsertSpec(name="EQ", class_id=_SAMPLE_GUID, preset_type="vstpreset", preset_bytes=b4),),
        ),
    )
    assert parse_vstpreset(buf.read_bytes("Presets/Channels/Drums/1 - EQ.vstpreset")).chunk_data("Comp") == b"FIRST"
    assert buf.has_entry("Presets/Channels/DRUMS/1 - EQ (3).vstpreset")
    assert buf.has_entry("Presets/Channels/Drums/1 - EQ (4).vstpreset")


def test_lowlevel_patch_helpers_raise_on_corrupt_entries() -> None:
    buf = SongBuffer.from_bytes(build_song_bytes_from_spec(SongSessionSpec(title="Corrupt")))
    buf.write_bytes("Presets/bad.clappreset", b"NOT_CLAP")
    buf.write_bytes("Presets/bad.vstpreset", b"NOT_VST3")

    with pytest.raises(songlib.SongCorruptFileError):
        replace_clappreset_state(buf, "Presets/bad.clappreset", state_bytes=b"x")
    with pytest.raises(songlib.SongCorruptFileError):
        set_vstpreset_state(buf, "Presets/bad.vstpreset", audio_component=b"x")


def test_insert_disabled_and_bypassed_matrix_round_trip_and_patching() -> None:
    vst_blob = build_studiopro_vstpreset(_SAMPLE_GUID, b"STATE")
    clap_blob = build_clappreset("org.example.eq", _CLAP_GUID, b"CLAP")
    spec = SongSessionSpec(
        title="DisableMatrix",
        tracks=(
            SongTrackSpec(
                name="Bus",
                channel=SongChannelSpec(
                    name="Bus",
                    inserts=(
                        SongInsertSpec(name="Active", class_id=_SAMPLE_GUID, disabled=False, bypassed=False, preset_type="vstpreset", preset_bytes=vst_blob),
                        SongInsertSpec(name="Bypassed", class_id=_CLAP_GUID, disabled=False, bypassed=True, preset_type="clappreset", preset_bytes=clap_blob),
                        SongInsertSpec(name="Disabled", class_id=_SAMPLE_GUID, disabled=True, bypassed=False, preset_type="vstpreset", preset_bytes=vst_blob),
                        SongInsertSpec(name="Both", class_id=_CLAP_GUID, disabled=True, bypassed=True, preset_type="clappreset", preset_bytes=clap_blob),
                    ),
                ),
            ),
        ),
    )
    raw = build_song_bytes_from_spec(spec)
    sess = songlib.SongSession.from_bytes(raw)
    states = [(ins.name, ins.disabled, ins.bypassed, ins.preset_missing) for ins in sess.channels[0].inserts]
    assert states == [
        ("Active", False, False, False),
        ("Bypassed", False, True, False),
        ("Disabled", True, False, False),
        ("Both", True, True, False),
    ]

    with songlib.SongSessionEditor.from_bytes(raw) as ed:
        ed.channel("Bus").set_insert_disabled("FX01", True).set_insert_disabled("FX03", False)
        ed.channel("Bus").inject_insert_slot1(
            SongInsertSpec(name="InjectedOff", class_id=_SAMPLE_GUID, disabled=True, preset_type="vstpreset", preset_bytes=vst_blob)
        )
        out = ed.to_bytes(verify=True)

    sess2 = songlib.SongSession.from_bytes(out)
    by_name = {ins.name: (ins.disabled, ins.bypassed) for ins in sess2.channels[0].inserts}
    assert by_name["InjectedOff"] == (True, False)
    assert by_name["Active"] == (True, False)
    assert by_name["Disabled"] == (False, False)
    assert by_name["Both"] == (True, True)
    am_xml = SongBuffer.from_bytes(out).read_text("Devices/audiomixer.xml")
    assert 'disabled="0"' not in am_xml

    buf = SongBuffer.from_bytes(out)
    add_audio_track(
        buf,
        SongTrackSpec(
            name="Added",
            channel=SongChannelSpec(
                name="Added",
                inserts=(SongInsertSpec(name="OffPlug", class_id=_CLAP_GUID, disabled=True, preset_type="clappreset", preset_bytes=clap_blob),),
            ),
        ),
    )
    added_ch = next(c for c in songlib.SongSession.from_bytes(buf.to_bytes()).channels if c.name == "Added")
    assert added_ch.inserts[0].disabled is True and added_ch.inserts[0].bypassed is False

    with pytest.raises(songlib.SongValidationError):
        songlib.patches.set_insert_disabled(buf, {"label": "Added"}, slot_name="  ", disabled=True)

