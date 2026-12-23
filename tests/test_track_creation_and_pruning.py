"""Focused behavioral unit tests for surgical track/folder creation, renaming, and atomicity."""

from __future__ import annotations

import pytest

from songlib import (
    SongBuffer,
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
from songlib.patches import (
    add_audio_track,
    add_folder,
    prune_empty_folders,
    prune_empty_folders_and_orphans,
    prune_orphan_buses,
    rename_track,
)


def _make_base_template_bytes() -> bytes:
    console_xml = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<MixerConsole>\r\n'
        '\t<Attributes x:id="channelSettings" version="1">\r\n'
        '\t\t<Section path="00000000000000000000000000000001"><Attributes visible="1" expanded="0" order="4"/></Section>\r\n'
        '\t</Attributes>\r\n'
        '\t<Attributes x:id="channelBanks" remoteEdit="0">\r\n'
        '\t\t<ChannelShowHidePreset x:id="ScreenBank" name="" version="1">\r\n'
        '\t\t\t<List x:id="visible"/>\r\n'
        '\t\t</ChannelShowHidePreset>\r\n'
        '\t\t<ChannelShowHidePreset x:id="RemoteBank" name="" version="1">\r\n'
        '\t\t\t<List x:id="visible">\r\n'
        '\t\t\t\t<UID uid="{00000000-0000-0000-0000-000000000001}"/>\r\n'
        '\t\t\t</List>\r\n'
        '\t\t</ChannelShowHidePreset>\r\n'
        '\t</Attributes>\r\n'
        '</MixerConsole>\r\n'
    ).encode("utf-8")
    return (
        SongSessionBuilder(title="Creation Base", sample_rate=48000, bit_depth=24, tempo_bpm=120.0)
        .add_bus_folder("Drums", color="#ff2a2a")
        .add_bus("Reverb", kind="FXChannel", output_name="Main")
        .add_vca("VCA Drums")
        .add_extra_entry("Devices/mixerconsole.xml", console_xml)
        .to_bytes()
    )


def test_add_plain_and_bus_folders_nesting_collapse_and_console_order() -> None:
    sess = SongSession.from_bytes(_make_base_template_bytes())
    with sess.edit() as ed:
        ed.add_folder("Overheads", parent_folder="Drums", color="#2a72ff", expanded=False)
        ed.add_bus_folder(
            "Vocals",
            volume_db=-1.5,
            pan=0.0,
            output_name="Main",
            color="#2aff2a",
            expanded=True,
            sends=(SongSendSpec(destination_name="Reverb", level_db=-9.0),),
        )
        patched_bytes = ed.to_bytes()

    patched = SongSession.from_bytes(patched_bytes)
    oh = patched.find_track("Overheads")
    assert oh.tag == "FolderTrack"
    assert oh.parent_folder == "Drums"
    assert oh.expanded is False
    assert oh.color == "#2a72ff"
    assert oh.channel_id is None

    vox_trk = patched.find_track("Vocals")
    vox_ch = patched.find_channel("Vocals")
    assert vox_trk.channel_id == vox_ch.uid
    assert vox_ch.kind == "AudioGroupChannel"
    assert vox_ch.volume_db == pytest.approx(-1.5, abs=1e-2)
    assert len(vox_ch.sends) == 1 and vox_ch.sends[0].destination_name == "Reverb"

    mc_txt = SongBuffer.from_bytes(patched_bytes).read_text("Devices/mixerconsole.xml")
    assert 'order="5"' in mc_txt
    assert vox_ch.uid is not None and mc_txt.count(vox_ch.uid) >= 2  # ScreenBank + RemoteBank


def test_add_audio_track_output_inheritance_unassigned_and_channel_group_creation() -> None:
    base_bytes = _make_base_template_bytes()
    # Base template has no AudioTrack ChannelGroup yet, so adding audio tracks must create it before AudioOutput
    sess = SongSession.from_bytes(base_bytes)
    with sess.edit() as ed:
        ed.add_audio_track("Kick", format="Mono", parent_folder="Drums", vca_parent="VCA Drums")
        ed.add_audio_track("Direct", format="Stereo", parent_folder="Drums", output_name="Main")
        ed.add_audio_track("Unrouted", format="Mono", output_name="")
        patched_bytes = ed.to_bytes()

    patched = SongSession.from_bytes(patched_bytes)
    assert patched.find_channel("Kick").output_name == "Drums"
    assert patched.find_channel("Kick").vca_parent == "VCA Drums"
    assert patched.find_channel("Direct").output_name == "Main"
    assert patched.find_channel("Unrouted").output_name is None

    mx = SongBuffer.from_bytes(patched_bytes).read_text("Devices/audiomixer.xml")
    assert mx.index('name="AudioTrack"') < mx.index('name="AudioOutput"')


