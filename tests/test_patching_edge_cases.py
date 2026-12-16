"""Focused behavior and edge-case regression tests for XML codecs, template patching, and legacy compatibility."""

from __future__ import annotations

import time

import pytest

from songlib import (
    SongBuffer,
    SongChannelPatch,
    SongChannelSpec,
    SongClipSpec,
    SongInsertSpec,
    SongNotFoundError,
    SongSendSpec,
    SongSession,
    SongSessionBuilder,
    SongTrackSpec,
    SongValidationError,
)
from songlib.lowlevel import extract_xml_attr, set_xml_attr
from songlib.patches import (
    add_audio_track,
    add_folder,
    apply_channel_patches,
    clear_hardware_input,
    inject_insert_slot1,
    patch_xml_preset_attr,
    prune_empty_folders,
    prune_unused_vcas,
    register_audio_media,
    rename_track,
    reset_arrange_view_top,
    set_folder_expanded,
    set_insert_bypass,
    set_metainfo_attr,
)


def test_xml_attr_tokenizer_ignores_quoted_attribute_like_substrings() -> None:
    tag = '<AudioTrackChannel gain="1" name="Mix solo=\'1\'" label="Mix solo=\'1\'" solo="0">'
    assert extract_xml_attr(tag, "solo") == "0"
    assert extract_xml_attr(tag, "name") == "Mix solo='1'"

    updated = set_xml_attr(tag, "solo", "1")
    assert extract_xml_attr(updated, "name") == "Mix solo='1'"
    assert extract_xml_attr(updated, "solo") == "1"

    removed = set_xml_attr(updated, "solo", None)
    assert extract_xml_attr(removed, "name") == "Mix solo='1'"
    assert extract_xml_attr(removed, "solo") is None


def test_legacy_nested_folders_preserved_by_prune_and_rename_targets_direct_channel_id() -> None:
    raw = SongSessionBuilder(title="Legacy Nested").add_audio_track("Kick", format="Mono").to_bytes()
    buf = SongBuffer.from_bytes(raw)
    kick_uid = SongSession.from_bytes(raw).find_channel("Kick").uid
    assert kick_uid is not None
    legacy_song = (
        '<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<Song><Attributes x:id="Root"><List x:id="Tracks">\r\n'
        '\t<FolderTrack name="Drums">\r\n'
        '\t\t<List x:id="Tracks">\r\n'
        '\t\t\t<MediaTrack mediaType="Audio" name="Kick">\r\n'
        f'\t\t\t\t<UID x:id="channelID" uid="{kick_uid}"/>\r\n'
        "\t\t\t</MediaTrack>\r\n"
        '\t\t\t<FolderTrack name="EmptyNested"/>\r\n'
        "\t\t</List>\r\n"
        "\t</FolderTrack>\r\n"
        "</List></Attributes></Song>\r\n"
    )
    buf.write_text("Song/song.xml", legacy_song)

    pruned = prune_empty_folders(buf)
    assert pruned == ("EmptyNested",)
    mid = SongSession.from_bytes(buf.to_bytes())
    assert {t.name for t in mid.tracks} == {"Drums", "Kick"}
    assert mid.find_channel("Kick").uid == kick_uid

    # Renaming the legacy plain FolderTrack must NOT hijack child Kick's channelID
    rename_track(buf, "Drums", "Percussion & Kits")
    after = SongSession.from_bytes(buf.to_bytes())
    assert {t.name for t in after.tracks} == {"Percussion & Kits", "Kick"}
    assert after.find_channel("Kick").label == "Kick"

    # Adding a track into legacy nested FolderTrack must NOT route to Kick's AudioTrackChannel
    add_audio_track(buf, SongTrackSpec(name="Snare", format="Mono", parent_folder="Percussion & Kits"))
    final = SongSession.from_bytes(buf.to_bytes())
    assert final.find_track("Snare").parent_folder == "Percussion & Kits"
    assert final.find_channel("Snare").output_name == "Main"


