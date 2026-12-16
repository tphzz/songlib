# songlib

Pure-Python, zero-dependency library and CLI for reading, analyzing, patching, graphing, and synthesizing **Fender Studio Pro / Studio One `.song`** project files.

## Features

- **Zero third-party dependencies** (`requires-python >= 3.11`, pure stdlib): installs cleanly anywhere and runs in-memory on servers or client-side in **Pyodide (WebAssembly)**.
- **Complete `.song` inspection (`SongSession`):** Metadata (`metainfo.xml`), timeline (tempo, time signature, key signature, transport, markers, arranger sections, chord track), tracks & take layers (`Song/song.xml`), media pool (`Song/mediapool.xml`), mixer console (`Devices/audiomixer.xml` — channels, gain, pan + `Panner/@panX1`, mute, solo, automation modes, routing destinations, sends, pre/post-fader inserts), MIDI performances (`Performances/*.musicx`), automation envelopes (`Envelopes/*.envelopex`), plugin presets (`Presets/*`), and song/channel notes (`notes.txt`, `notepad.xml`).
- **UBJSON (`x-format`) & `.vstpreset` codecs:** Full byte-preserving UBJSON parser/serializer for `.musicx` and `.envelopex` files, plus binary Steinberg VST3 `.vstpreset` container parser/rebuilder and PreSonus native JSON/XML preset readers.
- **Surgical validated patching & template mutation:** `SongSessionEditor` (`with song.edit() as ed:`), `SongPatchBuilder`, `SongBuffer` (preserving untouched ZIP entries byte-for-byte with atomic writes and round-trip verification), template track/folder/bus creation (`add_audio_track`, `add_folder`, `add_bus_folder`, `rename_track`, `register_audio_media`), empty folder/bus & unused VCA pruning, Slot-1 insert & `Mixtool` gain/phase trim injection, native `InputFX` trim/phase, mixer gain/pan/mute/solo/color/`No Input` edits, Arrange view & scroll reset (`reset_arrange_view_top`), MIDI/automation/preset patching, and media relinking.
- **Routing graph exports & diagnostics:** Deterministic interactive offline **HTML**, **Mermaid**, **GraphML**, and **JSON** routing graphs (including main outputs, sends, plugin sidechains, cascading VCAs, and folders), semantic & entry-level `diff_songs`, `relink_check`, `health_report`, and archive integrity verification.
- **Zero-donor synthesis (`SongSessionBuilder` / `SongSessionSpec`):** Declarative `.song` synthesizer targeting Fender Studio Pro 8 (`FormatVersion="9"`), producing clean sessions with folders, bus folders, unstretched mono/stereo WAV clips (`volumeCurve` clip gain & curved fades), Dual Pan, cascading VCAs, sends, and Slot-1 inserts.
- **Built-in CLI (`songlib`):** `info`, `tracks`, `mixer`, `plugins`, `health`, `verify`, `relink`, `diff`, `graph`, and `new`.

## Public API Namespaces

`songlib` exposes four curated public namespaces mirroring `ptxlib`:

- **`songlib`** — High-level entry points (`SongSession`, `SongSessionEditor`, `SongSessionBuilder`, `SongSessionSpec`, `SongPatchBuilder`, `SongBuffer`), typed domain models, queries, routing graphs, and diagnostics.
- **`songlib.constants`** — Format constants, pan/automation scaling factors, channel kinds, stock plugin catalogs, and file-extension tables.
- **`songlib.patches`** — `SongBuffer`, `SongPatchBuilder`, `SongSessionEditor`, `SongSessionBuilder`, surgical buffer patchers, and validated offline writer helpers (`build_offline_song_bytes`, `write_offline_song`).
- **`songlib.lowlevel`** — ZIP archive helpers, XML span codecs, UBJSON (`x-format`) codec, `.vstpreset` container parser/rebuilder, unit helpers, audio header probing, and `SongBuffer`.

## Quick Start

```python
from pathlib import Path
from songlib import SongSession

song = SongSession.open("MyMix.song")
print(song.info.title, song.info.sample_rate, len(song.tracks), len(song.channels))

# Interactive offline HTML routing graph
Path("routing.html").write_text(song.to_routing_html(), encoding="utf-8")

# Surgical transactional edit (preserves untouched ZIP entries byte-for-byte)
with song.edit() as ed:
    ed.channel("Drums").set_volume_db(-2.5).set_pan(0.5)
    ed.channel("Guitar L").set_pan(0.0).set_mute(False)
    ed.save("MyMix_updated.song")
```

## License

MIT — see [LICENSE](LICENSE).