def test_add_audio_track_and_folder_error_paths_preserve_buffer_atomicity() -> None:
    buf = SongBuffer.from_bytes(_make_base_template_bytes())
    before_song = buf.read_text("Song/song.xml")
    before_mixer = buf.read_text("Devices/audiomixer.xml")
    before_entries = buf.list_entries()

    with pytest.raises(SongNotFoundError, match="Parent FolderTrack not found"):
        add_audio_track(buf, SongTrackSpec(name="Snare", parent_folder="NonExistent"))

    with pytest.raises(SongNotFoundError, match="Output destination channel not found"):
        add_audio_track(buf, SongTrackSpec(name="Snare"), output_name="MissingBus")

    bad_vca_spec = SongTrackSpec(
        name="Snare",
        channel=SongChannelSpec(
            name="Snare",
            vca_parent="MissingVCA",
            inserts=(SongInsertSpec(name="TestFX", class_id="{11111111-1111-1111-1111-111111111111}", preset_bytes=b"abc"),),
        ),
    )
    with pytest.raises(SongNotFoundError, match="VCA parent channel not found"):
        add_audio_track(buf, bad_vca_spec)

    bad_clip_spec = SongTrackSpec(
        name="Snare",
        clips=(SongClipSpec(name="bad", file_path="C:/bad.wav", sample_rate=0),),
    )
    with pytest.raises(SongValidationError):
        add_audio_track(buf, bad_clip_spec)

    # Buffer must remain completely untouched after every failed operation
    assert buf.read_text("Song/song.xml") == before_song
    assert buf.read_text("Devices/audiomixer.xml") == before_mixer
    assert buf.list_entries() == before_entries


def test_add_audio_track_supports_legacy_nested_folder_tracks_list() -> None:
    buf = SongBuffer.from_bytes(_make_base_template_bytes())
    song_xml = buf.read_text("Song/song.xml")
    # Inject a Studio One legacy FolderTrack with self-closing nested <List x:id="Tracks"/>
    legacy_folder = (
        '\t\t\t<FolderTrack version="1" name="LegacyFolder">\r\n'
        '\t\t\t\t<List x:id="Tracks"/>\r\n'
        '\t\t\t</FolderTrack>\r\n'
    )
    idx = song_xml.index("</FolderTrack>") + len("</FolderTrack>\r\n")
    buf.write_text("Song/song.xml", song_xml[:idx] + legacy_folder + song_xml[idx:])

    add_audio_track(buf, SongTrackSpec(name="NestedOne", format="Mono", parent_folder="LegacyFolder"))
    add_audio_track(buf, SongTrackSpec(name="NestedTwo", format="Mono", parent_folder="LegacyFolder"))

    sess = SongSession.from_bytes(buf.to_bytes())
    assert sess.find_track("NestedOne").parent_folder == "LegacyFolder"
    assert sess.find_track("NestedTwo").parent_folder == "LegacyFolder"


def test_rename_track_syncs_channel_and_connections_and_validates_inputs() -> None:
    base_bytes = _make_base_template_bytes()
    buf = SongBuffer.from_bytes(base_bytes)
    add_audio_track(buf, SongTrackSpec(name="Kick", format="Mono", parent_folder="Drums"))

    with pytest.raises(SongValidationError, match="cannot be empty"):
        rename_track(buf, "Drums", "   ")
    with pytest.raises(SongNotFoundError, match="Track not found"):
        rename_track(buf, "NoSuchTrack", "NewName")

    # Rename track only (keep mixer channel untouched)
    count = rename_track(buf, "Kick", "Kick In", rename_channel=False)
    assert count == 1
    s1 = SongSession.from_bytes(buf.to_bytes())
    assert s1.find_track("Kick In").name == "Kick In"
    assert s1.find_channel("Kick").label == "Kick"

    # Rename bus folder and verify linked channel + downstream Connection friendlyName update
    count2 = rename_track(buf, "Drums", "Drum Submix", rename_channel=True)
    assert count2 == 1
    s2 = SongSession.from_bytes(buf.to_bytes())
    assert s2.find_track("Drum Submix").name == "Drum Submix"
    assert s2.find_channel("Drum Submix").label == "Drum Submix"
    assert s2.find_channel("Kick").output_name == "Drum Submix"

    # Verify add_folder with bus_channel rejects missing Devices/audiomixer.xml cleanly
    no_mixer_buf = SongBuffer.from_bytes(base_bytes)
    no_mixer_buf.remove_entry("Devices/audiomixer.xml")
    with pytest.raises(SongNotFoundError, match="Devices/audiomixer.xml"):
        add_folder(no_mixer_buf, "Orphan", bus_channel=SongChannelSpec(name="Orphan", kind="AudioGroupChannel"))