def test_self_closing_containers_expand_cleanly_across_all_patchers() -> None:
    raw = SongSessionBuilder(title="Self Closing").to_bytes()
    buf = SongBuffer.from_bytes(raw)
    buf.write_text(
        "Song/song.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<Song><Attributes x:id="Root"><List x:id="Tracks"/></Attributes></Song>\r\n',
    )
    buf.write_text(
        "Devices/audiomixer.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<AudioMixer><Attributes x:id="channels"/></AudioMixer>\r\n',
    )
    add_folder(buf, "Drums", expanded=False)
    # Force FolderTrack to self-closing and expand it
    sxml = buf.read_text("Song/song.xml")
    buf.write_text(
        "Song/song.xml",
        sxml.replace("</FolderTrack>", "").replace('name="Drums">', 'name="Drums"/>', 1).split("<Attributes x:id=\"AutomationRegionList\"")[0]
        + "\r\n</List></Attributes></Song>\r\n",
    )
    set_folder_expanded(buf, "Drums", expanded=True)
    assert SongSession.from_bytes(buf.to_bytes()).find_track("Drums").expanded is True
    # Collapse cleanly removes even `<Attributes x:id="attributes" />` with space before `/>`
    buf.write_text(
        "Song/song.xml",
        buf.read_text("Song/song.xml").replace('expanded="1"/>', 'expanded="1" />'),
    )
    set_folder_expanded(buf, "Drums", expanded=False)
    assert '<Attributes x:id="attributes"' not in buf.read_text("Song/song.xml")

    # Self-closing AudioTrackChannel handles InputFX and Slot-1 insert injection cleanly
    buf.write_text(
        "Devices/audiomixer.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<AudioMixer><Attributes x:id="channels"><ChannelGroup name="AudioTrack">'
        '<AudioTrackChannel name="Kick" label="Kick" gain="1" pan="0.5"/>'
        "</ChannelGroup></Attributes></AudioMixer>\r\n",
    )
    apply_channel_patches(buf, (SongChannelPatch(selector={"label": "Kick"}, input_gain_db=-3.0),))
    inject_insert_slot1(buf, {"label": "Kick"}, SongInsertSpec(name="Mixtool"))
    parsed = SongSession.from_bytes(buf.to_bytes())
    assert parsed.find_channel("Kick").input_gain_db == pytest.approx(-3.0)
    assert [i.name for i in parsed.find_channel("Kick").inserts] == ["Mixtool"]


def test_clear_hardware_input_handles_nested_and_overlapping_record_units() -> None:
    raw = SongSessionBuilder(title="Nested Rec").add_audio_track("Kick", format="Mono").to_bytes()
    buf = SongBuffer.from_bytes(raw)
    mx = buf.read_text("Devices/audiomixer.xml").replace(
        '<Attributes x:id="InputFX"',
        '<Attributes x:id="Input"><Attributes x:id="RecordUnit"><RecordUnit port="1"/></Attributes></Attributes>'
        '<Attributes x:id="InputFX"',
        1,
    )
    buf.write_text("Devices/audiomixer.xml", mx)
    cleared = clear_hardware_input(buf, {"label": "Kick"})
    assert cleared == 1
    assert "RecordUnit" not in buf.read_text("Devices/audiomixer.xml")


