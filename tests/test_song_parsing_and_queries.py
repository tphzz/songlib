"""Unit tests for .song parsing, timeline math, queries, relink, health, and zero-donor synthesis."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

import pytest

from songlib import (
    SongClipSpec,
    SongInsertSpec,
    SongSendSpec,
    SongSession,
    SongSessionBuilder,
    check_song_archive,
    create_blank_song_bytes,
)
from songlib.lowlevel import build_vstpreset, dump_ubjson, env_from_db, write_placeholder_wav

_RICH_SONG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Song name="Rich Test" sampleRate="48000" bitDepth="24" panLaw="-3">
  <List x:id="TempoMap">
    <TempoMapSegment start="0" tempo="0.5" curveType="0"/>
    <TempoMapSegment start="4" tempo="0.5" curveType="1"/>
    <TempoMapSegment start="8" tempo="0.25" curveType="0"/>
  </List>
  <List x:id="TimeSignatureMap">
    <TimeSignatureMapSegment start="0" numerator="4" denominator="4"/>
    <TimeSignatureMapSegment start="8" numerator="3" denominator="4"/>
  </List>
  <List x:id="Tracks">
    <FolderTrack name="Drums" trackNumber="1" color="#ffaa2233">
      <List x:id="Tracks">
        <MediaTrack name="Kick" mediaType="Audio" trackNumber="2" trackID="T2">
          <UID x:id="channelID" uid="{CH-KICK}"/>
          <TrackFormat x:id="trackFormat" type="Mono"/>
          <List x:id="Layers" activeLayer="1">
            <Layer id="0" layerName="Take 1">
              <List x:id="Events">
                <AudioEvent name="Kick Take 1" start="0" length="4" clipID="M1"/>
              </List>
            </Layer>
            <Layer id="1" layerName="Take 2">
              <List x:id="Events">
                <AudioEvent name="Kick Comp" start="0" length="8" clipID="M1"/>
              </List>
            </Layer>
          </List>
        </MediaTrack>
      </List>
    </FolderTrack>
    <MediaTrack name="Synth" mediaType="Music" trackNumber="3" trackID="T3">
      <UID x:id="channelID" uid="{CH-SYNTH}"/>
      <List x:id="Events">
        <MusicPart name="Lead" start="0" length="4" clipID="M2"/>
      </List>
    </MediaTrack>
    <MarkerTrack name="Markers">
      <List x:id="Events">
        <MarkerEvent name="Verse" start="0" type="0"/>
        <MarkerEvent name="Chorus" start="8" type="0"/>
      </List>
    </MarkerTrack>
    <ArrangerTrack name="Arranger">
      <List x:id="Events">
        <ArrangerEvent name="Intro" start="0" length="8"/>
      </List>
    </ArrangerTrack>
  </List>
</Song>
"""

_RICH_MIXER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AudioMixer>
  <ChannelGroup name="Audio">
    <AudioTrackChannel name="Kick" label="Kick" gain="0.5" pan="0.5" mute="0" solo="0" color="#ff2288cc">
      <UID x:id="uniqueID" uid="{CH-KICK}"/>
      <SpeakerType x:id="speakerType" type="Mono"/>
      <Attributes x:id="Panner" panX1="1"/>
      <Attributes x:id="Automation" mode="1"/>
      <Connection x:id="destination" friendlyName="Drum Bus" objectID="{CH-DBUS}"/>
      <Attributes x:id="Inserts">
        <Attributes name="FX01" bypass="0">
          <Attributes x:id="deviceData" name="Mixtool"/>
          <String x:id="presetPath" text="Presets/Kick/Mixtool.xml"/>
        </Attributes>
        <Attributes name="FX02" bypass="1">
          <Attributes x:id="deviceData" name="Pro-Q 4"/>
          <Attributes x:id="ghostData"><Attributes x:id="classInfo" name="Pro-Q 4" classID="{AABBCCDD}"/></Attributes>
          <String x:id="presetPath" text="Presets/Kick/ProQ4.vstpreset"/>
        </Attributes>
      </Attributes>
      <Attributes x:id="Sends">
        <Attributes name="Send01" level="0.25" preFader="1" bypass="0">
          <Connection x:id="destination" friendlyName="Reverb" objectID="{CH-FX}"/>
        </Attributes>
      </Attributes>
    </AudioTrackChannel>
    <AudioSynthChannel name="Synth" label="Synth" gain="1" pan="0">
      <UID x:id="uniqueID" uid="{CH-SYNTH}"/>
      <Connection x:id="destination" friendlyName="Main" objectID="{CH-MAIN}"/>
    </AudioSynthChannel>
  </ChannelGroup>
  <ChannelGroup name="Buses">
    <BusChannel name="Drum Bus" label="Drum Bus" gain="1" pan="0.5">
      <UID x:id="uniqueID" uid="{CH-DBUS}"/>
      <Connection x:id="destination" friendlyName="Main" objectID="{CH-MAIN}"/>
    </BusChannel>
    <FXChannel name="Reverb" label="Reverb" gain="1" pan="0.5">
      <UID x:id="uniqueID" uid="{CH-FX}"/>
      <Connection x:id="destination" friendlyName="Main" objectID="{CH-MAIN}"/>
    </FXChannel>
  </ChannelGroup>
  <ChannelGroup name="Outputs">
    <AudioOutputChannel name="Main" label="Main" gain="1" pan="0.5">
      <UID x:id="uniqueID" uid="{CH-MAIN}"/>
    </AudioOutputChannel>
  </ChannelGroup>