def _build_cascade_mix_template_bytes() -> bytes:
    """Build a multi-tier mix template (folders -> c* buses -> stem -> parallel -> FX -> Main)."""
    return (
        SongSessionBuilder(title="Cascade Mix", sample_rate=48000, bit_depth=24, tempo_bpm=120.0)
        .add_vca("KIK-VCA")
        .add_vca("SNR-VCA")
        .add_bus("ALLDRM", kind="AudioGroupChannel", output_name="Main")
        .add_bus("ALLMUS", kind="AudioGroupChannel", output_name="Main")
        .add_bus("RYT-PA", kind="AudioGroupChannel", output_name="Main")
        .add_bus("RV-CLS", kind="AudioEffectChannel", output_name="Main")
        .add_bus(
            "cKIK",
            kind="AudioGroupChannel",
            output_name="ALLDRM",
            vca_parent="KIK-VCA",
            sends=(
                SongSendSpec(destination_name="RYT-PA", level_db=0.0),
                SongSendSpec(destination_name="RV-CLS", level_db=-99.0),
            ),
        )
        .add_bus(
            "cSNR",
            kind="AudioGroupChannel",
            output_name="ALLDRM",
            vca_parent="SNR-VCA",
            sends=(SongSendSpec(destination_name="RYT-PA", level_db=0.0),),
        )
        .add_bus("cEGT", kind="AudioGroupChannel", output_name="ALLMUS")
        .add_bus("UnusedUtil", kind="AudioGroupChannel", output_name="Main")
        .add_bus_folder("KIK", output_name="cKIK")
        .add_bus_folder("SNR", output_name="cSNR")
        .add_bus_folder("RIM", output_name="cSNR")
        .add_bus_folder("EGT", output_name="cEGT")
        .add_audio_track("Kick_01", format="Mono", parent_folder="KIK", output_name="KIK")
        .to_bytes()
    )


def test_prune_empty_folders_cascades_orphaned_downstream_group_buses_and_preserves_fx_and_active() -> None:
    raw = _build_cascade_mix_template_bytes()
    buf = SongBuffer.from_bytes(raw)
    initial = SongSession.from_bytes(raw)
    csnr_uid = initial.find_channel("cSNR").uid
    snr_uid = initial.find_channel("SNR").uid
    kik_uid = initial.find_channel("KIK").uid
    buf.write_text(
        "notepad.xml",
        (
            f'<Notepad><NotepadItem id="{snr_uid.lower()}" text="snr"/>'
            f'<NotepadItem id="{csnr_uid.lower()}" text="csnr"/>'
            f'<NotepadItem id="{kik_uid}" text="kik"/></Notepad>'
        ),
    )
    csnr_hex = csnr_uid.strip("{}").replace("-", "").upper()
    buf.write_text(
        "Devices/mixerconsole.xml",
        (
            f'<MixerConsole><Section path="{csnr_hex}"/>'
            f'<UID uid="{csnr_uid.lower()}"/><UID uid="{kik_uid}"/></MixerConsole>'
        ),
    )

    res = prune_empty_folders_and_orphans(buf, prune_unused_buses=True, prune_unused_vcas=True)
    assert set(res.folders_removed) == {"SNR", "RIM", "EGT"}
    assert set(res.buses_removed) == {"SNR", "RIM", "EGT", "cSNR", "cEGT", "ALLMUS"}
    assert set(res.vcas_removed) == {"SNR-VCA"}

    parsed = SongSession.from_bytes(buf.to_bytes())
    remaining = {c.label for c in parsed.channels}
    assert {"Kick_01", "KIK", "cKIK", "KIK-VCA", "ALLDRM", "RYT-PA", "RV-CLS", "UnusedUtil", "Main"} <= remaining
    assert remaining.isdisjoint({"SNR", "RIM", "EGT", "cSNR", "cEGT", "ALLMUS", "SNR-VCA"})
    np_after = buf.read_text("notepad.xml")
    assert csnr_uid.lower() not in np_after and snr_uid.lower() not in np_after and kik_uid in np_after
    mc_after = buf.read_text("Devices/mixerconsole.xml")
    assert csnr_hex not in mc_after and csnr_uid.lower() not in mc_after and kik_uid in mc_after


