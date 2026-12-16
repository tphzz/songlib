"""Regression tests for security, XML/UBJSON edge cases, selector guards, and transactional editing."""

from __future__ import annotations

from pathlib import Path

import pytest

from songlib import (
    SongBuffer,
    SongChannelPatch,
    SongClipSpec,
    SongCorruptFileError,
    SongInsertSpec,
    SongNotFoundError,
    SongSendSpec,
    SongSession,
    SongSessionBuilder,
    SongSessionSpec,
    SongValidationError,
    generate_missing_audio,
    match_channel_selector,
)
from songlib.lowlevel import (
    MIXTOOL_CLASS_ID,
    build_mixtool_fxpreset_bytes,
    build_vstpreset,
    dump_ubjson,
    format_s1_float32,
    normalize_zip_member_name,
    parse_presonus_xml,
    parse_ubjson,
    probe_aiff_header,
    probe_wav_header,
    read_preset_settings,
)
from songlib.patches import (
    apply_channel_patches,
    quantize_midi_notes,
    relink_media_clip,
    scale_midi_velocity,
    set_insert_bypass,
    set_metainfo_attr,
    set_transport_state,
)


def test_song_session_edit_context_manager_and_round_trip_verify(tmp_path: Path) -> None:
    src = tmp_path / "quick.song"
    dst = tmp_path / "quick_out.song"
    SongSessionBuilder(title="Quick Start").add_audio_track("Drums", volume_db=0.0, pan=0.0).save(src)

    song = SongSession.open(src)
    with song.edit() as ed:
        ed.channel("Drums").set_volume_db(-2.5).set_pan(0.5)
        ed.save(dst)

    reloaded = SongSession.open(dst)
    drums = reloaded.find_channel("Drums")
    assert drums.volume_db == pytest.approx(-2.5, abs=0.05)
    assert drums.pan == pytest.approx(0.5, abs=1e-4)


