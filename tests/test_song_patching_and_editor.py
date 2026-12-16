"""Unit tests for surgical .song patching, SongSessionEditor, and diffing."""

from __future__ import annotations

from pathlib import Path

import pytest

from songlib import (
    SongClipSpec,
    SongEnvelopePoint,
    SongInsertSpec,
    SongMidiNote,
    SongSession,
    SongSessionBuilder,
    SongSessionEditor,
    SongValidationError,
    diff_song_entries,
    diff_songs,
    generate_missing_audio,
)
from songlib.lowlevel import build_vstpreset, dump_ubjson, gain_from_env
from songlib.patches import (
    SongBuffer,
    patch_json_preset_param,
    patch_xml_preset_attr,
    replace_vstpreset_chunk,
    write_offline_song,
)


def _sample_song_bytes() -> bytes:
    musicx = dump_ubjson({
        "timeFormat": 2,
        "events": [{"start": 0.12, "pitch": 60, "noteId": 1, "length": 1.0, "velocity": 0.8}],
        "envelopes": [],
    })
    vst = build_vstpreset("0123456789ABCDEF0123456789ABCDEF", [("Comp", b"orig")])
    json_preset = b'{"parameters": {"trim": {"value": 0.0}}}'
    xml_preset = b'<Preset><Attributes x:id="ParameterData" gain="1"/></Preset>'
    return (
        SongSessionBuilder(title="Original Song", sample_rate=48000, tempo_bpm=120.0)
        .add_audio_track(
            "Vocals",
            volume_db=0.0,
            pan=0.0,
            clips=(SongClipSpec(name="Vox", file_path="/old/project/Media/vox.wav"),),
            inserts=(
                SongInsertSpec(name="Mixtool", preset_path="Presets/Vox/Mixtool.xml", preset_bytes=xml_preset),
                SongInsertSpec(
                    name="ThirdParty",
                    class_id="{01234567-89AB-CDEF-0123-456789ABCDEF}",
                    preset_path="Presets/Vox/ThirdParty.vstpreset",
                    preset_bytes=vst,
                ),
            ),
        )
        .add_audio_track("Bass", volume_db=-2.0, pan=0.0)
        .add_extra_entry("Performances/Keys.musicx", musicx)
        .add_extra_entry("Presets/Vox/Stock.json", json_preset)
        .to_bytes()
    )


def test_editor_patches_mixer_pan_and_preserves_untouched_entries(tmp_path: Path) -> None:
    src = tmp_path / "src.song"
    dst = tmp_path / "dst.song"
    src.write_bytes(_sample_song_bytes())

    editor = SongSessionEditor.open(src)
    editor.channel("Vocals").set_volume_db(-6.0).set_pan(0.5).set_mute(True).set_insert_bypass("FX01", True)
    editor.set_metainfo("Document:Title", "Patched Song")
    editor.set_notes("Updated mix notes")
    editor.set_transport(position_seconds=8.0, loop_active=True)

    with pytest.raises(SongValidationError):
        editor.save(src)  # immutable-source guard

    res = editor.save(dst)
    assert "Devices/audiomixer.xml" in res.changed_entries
    assert "Song/song.xml" not in res.changed_entries  # untouched entry preserved

    # Verify entry-level diff shows Song/song.xml untouched
    entry_diffs = {ed.entry_name: ed.status for ed in diff_song_entries(src, dst)}
    assert "Song/song.xml" not in entry_diffs
    assert entry_diffs["Devices/audiomixer.xml"] == "modified"
    assert entry_diffs["notes.txt"] == "modified"

    # Verify semantic values after reload
    patched = SongSession.open(dst)
    assert patched.info.title == "Patched Song"
    assert patched.notes_text == "Updated mix notes"
    assert patched.info.transport is not None
    assert patched.info.transport.position_seconds == pytest.approx(8.0)
    assert patched.info.transport.loop_active is True

    vox = patched.find_channel("Vocals")
    assert vox.volume_db == pytest.approx(-6.0, abs=0.05)
    assert vox.pan == pytest.approx(0.5, abs=1e-4)  # BOTH pan attr and Panner/@panX1 updated
    assert vox.muted is True
    assert vox.inserts[0].bypassed is True
    assert patched.find_channel("Bass").volume_db == pytest.approx(-2.0, abs=0.05)

    # Verify semantic diff
    sem_diff = diff_songs(src, dst)
    assert "title" in sem_diff.info_changes
    assert "Vocals" in sem_diff.channel_changes
    assert "Bass" not in sem_diff.channel_changes


def test_midi_envelopes_presets_and_relink_patching(tmp_path: Path) -> None:
    raw = _sample_song_bytes()
    buf = SongBuffer.from_bytes(raw)
    replace_vstpreset_chunk(buf, "Presets/Vox/ThirdParty.vstpreset", chunk_id="Comp", new_data=b"patched-state")
    patch_json_preset_param(buf, "Presets/Vox/Stock.json", param_path="trim", value=-3.5)
    patch_xml_preset_attr(buf, "Presets/Vox/Mixtool.xml", attr_name="gain", value="0.25")

    src = tmp_path / "preset_src.song"
    dst = tmp_path / "preset_dst.song"
    buf.save(src)

    write_offline_song(
        src,
        dst,
        lambda b: (
            b.add_notes("Performances/Keys.musicx", (SongMidiNote(2.0, 67, 2, 0.5, 0.6),))
            .transpose_notes("Performances/Keys.musicx", 12)
            .quantize_notes("Performances/Keys.musicx", grid_beats=0.25)
            .scale_velocity("Performances/Keys.musicx", 0.5)
            .set_cc_envelope(
                "Performances/Keys.musicx",
                cc_number=64,
                points=(SongEnvelopePoint(1.0, 0.0), SongEnvelopePoint(0.0, 4.0)),
            )
            .set_volume_automation_db("Envelopes/Vocals/Volume.envelopex", ((None, 0.0), (8.0, -6.0)))
            .relink_prefix(old_prefix="/old/project", new_prefix="/new/studio")
        ),
    )

    sess = SongSession.open(dst)
    perf = sess.performances["Performances/Keys.musicx"]
    assert [n.pitch for n in perf.notes] == [72, 79]
    assert perf.notes[0].start == pytest.approx(0.0)
    assert perf.notes[0].velocity == pytest.approx(0.4)
    assert perf.controller_envelopes[0].identity == "Control/64"

    lane = sess.automation[0]
    assert gain_from_env(lane.points[1].value) == pytest.approx(0.501187, rel=1e-3)
    assert sess.media[0].file_path == "/new/studio/Media/vox.wav"
    assert sess.find_channel("Vocals").inserts[0].parameters["gain"] == 0.25

    # Generate placeholder WAVs for missing clips
    created = generate_missing_audio(sess, tmp_path / "generated", mode="silence")
    assert len(created) == 1
    assert created[0].is_file()