def test_prune_empty_folders_can_disable_downstream_cascade_and_reports_bus_summary() -> None:
    raw = _build_cascade_mix_template_bytes()
    direct_buf = SongBuffer.from_bytes(raw)
    assert set(prune_empty_folders(direct_buf, prune_unused_folder_buses=True, prune_orphan_downstream_buses=False)) == {
        "SNR", "RIM", "EGT",
    }

    sess = SongSession.from_bytes(raw)
    with sess.edit() as ed:
        ed.prune_empty_folders(prune_unused_folder_buses=True, prune_orphan_downstream_buses=False)
        result = ed.to_result(verify=True)

    assert result.summary["folders_pruned"] == 3
    assert result.summary["buses_pruned"] == 3
    remaining = {c.label for c in SongSession.from_bytes(result.output_bytes).channels}
    assert remaining.isdisjoint({"SNR", "RIM", "EGT"})
    assert {"cSNR", "cEGT", "ALLMUS"} <= remaining


def test_prune_orphan_buses_standalone_and_editor_removes_unreferenced_group_buses() -> None:
    raw = _build_cascade_mix_template_bytes()
    sess = SongSession.from_bytes(raw)
    with sess.edit() as ed:
        ed.prune_empty_folders(prune_unused_folder_buses=False, prune_orphan_downstream_buses=False)
        ed.prune_orphan_buses()
        result = ed.to_result(verify=True)

    assert result.summary["folders_pruned"] == 3
    assert result.summary["buses_pruned"] == 7
    remaining = {c.label for c in SongSession.from_bytes(result.output_bytes).channels}
    assert {"Kick_01", "KIK", "cKIK", "ALLDRM", "RYT-PA", "RV-CLS", "Main"} <= remaining
    assert remaining.isdisjoint({"SNR", "RIM", "EGT", "cSNR", "cEGT", "ALLMUS", "UnusedUtil"})


def test_editor_prune_orphans_reports_folder_bus_and_vca_counts_and_surviving_folder_bus_protection() -> None:
    raw = (
        SongSessionBuilder(title="Surviving Folder Protection")
        .add_bus_folder("EmptyRoute", output_name="Main")
        .add_bus_folder("KeptFolder", output_name="Main")
        .add_audio_track("DirectTrack", format="Mono", parent_folder="KeptFolder", output_name="Main")
        .add_vca("OrphanVCA")
        .to_bytes()
    )
    sess = SongSession.from_bytes(raw)
    with sess.edit() as ed:
        ed.prune_orphans(prune_unused_buses=True, prune_unused_vcas=True)
        result = ed.to_result(verify=True)

    assert result.summary["folders_pruned"] == 1
    assert result.summary["buses_pruned"] == 1
    assert result.summary["vcas_pruned"] == 1
    parsed = SongSession.from_bytes(result.output_bytes)
    remaining = {c.label for c in parsed.channels}
    assert "KeptFolder" in remaining
    assert "EmptyRoute" not in remaining
    assert "OrphanVCA" not in remaining