def test_channel_selector_rejects_unknown_keys_and_matches_xml_entities() -> None:
    raw = (
        SongSessionBuilder(title="Entities")
        .add_audio_track("Kick & Snare", volume_db=0.0)
        .add_audio_track("Bob's Vocal", volume_db=0.0)
        .add_audio_track("Bass", volume_db=0.0)
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    with pytest.raises(SongValidationError, match="Unknown channel selector"):
        match_channel_selector(sess.channels, {"channel": "Bass"})

    buf = SongBuffer.from_bytes(raw)
    with pytest.raises(SongValidationError, match="Unknown channel selector"):
        apply_channel_patches(buf, [SongChannelPatch(selector={"channel": "Bass"}, volume_db=-10.0)])

    changed = apply_channel_patches(
        buf,
        [
            SongChannelPatch(selector={"name": "Kick & Snare"}, volume_db=-6.0),
            SongChannelPatch(selector={"name": "Bob's Vocal"}, volume_db=-3.0),
        ],
    )
    assert changed == 2
    reloaded = buf.parse()
    assert reloaded.find_channel("Kick & Snare").volume_db == pytest.approx(-6.0, abs=0.05)
    assert reloaded.find_channel("Bob's Vocal").volume_db == pytest.approx(-3.0, abs=0.05)
    assert reloaded.find_channel("Bass").volume_db == pytest.approx(0.0, abs=0.05)


def test_insert_bypass_scopes_pre_vs_post_fader_and_reversed_uid_attrs() -> None:
    raw = (
        SongSessionBuilder(title="Inserts")
        .add_audio_track(
            "Kick",
            inserts=(
                SongInsertSpec(name="Mixtool", post_fader=False),
                SongInsertSpec(name="Limiter", post_fader=True),
            ),
        )
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    # Reverse attribute order on <UID> to verify order-independent UID matching
    mixer_xml = buf.read_text("Devices/audiomixer.xml")
    mixer_xml = mixer_xml.replace('<UID x:id="uniqueID" uid="', '<UID uid="', 1)
    idx = mixer_xml.find('<UID uid="')
    end = mixer_xml.find("/>", idx)
    mixer_xml = mixer_xml[:end] + ' x:id="uniqueID"' + mixer_xml[end:]
    buf.write_text("Devices/audiomixer.xml", mixer_xml)

    kick_uid = buf.parse().find_channel("Kick").uid
    assert kick_uid is not None
    set_insert_bypass(buf, {"uid": kick_uid}, slot_name="FX01", bypassed=True, post_fader=False)
    reloaded = buf.parse()
    ins = reloaded.find_channel("Kick").inserts
    assert ins[0].post_fader is False and ins[0].bypassed is True
    assert ins[1].post_fader is True and ins[1].bypassed is False


def test_zip_member_traversal_and_dot_rejected() -> None:
    for bad in ("/etc/passwd", "\\windows\\win.ini", ".", "..", "a/../b", "C:evil.txt"):
        with pytest.raises(SongValidationError):
            normalize_zip_member_name(bad)

    with pytest.raises(SongValidationError):
        SongSessionBuilder().add_extra_entry("../../evil.txt", b"pwn").to_bytes()


def test_xml_prolog_comments_self_closing_metainfo_and_transport_zero() -> None:
    root = parse_presonus_xml('<!-- <note> -->\n<Song><List x:id="Tracks"/></Song>')
    assert root.tag == "Song"

    buf = SongBuffer.from_bytes(SongSessionBuilder(title="T").to_bytes())
    buf.write_text("metainfo.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<MetaInformation/>\n')
    set_metainfo_attr(buf, "Media:Title", "Fixed Self Closing")
    assert buf.parse().info.title == "Fixed Self Closing"

    buf.remove_entry("Devices/transportdevice.xml")
    set_transport_state(buf, position_seconds=0.0, loop_start_seconds=0.0, loop_end_seconds=0.0, loop_active=False)
    tr = buf.parse().info.transport
    assert tr is not None and tr.loop_end_seconds == 0.0

    buf.write_text("Devices/transportdevice.xml", "<UnexpectedRoot/>")
    with pytest.raises(SongNotFoundError):
        set_transport_state(buf, position_seconds=1.0)


def test_relink_clip_prefers_path_over_leading_datapath() -> None:
    buf = SongBuffer.from_bytes(SongSessionBuilder(title="Relink").to_bytes())
    buf.write_text(
        "Song/mediapool.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\n<MediaPool>\n'
        '  <AudioClip mediaID="M1"><Url x:id="dataPath" url="media:///Performances/Keep.musicx"/>'
        '<Url x:id="path" url="file:///D:/Bob\'s Mix/kick.wav"/></AudioClip>\n</MediaPool>\n',
    )
    relink_media_clip(buf, media_id="M1", new_path="/new/kick.wav")
    clip = buf.parse().media[0]
    assert clip.data_path == "Performances/Keep.musicx"
    assert clip.file_path == "/new/kick.wav"


def test_nan_overflow_ascii_ubjson_and_truncated_audio_guards(tmp_path: Path) -> None:
    buf = SongBuffer.from_bytes(SongSessionBuilder(title="NaN").to_bytes())
    buf.write_bytes(
        "Performances/P.musicx",
        dump_ubjson({"timeFormat": 2, "events": [{"start": 0.0, "pitch": 60, "noteId": 1, "length": 1.0, "velocity": 0.5}]}),
    )
    with pytest.raises(SongValidationError):
        scale_midi_velocity(buf, "Performances/P.musicx", float("nan"))
    with pytest.raises(SongValidationError):
        quantize_midi_notes(buf, "Performances/P.musicx", grid_beats=float("nan"))
    with pytest.raises(SongValidationError):
        SongSessionSpec(tempo_bpm=float("nan")).validate()
    with pytest.raises(SongValidationError):
        format_s1_float32(1e100)
    with pytest.raises(SongValidationError):
        build_vstpreset("Ü" * 4, [("Comp", b"x")])
    with pytest.raises(SongCorruptFileError):
        parse_ubjson(b"[$i]")  # typed container '$' without '#' count

    bad_wav = tmp_path / "trunc.wav"
    bad_wav.write_bytes(b"RIFF\x20\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00")
    assert probe_wav_header(bad_wav) is None
    bad_aiff = tmp_path / "trunc.aif"
    bad_aiff.write_bytes(b"FORM\x20\x00\x00\x00AIFFCOMM\x00\x00\x00\x12\x00\x01")
    assert probe_aiff_header(bad_aiff) is None


def test_generate_missing_audio_disambiguates_duplicate_basenames(tmp_path: Path) -> None:
    raw = (
        SongSessionBuilder(title="Dups")
        .add_audio_track(
            "T1",
            clips=(
                SongClipSpec(name="A", file_path="/dir1/kick.wav"),
                SongClipSpec(name="B", file_path="/dir2/kick.wav"),
            ),
        )
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    created = generate_missing_audio(sess, tmp_path / "out")
    assert len(created) == 2
    assert len({p.name for p in created}) == 2


def test_document_title_color_sentinel_and_tempo_envelope_conventions() -> None:
    raw = create_blank_song_bytes_helper()
    sess = SongSession.from_bytes(raw)
    assert sess.info.title == "Format Conventions"
    assert sess.info.sample_rate == 96000
    assert sess.info.bit_depth == 32
    assert sess.info.tempo_bpm == pytest.approx(135.0, abs=1e-3)
    assert sess.channels[0].color is None  # \ufff900000000 normalized to None
    assert [m.marker_type for m in sess.markers] == ["2", "3"]


def create_blank_song_bytes_helper() -> bytes:
    from songlib import create_blank_song_bytes

    return create_blank_song_bytes(
        title="Format Conventions",
        sample_rate=96000,
        bit_depth=32,
        tempo_bpm=135.0,
    )


def test_bus_folder_nested_folders_collapse_and_pruning() -> None:
    raw = (
        SongSessionBuilder(title="Folder Routing")
        .add_bus_folder("Drums", volume_db=-2.0, expanded=True)
        .add_folder("Overheads", parent_folder="Drums", expanded=False)
        .add_audio_track("OH", format="Stereo", output_name="Drums", parent_folder="Overheads")
        .add_audio_track("Kick", format="Mono", output_name="Drums", parent_folder="Drums")
        .add_bus_folder("Empty Bus Folder")
        .add_folder("Empty Child", parent_folder="Empty Bus Folder")
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    assert sess.find_track("Drums").expanded is True
    assert sess.find_track("Overheads").expanded is False
    assert sess.find_track("Overheads").parent_folder == "Drums"
    assert sess.find_track("OH").parent_folder == "Overheads"
    assert sess.find_track("Kick").parent_folder == "Drums"
    assert sess.find_channel("Drums").kind == "AudioGroupChannel"
    assert sess.find_channel("Drums").input_gain_db == 0.0

    # Collapse Drums and prune nested empty folders (including Empty Bus Folder + its AudioGroupChannel)
    with sess.edit() as ed:
        ed.set_folder_expanded("Drums", expanded=False)
        ed.prune_empty_folders()
        patched = SongSession.from_bytes(ed.to_bytes())

    assert patched.find_track("Drums").expanded is False
    names = {t.name for t in patched.tracks}
    assert "Empty Child" not in names and "Empty Bus Folder" not in names
    assert "Empty Bus Folder" not in {c.label for c in patched.channels}
    assert "Drums" in names and "OH" in names


def test_audio_event_bar1_omitted_start_seconds_timeformat_and_input_gain() -> None:
    raw = (
        SongSessionBuilder(title="Audio Events", sample_rate=48000, tempo_bpm=120.0)
        .add_audio_track(
            "Kick",
            format="Mono",
            volume_db=3.0,
            input_gain_db=-3.0,
            tempo_follow=0,
            clips=(
                SongClipSpec(
                    name="kick_mono",
                    file_path="C:/Mix/Media/kick_mono.wav",
                    start_seconds=0.0,
                    length_seconds=10.0,
                    sample_rate=48000,
                    bit_depth=24,
                    channels=1,
                    frame_count=480000,
                ),
            ),
        )
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    trk = sess.find_track("Kick")
    assert len(trk.events) == 1
    assert trk.events[0].start_seconds == 0.0
    assert trk.events[0].length_seconds == pytest.approx(10.0)
    assert trk.events[0].length_beats == pytest.approx(20.0)
    assert trk.events[0].file_path == "C:/Mix/Media/kick_mono.wav"
    assert sess.find_channel("Kick").input_gain_db == pytest.approx(-3.0)

    with sess.edit() as ed:
        ed.channel("Kick").set_input_gain_db(-6.5).set_phase_invert(left=True, right=False)
        patched = SongSession.from_bytes(ed.to_bytes())
    kick_ch = patched.find_channel("Kick")
    assert kick_ch.input_gain_db == pytest.approx(-6.5)
    assert kick_ch.invert_phase_l is True
    assert kick_ch.invert_phase_r is False


def test_mixtool_fxpreset_bom_decode_and_slot1_injection_shifts_existing_inserts() -> None:
    fx_bytes = build_mixtool_fxpreset_bytes(gain_db=-6.5, invert_phase_l=True, invert_phase_r=False)
    assert fx_bytes.startswith(b"\xef\xbb\xbf<?xml")
    fmt, params = read_preset_settings(fx_bytes)
    assert fmt == "xml"
    assert float(params["gain"]) == pytest.approx(10 ** (-6.5 / 20.0), rel=1e-6)
    assert params["phaseflipleft"] == "1"
    assert params["phaseflipright"] == "0"

    raw = (
        SongSessionBuilder(title="Insert Slots")
        .add_audio_track(
            "Kick",
            format="Mono",
            inserts=(
                SongInsertSpec(
                    name="Pro EQ",
                    class_id="{D9AE9ACD-69B4-4B43-B8D5-983E39C559A5}",
                    preset_type="dsppreset",
                    category="AudioEffect",
                    sub_category="(Native)/Equalizer",
                    preset_bytes=b'{"parameters":{"outputGain":{"value":0.5}}}',
                ),
            ),
        )
        .add_audio_track("Snare", format="Mono")
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    assert [(i.slot_name, i.name) for i in sess.find_channel("Kick").inserts] == [("FX01", "Pro EQ")]
    assert sess.find_channel("Snare").inserts == ()

    with sess.edit() as ed:
        ed.channel("Kick").inject_mixtool_trim(gain_db=-6.5, invert_phase_l=True)
        ed.channel("Kick").inject_mixtool_trim(gain_db=-2.0)
        ed.channel("Snare").inject_mixtool_trim(gain_db=3.0)
        patched_bytes = ed.to_bytes()

    patched = SongSession.from_bytes(patched_bytes)
    kick_ins = patched.find_channel("Kick").inserts
    assert [(i.slot_name, i.name, i.class_id) for i in kick_ins] == [
        ("FX01", "Mixtool", MIXTOOL_CLASS_ID),
        ("FX02", "Mixtool", MIXTOOL_CLASS_ID),
        ("FX03", "Pro EQ", "{D9AE9ACD-69B4-4B43-B8D5-983E39C559A5}"),
    ]
    assert kick_ins[0].preset_path != kick_ins[1].preset_path
    buf = SongBuffer.from_bytes(patched_bytes)
    assert kick_ins[0].preset_path is not None and kick_ins[1].preset_path is not None
    assert kick_ins[2].preset_path is not None
    fmt0, p0 = read_preset_settings(buf.read_bytes(kick_ins[0].preset_path))
    fmt1, p1 = read_preset_settings(buf.read_bytes(kick_ins[1].preset_path))
    fmt2, p2 = read_preset_settings(buf.read_bytes(kick_ins[2].preset_path))
    assert fmt0 == "xml" and float(p0["gain"]) == pytest.approx(10 ** (-2.0 / 20.0), rel=1e-6)
    assert fmt1 == "xml" and float(p1["gain"]) == pytest.approx(10 ** (-6.5 / 20.0), rel=1e-6)
    assert p1["phaseflipleft"] == "1"
    assert fmt2 == "json" and p2["outputGain"] == 0.5
    snare_ins = patched.find_channel("Snare").inserts
    assert len(snare_ins) == 1 and snare_ins[0].slot_name == "FX01" and snare_ins[0].name == "Mixtool"


def test_edit_groups_fourcc_parsing_and_reset_arrange_view_top() -> None:
    editgroup_xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<EditGroupManager groupsSuspended="0">\r\n'
        '\t<Attributes x:id="groups" count="1">\r\n'
        '\t\t<List x:id="items">\r\n'
        '\t\t\t<EditGroup id="group1" title="Drums Grp" active="1">\r\n'
        '\t\t\t\t<List x:id="linked">\r\n'
        '\t\t\t\t\t<Data value="1162103124"/>\r\n'
        '\t\t\t\t\t<Data value="1987013749"/>\r\n'
        '\t\t\t\t</List>\r\n'
        '\t\t\t</EditGroup>\r\n'
        '\t\t</List>\r\n'
        '\t</Attributes>\r\n'
        '</EditGroupManager>\r\n'
    ).encode("utf-8")
    perspective_xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<Perspective>\r\n'
        '\t<PerspectiveFrameState name="EditorZone" visible="1" detached="0" windowID="Console"/>\r\n'
        '\t<Attributes x:id="layout" version="1">\r\n'
        '\t\t<Section path="TrackList47TrackList47TrackListScrollView">\r\n'
        '\t\t\t<Attributes h="12" v="210"/>\r\n'
        '\t\t</Section>\r\n'
        '\t</Attributes>\r\n'
        '</Perspective>\r\n'
    ).encode("utf-8")
    editor_xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<Editor>\r\n'
        '\t<Attributes x:id="TrackList" selectedTrack="15" selectedTrackList="1">\r\n'
        '\t\t<Attributes x:id="TimeLine1" timeZoom="0.01" timeOffset="25" autoScroll="1"/>\r\n'
        '\t</Attributes>\r\n'
        '</Editor>\r\n'
    ).encode("utf-8")

    raw = (
        SongSessionBuilder(title="View Reset")
        .add_audio_track("T1", format="Mono")
        .add_audio_track("T2", format="Mono")
        .add_extra_entry("Devices/editgroupmanager.xml", editgroup_xml)
        .add_extra_entry("Workspace/perspective.xml", perspective_xml)
        .add_extra_entry("Song/editor.xml", editor_xml)
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    assert len(sess.edit_groups) == 1
    assert sess.edit_groups[0].title == "Drums Grp"
    assert sess.edit_groups[0].linked_flags == ("EDIT", "volu")

    with sess.edit() as ed:
        ed.set_transport(position_seconds=32.0)
        ed.reset_arrange_view_top()
        patched_bytes = ed.to_bytes()

    patched = SongSession.from_bytes(patched_bytes)
    assert patched.info.transport is not None
    assert patched.info.transport.position_seconds == 0.0
    buf = SongBuffer.from_bytes(patched_bytes)
    p_txt = buf.read_text("Workspace/perspective.xml")
    e_txt = buf.read_text("Song/editor.xml")
    assert 'visible="0"' in p_txt and 'windowID=""' in p_txt
    assert 'h="0"' in p_txt and 'v="0"' in p_txt
    assert 'selectedTrack="0"' in e_txt and 'selectedTrackList="0"' in e_txt and 'timeOffset="0"' in e_txt


def test_sends_prefader_pan_audio_effect_channel_and_sidechain_graph() -> None:
    raw = (
        SongSessionBuilder(title="Sends Routing")
        .add_audio_track(
            "Kick",
            format="Mono",
            sends=(SongSendSpec("Reverb", level_db=-12.0, pre_fader=True, bypassed=True, pan=-0.5, lock_pan=False),),
        )
        .add_bus("Reverb", kind="FXChannel")
        .add_bus(
            "Bass Bus",
            inserts=(SongInsertSpec(name="Compressor", class_id="{36F3F4D1-CBB4-4BF7-A7E3-EBCCED53718B}"),),
        )
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    rev = sess.find_channel("Reverb")
    assert rev.kind == "AudioEffectChannel"
    kick = sess.find_channel("Kick")
    assert len(kick.sends) == 1
    sd = kick.sends[0]
    assert sd.destination_name == "Reverb"
    assert sd.level_db == pytest.approx(-12.0, abs=1e-4)
    assert sd.pre_fader is True
    assert sd.bypassed is True
    assert sd.pan == pytest.approx(-0.5, abs=1e-5)
    assert sd.lock_pan is False

    # Verify sidechain edge resolution via Compressor's deviceData uniqueID
    comp_uid = sess.find_channel("Bass Bus").inserts[0].device_uid
    assert comp_uid is not None
    buf = SongBuffer.from_bytes(raw)
    import re
    mx = re.sub(
        r'<Connection x:id="destination"[^>]*friendlyName="Main"[^>]*/>',
        f'<Connection x:id="destination" objectID="{comp_uid}/AudioInput01" friendlyName="Bass Bus · Inserts · Compressor/SC"/>',
        buf.read_text("Devices/audiomixer.xml"),
        count=1,
    )
    buf.write_text("Devices/audiomixer.xml", mx)
    sc_sess = SongSession.from_bytes(buf.to_bytes())
    sc_edges = [e for e in sc_sess.routing_graph().edges if e.kind == "sidechain"]
    assert len(sc_edges) == 1
    assert sc_edges[0].bus_name == "Compressor (SC)"


def test_dual_pan_and_cascading_vca_linking_round_trip() -> None:
    raw = (
        SongSessionBuilder(title="Pan and VCA")
        .add_audio_track("MonoTrk", format="Mono", pan=0.0, vca_parent="VCA Drums")
        .add_audio_track("StereoTrk", format="Stereo", pan=-0.5, pan_right=0.75, pan_stereo_mode=1, vca_parent="VCA Drums")
        .add_vca("VCA Drums", vca_parent="VCA All")
        .add_vca("VCA All")
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    st = sess.find_channel("StereoTrk")
    assert st.pan_stereo_mode == 1
    assert st.pan == pytest.approx(-0.5)
    assert st.pan_right == pytest.approx(0.75)
    assert st.pan_width == pytest.approx(0.625)
    assert st.vca_parent == "VCA Drums"
    assert st.vca_parent_id is not None and st.vca_parent_id.endswith("/Output")

    vd = sess.find_channel("VCA Drums")
    assert vd.kind == "AudioVCAChannel"
    assert vd.solo is False
    assert vd.vca_parent == "VCA All"

    vca_edges = [e for e in sess.routing_graph().edges if e.kind == "vca_control"]
    assert len(vca_edges) == 3


def test_volume_curve_clip_gain_fades_subclips_and_gain_envelope() -> None:
    raw = (
        SongSessionBuilder(title="Clip Envelopes", sample_rate=48000, tempo_bpm=120.0)
        .add_audio_track(
            "Kick",
            format="Mono",
            clips=(
                SongClipSpec(
                    name="kick_mono",
                    file_path="C:/Mix/Media/kick_mono.wav",
                    start_seconds=0.0,
                    length_seconds=4.01,
                    sample_rate=48000,
                    bit_depth=24,
                    channels=1,
                    frame_count=480000,
                    gain_db=-6.0,
                    fade_in_seconds=0.5,
                    fade_in_type=2,
                    fade_in_bend=0.15,
                    fade_out_seconds=0.02,
                ),
                SongClipSpec(
                    name="kick_mono",
                    file_path="C:/Mix/Media/kick_mono.wav",
                    start_seconds=3.99,
                    length_seconds=6.01,
                    offset_seconds=3.99,
                    sample_rate=48000,
                    bit_depth=24,
                    channels=1,
                    frame_count=480000,
                    gain_db=-6.0,
                    fade_in_seconds=0.02,
                    fade_out_seconds=1.0,
                    fade_out_type=2,
                    fade_out_bend=0.05,
                ),
            ),
        )
        .add_extra_entry(
            "ClipData/Audio/kick_mono/kick_mono.gain(0).envelopex",
            dump_ubjson({"bipolar": 1, "events": [{"value": 0.01}, {"start": 96000.0, "value": 0.0070794578}]}),
        )
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    evs = sess.find_track("Kick").events
    assert len(evs) == 2
    assert evs[0].start_seconds == pytest.approx(0.0)
    assert evs[0].length_seconds == pytest.approx(4.01, abs=1e-4)
    assert evs[0].gain_db == pytest.approx(-6.0, abs=1e-3)
    assert evs[0].fade_in_seconds == pytest.approx(0.5, abs=1e-4)
    assert evs[0].fade_in_type == 2
    assert evs[0].fade_in_bend == pytest.approx(0.15, abs=1e-4)
    assert evs[1].start_beat == pytest.approx(7.98, abs=1e-3)
    assert evs[1].start_seconds == pytest.approx(3.99, abs=1e-3)
    assert evs[1].clip_offset_seconds == pytest.approx(3.99, abs=1e-4)
    assert evs[1].fade_out_seconds == pytest.approx(1.0, abs=1e-4)
    clip_envs = [a for a in sess.automation if a.entry_name.startswith("ClipData/")]
    assert len(clip_envs) == 1 and len(clip_envs[0].points) == 2


def test_template_patching_add_tracks_folders_media_rename_clear_input_and_prune_vcas() -> None:
    console_xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<MixerConsole>\r\n'
        '\t<Attributes x:id="channelSettings" version="1">\r\n'
        '\t\t<Section path="00000000000000000000000000000001"><Attributes visible="1" expanded="0" order="0"/></Section>\r\n'
        '\t</Attributes>\r\n'
        '\t<Attributes x:id="channelBanks" remoteEdit="0">\r\n'
        '\t\t<ChannelShowHidePreset x:id="ScreenBank" name="" version="1">\r\n'
        '\t\t\t<List x:id="visible"/>\r\n'
        '\t\t</ChannelShowHidePreset>\r\n'
        '\t</Attributes>\r\n'
        '</MixerConsole>\r\n'
    ).encode("utf-8")
    template_bytes = (
        SongSessionBuilder(title="Mix Template", sample_rate=48000, bit_depth=24, tempo_bpm=120.0)
        .add_bus_folder("Drums", color="#ff2a2a")
        .add_bus_folder("Unused Folder", color="#2a2aff")
        .add_audio_track("Guide", format="Mono")
        .add_vca("VCA Used")
        .add_vca("VCA Unused")
        .add_extra_entry("Devices/mixerconsole.xml", console_xml)
        .to_bytes()
    )
    # Inject a RecordUnit onto Guide (AudioTrackChannel) to test clear_hardware_input
    tbuf = SongBuffer.from_bytes(template_bytes)
    mx = tbuf.read_text("Devices/audiomixer.xml")
    guide_pos = mx.index('label="Guide"')
    fx_pos = mx.index('<Attributes x:id="InputFX"', guide_pos)
    mx = (
        mx[:fx_pos]
        + '<Attributes x:id="RecordUnit"><Attributes x:id="recordPort" recordArmed="1"/></Attributes>'
        + mx[fx_pos:]
    )
    tbuf.write_text("Devices/audiomixer.xml", mx)
    sess = SongSession.from_bytes(tbuf.to_bytes())
    assert sess.find_channel("Guide").record_armed is True

    clip = SongClipSpec(
        name="kick_mono",
        file_path="C:/Mix/Media/kick_mono.wav",
        start_seconds=0.0,
        length_seconds=10.0,
        sample_rate=48000,
        bit_depth=24,
        channels=1,
        frame_count=480000,
        gain_db=-3.0,
    )
    with sess.edit() as ed:
        ed.add_audio_track(
            "Kick",
            format="Mono",
            volume_db=-4.5,
            pan=-0.25,
            input_gain_db=4.5,
            parent_folder="Drums",
            vca_parent="VCA Used",
            color="#ff2a2a",
            clips=(clip,),
            document_path="C:/Mix/Patched.song",
        )
        ed.add_audio_track(
            "Kick Copy",
            format="Mono",
            parent_folder="Drums",
            clips=(clip,),
        )
        ed.add_bus_folder("Bass", color="#2aff2a")
        ed.add_audio_track("Bass DI", format="Mono", parent_folder="Bass")
        ed.rename_track("Drums", "Drum Bus")
        ed.channel("Guide").clear_hardware_input()
        ed.prune_empty_folders()
        ed.prune_unused_vcas()
        patched_bytes = ed.to_bytes()

    patched = SongSession.from_bytes(patched_bytes)
    # Drums renamed -> Drum Bus; Kick routed automatically to Drum Bus & linked to VCA Used
    kick_trk = patched.find_track("Kick")
    assert kick_trk.parent_folder == "Drum Bus"
    assert len(kick_trk.events) == 1 and kick_trk.events[0].gain_db == pytest.approx(-3.0, abs=1e-3)
    kick_ch = patched.find_channel("Kick")
    assert kick_ch.output_name == "Drum Bus"
    assert kick_ch.volume_db == pytest.approx(-4.5, abs=1e-2)
    assert kick_ch.input_gain_db == pytest.approx(4.5, abs=1e-2)
    assert kick_ch.vca_parent == "VCA Used"
    # Shared WAV deduplicated with useCount=2
    assert len(patched.media) == 1 and patched.media[0].use_count == 2
    # Unused folder & unused VCA pruned; used folder & used VCA kept
    t_names = {t.name for t in patched.tracks}
    c_names = {c.label for c in patched.channels}
    assert "Unused Folder" not in t_names and "Unused Folder" not in c_names
    assert "VCA Unused" not in c_names and "VCA Used" in c_names
    assert "Bass" in t_names and patched.find_channel("Bass DI").output_name == "Bass"
    # Guide hardware input cleared & mixerconsole updated with Kick's UID
    assert patched.find_channel("Guide").record_armed is False
    pbuf = SongBuffer.from_bytes(patched_bytes)
    mc_txt = pbuf.read_text("Devices/mixerconsole.xml")
    assert kick_ch.uid is not None and kick_ch.uid in mc_txt
    assert "Patched.song" in pbuf.read_text("Song/mediapool.xml")