def test_prune_unused_vcas_and_cascading_folder_buses_respect_friendly_names_and_uidless_vcas() -> None:
    raw = (
        SongSessionBuilder(title="Cascade Prune")
        .add_bus_folder("Outer Bus")
        .add_bus_folder("Inner Bus", output_name="Outer Bus", parent_folder="Outer Bus")
        .add_audio_track("Kick", format="Mono")
        .add_vca("VCA Friendly")
        .add_vca("VCA Child", vca_parent="VCA Parent")
        .add_vca("VCA Parent")
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    mx = buf.read_text("Devices/audiomixer.xml")
    # Attach friendlyName-only VCA ref on Kick (not Outer Bus!) and inject a UID-less unused VCA
    kick_pos = mx.index('label="Kick"')
    kick_fx = mx.index('<Attributes x:id="InputFX"', kick_pos)
    mx = (
        mx[:kick_fx]
        + '<Attributes x:id="VCATarget"><Connection x:id="vcaTarget" friendlyName="VCA Friendly"/></Attributes>'
        + mx[kick_fx:]
    ).replace(
        '<ChannelGroup name="AudioVCA" flags="1">',
        '<ChannelGroup name="AudioVCA" flags="1">\r\n\t\t\t<AudioVCAChannel name="NoUidVCA" label="NoUidVCA" gain="1"/>',
        1,
    )
    buf.write_text("Devices/audiomixer.xml", mx)

    pruned_folders = prune_empty_folders(buf, prune_unused_folder_buses=True)
    assert set(pruned_folders) == {"Inner Bus", "Outer Bus"}
    remaining_ch = {c.label for c in SongSession.from_bytes(buf.to_bytes()).channels}
    assert "Inner Bus" not in remaining_ch and "Outer Bus" not in remaining_ch

    pruned_vcas = prune_unused_vcas(buf)
    assert pruned_vcas.count("NoUidVCA") == 1
    assert set(pruned_vcas) == {"NoUidVCA", "VCA Child", "VCA Parent"}
    final_ch = {c.label for c in SongSession.from_bytes(buf.to_bytes()).channels}
    assert "VCA Friendly" in final_ch and "NoUidVCA" not in final_ch


def test_insert_slot1_and_bypass_scope_direct_children_fx09_to_fx10_and_safe_preset_paths() -> None:
    inserts = tuple(
        SongInsertSpec(name="FX01" if i == 1 else f"Plug{i}", preset_bytes=b'{"p":1}', preset_type="dsppreset")
        for i in range(1, 10)
    ) + (
        SongInsertSpec(name="PostMix", post_fader=True, preset_bytes=b'{"post":2}', preset_type="dsppreset"),
    )
    raw = (
        SongSessionBuilder(title="FX Scope")
        .add_audio_track("Track 1: Vox", format="Mono", inserts=inserts)
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    # Pre- and post-fader preset paths must not collide and must sanitize `:`
    s0 = SongSession.from_bytes(buf.to_bytes())
    ch0 = s0.find_channel("Track 1: Vox")
    paths = [i.preset_path for i in ch0.inserts]
    assert len(set(paths)) == len(paths)
    assert all(p is not None and ":" not in p for p in paths)

    # Inject Slot 1: shifts FX01..FX09 -> FX02..FX10 without corrupting deviceData name="FX01"
    inject_insert_slot1(
        buf,
        {"label": "Track 1: Vox"},
        SongInsertSpec(name="Mix/Tool:Trim", preset_bytes=b"abc", preset_type="fxpreset"),
    )
    set_insert_bypass(buf, {"label": "Track 1: Vox"}, slot_name="FX02", bypassed=True)
    s1 = SongSession.from_bytes(buf.to_bytes())
    pre = [i for i in s1.find_channel("Track 1: Vox").inserts if not i.post_fader]
    assert pre[0].slot_name == "FX01" and pre[0].name == "Mix/Tool:Trim"
    assert pre[1].slot_name == "FX02" and pre[1].name == "FX01" and pre[1].bypassed is True
    assert pre[-1].slot_name == "FX10" and pre[-1].name == "Plug9"

    # Patching channel pan must NOT overwrite a Send's nested Panner when channel lacks its own Panner
    raw_send = (
        SongSessionBuilder(title="Send Pan")
        .add_audio_track("Kick", format="Mono", sends=(SongSendSpec("Reverb", -6.0, pan=0.0),))
        .add_bus("Reverb", kind="FXChannel")
        .to_bytes()
    )
    sbuf = SongBuffer.from_bytes(raw_send)
    mx = sbuf.read_text("Devices/audiomixer.xml")
    p_start = mx.index('<Attributes x:id="Panner"')
    p_end = mx.index("</Attributes>", p_start) + len("</Attributes>")
    sbuf.write_text("Devices/audiomixer.xml", mx[:p_start] + mx[p_end:])
    apply_channel_patches(sbuf, (SongChannelPatch(selector={"label": "Kick"}, pan=-1.0),))
    patched_send = SongSession.from_bytes(sbuf.to_bytes()).find_channel("Kick").sends[0]
    assert patched_send.pan == pytest.approx(0.0, abs=1e-5)

    # Channel index order matches parse_audiomixer (ChannelGroup-first) and UID lookup ignores nested Panner UID
    ord_buf = SongBuffer.from_bytes(raw_send)
    ord_buf.write_text(
        "Devices/audiomixer.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<AudioMixer>'
        '<AudioTrackChannel name="Ungrouped" label="Ungrouped" uid="{UG-1}" gain="1" pan="0.5">'
        '<Attributes x:id="Panner" panX1="0.5"><UID x:id="uniqueID" uid="{PANNER-NOT-CH}"/></Attributes>'
        "</AudioTrackChannel>"
        '<Attributes x:id="channels"><ChannelGroup name="AudioTrack">'
        '<AudioTrackChannel name="Grouped0" label="Grouped0" uid="{GRP-0}" gain="1" pan="0.5"/>'
        "</ChannelGroup></Attributes></AudioMixer>\r\n",
    )
    inject_insert_slot1(ord_buf, {"index": 0}, SongInsertSpec(name="Mixtool"))
    apply_channel_patches(ord_buf, (SongChannelPatch(selector={"uid": "{UG-1}"}, muted=True),))
    ord_sess = SongSession.from_bytes(ord_buf.to_bytes())
    assert [i.name for i in ord_sess.find_channel("Grouped0").inserts] == ["Mixtool"]
    assert ord_sess.find_channel("Ungrouped").muted is True


def test_reset_arrange_view_top_skips_self_closing_scroll_section_and_clean_transport() -> None:
    persp = (
        b'<?xml version="1.0" encoding="UTF-8"?>\r\n<Perspective>'
        b'<PerspectiveFrameState name="EditorZone" visible="1" windowID="Console"/>'
        b'<Attributes x:id="layout">'
        b'<Section path="TrackList47TrackList47TrackListScrollView"/>'
        b'<Attributes x:id="other" keep="1"/>'
        b"</Attributes></Perspective>\r\n"
    )
    raw = (
        SongSessionBuilder(title="View Edge")
        .add_extra_entry("Workspace/perspective.xml", persp)
        .add_extra_entry("Presets/x.fxpreset", b"<AudioEffectPreset><Attributes x:id='A&amp;B' gain='1'/></AudioEffectPreset>")
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    res = reset_arrange_view_top(buf)
    assert res["perspective"] is True and res["transport"] is False
    assert "Devices/transportdevice.xml" not in buf.changed_entries
    assert '<Attributes x:id="other" keep="1"/>' in buf.read_text("Workspace/perspective.xml")

    set_metainfo_attr(buf, "Custom:A&B", "v1")
    set_metainfo_attr(buf, "Custom:A&B", "v2")
    assert buf.read_text("metainfo.xml").count("Custom:A&amp;B") == 1

    patch_xml_preset_attr(buf, "Presets/x.fxpreset", attr_name="gain", value="0.5", xid="A&B")
    assert "gain='0.5'" in buf.read_text("Presets/x.fxpreset")


def test_add_audio_track_and_folder_are_atomic_render_sends_escape_uid_and_handle_legacy_mixer() -> None:
    raw = (
        SongSessionBuilder(title="Template Atomic")
        .add_audio_track("Drums", format="Mono")
        .add_bus("Reverb", kind="FXChannel")
        .add_vca("Drums")
        .add_extra_entry(
            "Devices/mixerconsole.xml",
            b'<?xml version="1.0"?><MixerConsole><Attributes x:id="channelSettings"/><Attributes x:id="channelBanks"><ChannelShowHidePreset x:id="ScreenBank"><List x:id="visible"/></ChannelShowHidePreset></Attributes></MixerConsole>',
        )
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    # Invalid pan must raise AND leave buf completely untouched
    with pytest.raises(SongValidationError):
        add_audio_track(
            buf,
            SongTrackSpec(
                name="Bad",
                clips=(SongClipSpec(name="k", file_path="C:/k.wav"),),
                channel=SongChannelSpec(name="Bad", pan=99.0),
            ),
        )
    assert buf.changed_entries == ()
    # Non-existent explicit output / VCA must raise SongNotFoundError cleanly
    with pytest.raises(SongNotFoundError):
        add_audio_track(buf, SongTrackSpec(name="BadOut"), output_name="MissingBus")
    with pytest.raises(SongNotFoundError):
        add_audio_track(
            buf,
            SongTrackSpec(name="BadVca", channel=SongChannelSpec(name="BadVca", vca_parent="NoSuchVCA")),
        )
    assert buf.changed_entries == ()

    # Valid track with sends, VCA named "Drums" (not shadowed by track "Drums"), bad chars in UID, and document_path with clips=()
    add_audio_track(
        buf,
        SongTrackSpec(
            name="Snare",
            format="Mono",
            channel=SongChannelSpec(
                name="Snare",
                format="Mono",
                uid='{BAD"UID<1}',
                vca_parent="Drums",
                sends=(SongSendSpec("Reverb", level_db=-9.0, pre_fader=True),),
            ),
        ),
        document_path="C:/Mix/NoClips.song",
    )
    sess = SongSession.from_bytes(buf.to_bytes())
    sn = sess.find_channel("Snare")
    assert len(sn.sends) == 1 and sn.sends[0].destination_name == "Reverb" and sn.sends[0].pre_fader is True
    vca_uid = next(c.uid for c in sess.channels if c.kind == "AudioVCAChannel" and c.label == "Drums")
    assert sn.vca_parent_id == f"{vca_uid}/Output"
    assert "NoClips.song" in buf.read_text("Song/mediapool.xml")

    # Legacy audiomixer.xml lacking <Attributes x:id="channels"> works cleanly
    buf.write_text(
        "Devices/audiomixer.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<AudioMixer><ChannelGroup name="Outputs">'
        '<AudioOutputChannel name="Main" label="Main" gain="1"><UID x:id="uniqueID" uid="{M1}"/></AudioOutputChannel>'
        "</ChannelGroup></AudioMixer>\r\n",
    )
    add_audio_track(buf, SongTrackSpec(name="LegacyTrk", format="Mono"))
    assert SongSession.from_bytes(buf.to_bytes()).find_channel("LegacyTrk").output_name == "Main"


def test_clip_spec_validation_and_mediapool_registration_edge_cases() -> None:
    with pytest.raises(SongValidationError):
        SongClipSpec(name="x", file_path="C:/a.wav", fade_in_seconds=float("nan")).validate()
    with pytest.raises(SongValidationError):
        SongClipSpec(name="x", file_path="C:/a.wav", length_seconds=-1.0).validate()
    with pytest.raises(SongValidationError):
        SongClipSpec(name="x", file_path="").validate()

    # Non-finite "inf" XML attributes must not crash SongSession parsing
    raw = SongSessionBuilder(title="Inf Safe").add_audio_track("Kick", format="Mono").to_bytes()
    buf = SongBuffer.from_bytes(raw)
    buf.write_text("Song/song.xml", buf.read_text("Song/song.xml").replace('trackNumber="1"', 'trackNumber="inf"'))
    assert SongSession.from_bytes(buf.to_bytes()).find_track("Kick").track_number == 2

    # Legacy flat MediaPool, non-integer useCount, relative-path dedupe, and conflicting media_id
    buf.write_text(
        "Song/mediapool.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<MediaPool>'
        '<AudioClip mediaID="{C1}" useCount="1.0"><Url x:id="path" url="file:///Media/a&amp;b.wav"/></AudioClip>'
        "</MediaPool>\r\n",
    )
    rel_clip = SongClipSpec(name="a&b", file_path="Media/a&b.wav")
    mid1 = register_audio_media(buf, rel_clip)
    assert mid1 == "{C1}"
    assert SongSession.from_bytes(buf.to_bytes()).media[0].use_count == 2

    with pytest.raises(SongValidationError):
        register_audio_media(buf, SongClipSpec(name="other", file_path="C:/other.wav"), media_id="{C1}")

    mid2 = register_audio_media(buf, SongClipSpec(name="new", file_path="Media/new.wav"))
    assert mid2 != "{C1}" and len(SongSession.from_bytes(buf.to_bytes()).media) == 2


def test_xml_scanner_linear_time_on_unclosed_tags_atomicity_and_legacy_vca_attrs() -> None:
    from songlib.lowlevel import find_balanced_blocks

    # Linear-time completion (no ReDoS) on 60-attribute unclosed XML tag
    malformed = "<MediaTrack" + "".join(f'\n    attr{i}="value_{i}"' for i in range(60))
    t0 = time.perf_counter()
    assert find_balanced_blocks(malformed, "MediaTrack") == []
    assert time.perf_counter() - t0 < 0.25

    # Full atomicity: missing <List x:id="Tracks"> or unsafe explicit preset_path leaves buf clean
    raw = SongSessionBuilder(title="Atomic2").to_bytes()
    buf_no_tracks = SongBuffer.from_bytes(raw)
    buf_no_tracks.write_text("Song/song.xml", '<?xml version="1.0"?><Song/>')
    before_mp = buf_no_tracks.read_text("Song/mediapool.xml")
    with pytest.raises(SongNotFoundError):
        add_audio_track(
            buf_no_tracks,
            SongTrackSpec(name="K", clips=(SongClipSpec(name="k", file_path="C:/k.wav"),)),
        )
    assert buf_no_tracks.read_text("Song/mediapool.xml") == before_mp

    buf_evil = SongBuffer.from_bytes(raw)
    with pytest.raises(SongValidationError):
        add_audio_track(
            buf_evil,
            SongTrackSpec(
                name="K",
                clips=(SongClipSpec(name="k", file_path="C:/k.wav"),),
                channel=SongChannelSpec(
                    name="K",
                    inserts=(
                        SongInsertSpec(name="Ok", preset_bytes=b"1"),
                        SongInsertSpec(name="Evil", preset_path="../../evil.fxpreset", preset_bytes=b"2"),
                    ),
                ),
            ),
        )
    assert buf_evil.changed_entries == ()

    # Missing Song/mediapool.xml + document_path with clips=() auto-creates mediapool.xml cleanly
    buf_no_mp = SongBuffer.from_bytes(raw)
    buf_no_mp.remove_entry("Song/mediapool.xml")
    add_audio_track(buf_no_mp, SongTrackSpec(name="Clean"), document_path="C:/Mix/Auto.song")
    assert "Auto.song" in buf_no_mp.read_text("Song/mediapool.xml")

    # Empty <Attributes x:id="vca" friendlyName="..."/> element parses and prevents VCA pruning
    raw_vca = SongSessionBuilder(title="Legacy VCA").add_audio_track("Kick", format="Mono").add_vca("VCA Old").to_bytes()
    vbuf = SongBuffer.from_bytes(raw_vca)
    mx = vbuf.read_text("Devices/audiomixer.xml")
    k_fx = mx.index('<Attributes x:id="InputFX"', mx.index('label="Kick"'))
    vbuf.write_text(
        "Devices/audiomixer.xml",
        mx[:k_fx] + '<Attributes x:id="vca" friendlyName="VCA Old"/>' + mx[k_fx:],
    )
    assert SongSession.from_bytes(vbuf.to_bytes()).find_channel("Kick").vca_parent == "VCA Old"
    assert prune_unused_vcas(vbuf) == ()


def test_set_session_audio_format_updates_metainfo_and_song_xml_and_validates() -> None:
    raw = SongSessionBuilder(title="Format", sample_rate=48000, bit_depth=24).to_bytes()
    sess = SongSession.from_bytes(raw)
    with sess.edit() as ed:
        ed.set_session_audio_format(sample_rate=96000, bit_depth=32)
        b96 = ed.to_bytes()
    s96 = SongSession.from_bytes(b96)
    assert s96.info.sample_rate == 96000 and s96.info.bit_depth == 32
    assert 'recordResolution="32"' in SongBuffer.from_bytes(b96).read_text("Song/song.xml")

    with s96.edit() as ed:
        ed.set_session_audio_format(sample_rate=44100, bit_depth=24)
        b44 = ed.to_bytes()
    s44 = SongSession.from_bytes(b44)
    assert s44.info.sample_rate == 44100 and s44.info.bit_depth == 24
    assert "recordResolution" not in SongBuffer.from_bytes(b44).read_text("Song/song.xml")

    with pytest.raises(SongValidationError):
        with s44.edit() as ed:
            ed.set_session_audio_format(sample_rate=22050)
            ed.to_bytes()