def test_prune_orphan_buses_avoids_friendly_name_collision_and_handles_duplicate_folder_names() -> None:
    # 1. Empty folder bus sending to FX "Verb" must NOT delete unrelated AudioGroupChannel "Verb"
    raw_fx = (
        SongSessionBuilder(title="FriendlyName FX Guard")
        .add_bus("Verb", kind="AudioGroupChannel", output_name="Main")
        .add_bus("Verb", kind="AudioEffectChannel", output_name="Main")
        .add_bus_folder(
            "EmptyVox",
            output_name="Main",
            sends=(SongSendSpec(destination_name="Verb", level_db=0.0),),
        )
        .add_audio_track("Keep", format="Mono", output_name="Main")
        .to_bytes()
    )
    sess_fx = SongSession.from_bytes(raw_fx)
    fx_verb = next(c for c in sess_fx.channels if c.label == "Verb" and c.kind == "AudioEffectChannel")
    empty_vox = sess_fx.find_channel("EmptyVox")
    assert empty_vox.sends[0].destination_id.startswith(fx_verb.uid)

    buf_fx = SongBuffer.from_bytes(raw_fx)
    res_fx = prune_empty_folders_and_orphans(buf_fx, prune_unused_buses=True, prune_unused_vcas=False)
    assert res_fx.buses_removed == ("EmptyVox",)
    verb_channels = [c for c in SongSession.from_bytes(buf_fx.to_bytes()).channels if c.label == "Verb"]
    assert {c.kind for c in verb_channels} == {"AudioEffectChannel", "AudioGroupChannel"}

    # 2. Duplicate-named bus folders: empty twin's bus is pruned while active twin survives
    raw_dup = (
        SongSessionBuilder(title="Duplicate Bus Names")
        .add_bus_folder("Drums", output_name="Main")
        .add_bus_folder("Drums", output_name="Main")
        .add_audio_track("Kick", format="Mono", parent_folder="Drums", output_name="Drums")
        .to_bytes()
    )
    buf_dup = SongBuffer.from_bytes(raw_dup)
    res_dup = prune_empty_folders_and_orphans(buf_dup, prune_unused_buses=True, prune_unused_vcas=False)
    assert res_dup.folders_removed == ("Drums",)
    assert res_dup.buses_removed == ("Drums",)
    remaining_groups = [
        c for c in SongSession.from_bytes(buf_dup.to_bytes()).channels if c.kind == "AudioGroupChannel"
    ]
    assert len(remaining_groups) == 1 and remaining_groups[0].label == "Drums"


def test_prune_orphan_buses_handles_mixed_case_uids_external_feeders_and_duplicate_uidless_buses() -> None:
    # 1. Mixed-case UID in Song/song.xml protects surviving folder bus; lowercase candidate_bus_uids matches
    raw = (
        SongSessionBuilder(title="Case & External Feeder")
        .add_bus("Downstream", kind="AudioGroupChannel", output_name="Main")
        .add_bus_folder("KeptBus", output_name="Main")
        .add_bus_folder("ExternallyFed", output_name="Downstream")
        .add_audio_track("KeepTrack", format="Mono", parent_folder="KeptBus", output_name="ExternallyFed")
        .to_bytes()
    )
    buf = SongBuffer.from_bytes(raw)
    kept_uid = SongSession.from_bytes(raw).find_channel("KeptBus").uid
    buf.write_text("Song/song.xml", buf.read_text("Song/song.xml").replace(kept_uid, kept_uid.lower()))

    res = prune_empty_folders_and_orphans(buf, prune_unused_buses=True, prune_unused_vcas=False)
    # ExternallyFed folder is empty and removed, but its bus is fed by KeepTrack -> bus & Downstream survive!
    assert res.folders_removed == ("ExternallyFed",)
    assert res.buses_removed == ()
    assert prune_orphan_buses(buf, candidate_bus_uids={kept_uid.lower()}) == ()
    assert {"KeptBus", "ExternallyFed", "Downstream"} <= {c.label for c in SongSession.from_bytes(buf.to_bytes()).channels}

    # 2. Duplicate UID-less BusChannels are both pruned in one pass
    buf2 = SongBuffer.from_bytes(SongSessionBuilder(title="UIDless").add_audio_track("A").to_bytes())
    mx = buf2.read_text("Devices/audiomixer.xml")
    buf2.write_text(
        "Devices/audiomixer.xml",
        mx.replace(
            "</AudioMixer>",
            '  <BusChannel name="Sub" label="Sub"/>\n  <BusChannel name="Sub" label="Sub"/>\n</AudioMixer>',
        ),
    )
    dropped = prune_orphan_buses(buf2)
    assert dropped == ("Sub", "Sub")
    assert 'label="Sub"' not in buf2.read_text("Devices/audiomixer.xml")
