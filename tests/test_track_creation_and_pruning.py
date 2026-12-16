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
from songlib.patches import add_audio_track, add_folder, rename_track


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