</AudioMixer>
"""


def _build_rich_song_bytes(audio_path: Path) -> bytes:
    vst_blob = build_vstpreset("AABBCCDD00112233AABBCCDD00112233", [("Comp", b"state123")])
    mixtool_xml = b'<Preset><Attributes x:id="ParameterData" gain="0.5" invertLeft="0"/></Preset>'
    musicx_raw = dump_ubjson({
        "timeFormat": 2,
        "events": [
            {"start": 0.0, "pitch": 60, "noteId": 1, "length": 1.0, "velocity": 0.9},
            {"start": 2.0, "pitch": 64, "noteId": 2, "length": 1.0, "velocity": 0.75},
        ],
        "envelopes": [
            {"identity": "Control/1", "title": "Mod Wheel", "events": [{"value": 0.0}, {"start": 2.0, "value": 0.8}]}
        ],
    })
    envelopex_raw = dump_ubjson({
        "bipolar": False,
        "events": [{"value": env_from_db(0.0)}, {"start": 4.0, "value": env_from_db(-6.0)}],
    })
    mediapool_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<MediaPool>\n'
        f'  <AudioClip mediaID="M1" useCount="1"><Url x:id="path" url="file:///{audio_path.as_posix()}"/>'
        '<AudioFormat x:id="format" sampleRate="48000" bitDepth="24" numChannels="1" frameCount="48000"/></AudioClip>\n'
        '  <MusicClip mediaID="M2" useCount="1"><Url x:id="dataPath" url="media:///Performances/Lead.musicx"/></MusicClip>\n'
        "</MediaPool>\n"
    )
    metainfo_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<MetaInformation>\n'
        '  <Attribute id="Document:Generator" value="Fender Studio Pro 8.0.0"/>\n'
        '  <Attribute id="Media:Title" value="Rich Test"/>\n'
        '  <Attribute id="Media:SampleRate" value="48000"/>\n'
        '  <Attribute id="Media:BitDepth" value="24"/>\n'
        "</MetaInformation>\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metainfo.xml", metainfo_xml)
        zf.writestr("Song/song.xml", _RICH_SONG_XML)
        zf.writestr("Song/mediapool.xml", mediapool_xml)
        zf.writestr("Devices/audiomixer.xml", _RICH_MIXER_XML)
        zf.writestr("Devices/transportdevice.xml", '<TransportDevice position="12.5" loopStart="4" loopEnd="16" loopActive="1"/>')
        zf.writestr("notes.txt", "Session mix notes")
        zf.writestr("Performances/Lead.musicx", musicx_raw)
        zf.writestr("Envelopes/Kick/Volume.envelopex", envelopex_raw)
        zf.writestr("Presets/Kick/Mixtool.xml", mixtool_xml)
        zf.writestr("Presets/Kick/ProQ4.vstpreset", vst_blob)
    return buf.getvalue()


def test_parse_rich_song_features_and_queries(tmp_path: Path) -> None:
    wav_path = tmp_path / "Media" / "kick.wav"
    write_placeholder_wav(wav_path, sample_rate=48000, channels=1, bit_depth=24, frames=48000)
    song_path = tmp_path / "rich.song"
    song_path.write_bytes(_build_rich_song_bytes(wav_path))

    assert check_song_archive(song_path).is_valid
    sess = SongSession.open(song_path)
    assert sess.info.title == "Rich Test"
    assert sess.info.generator == "Fender Studio Pro 8.0.0"
    assert sess.info.sample_rate == 48000
    assert sess.info.transport is not None and sess.info.transport.loop_active is True
    assert sess.notes_text == "Session mix notes"

    assert sess.timeline.beats_to_seconds(4.0) == pytest.approx(2.0)
    assert sess.timeline.beats_to_seconds(8.0) == pytest.approx(3.5)
    assert sess.timeline.seconds_to_beats(3.5) == pytest.approx(8.0, abs=1e-3)
    assert sess.timeline.beats_to_bar_beat(11.0) == (4, 1.0)

    kick_trk = sess.find_track("Kick")
    assert kick_trk.parent_folder == "Drums"
    assert len(kick_trk.layers) == 2
    assert kick_trk.events[0].name == "Kick Comp"
    assert kick_trk.events[0].file_path == wav_path.as_posix()

    synth_trk = sess.find_track("Synth")
    assert len(synth_trk.events[0].notes) == 2
    assert synth_trk.events[0].notes[0].pitch == 60

    kick_ch = sess.resolve_track_channel(kick_trk)
    assert kick_ch is not None
    assert kick_ch.pan == -1.0  # Panner panX1="1" wins over tag pan="0.5"
    assert kick_ch.automation_mode == "read"
    assert len(kick_ch.inserts) == 2
    assert kick_ch.inserts[0].plugin_format == "Stock"
    assert kick_ch.inserts[0].parameters["gain"] == 0.5
    assert kick_ch.inserts[1].plugin_format == "VST3"
    assert kick_ch.inserts[1].bypassed is True
    assert kick_ch.sends[0].destination_name == "Reverb"
    assert kick_ch.sends[0].pre_fader is True

    assert len(sess.automation) == 1
    assert sess.summarize_plugins()["total_instances"] == 2
    assert sess.summarize_arrangement().total_notes == 2
    assert sess.relink_check().missing_count == 0
    assert sess.health_report().track_count == len(sess.tracks)


def test_zero_donor_blank_and_builder_round_trip(tmp_path: Path) -> None:
    blank_bytes = create_blank_song_bytes(title="Blank Zero Donor", sample_rate=96000, bit_depth=24, tempo_bpm=128.0)
    blank = SongSession.from_bytes(blank_bytes)
    assert blank.info.title == "Blank Zero Donor"
    assert blank.info.sample_rate == 96000
    assert blank.info.tempo_bpm == pytest.approx(128.0)
    assert blank.channels[0].kind == "AudioOutputChannel"

    built_path = tmp_path / "built.song"
    (
        SongSessionBuilder(title="Mix Session", sample_rate=48000, tempo_bpm=110.0)
        .set_artist("Engineer")
        .set_notes("Prepared by songlib")
        .add_folder("Drums")
        .add_bus("Drum Bus", volume_db=-2.0)
        .add_audio_track(
            "Kick",
            format="Mono",
            volume_db=-3.0,
            pan=-0.25,
            output_name="Drum Bus",
            parent_folder="Drums",
            clips=(SongClipSpec(name="Kick", file_path="/audio/kick.wav", length_beats=16.0),),
            inserts=(SongInsertSpec(name="Mixtool"),),
            sends=(SongSendSpec(destination_name="Drum Bus", level_db=-6.0),),
        )
        .add_marker("Intro", start_beat=0.0)
        .save(built_path)
    )
    sess = SongSession.open(built_path)
    assert sess.info.title == "Mix Session"
    assert sess.info.artist == "Engineer"
    assert sess.find_track("Kick").parent_folder == "Drums"
    ch = sess.find_channel("Kick")
    assert ch.volume_db == pytest.approx(-3.0, abs=0.05)
    assert ch.pan == pytest.approx(-0.25, abs=1e-4)
    assert ch.output_name == "Drum Bus"
    assert [m.name for m in sess.markers] == ["Start", "Intro", "End"]
    assert [m.marker_type for m in sess.markers] == ["2", "0", "3"]
