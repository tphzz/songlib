# songlib

Pure-Python, zero-dependency library and CLI for reading, analyzing, patching, graphing, and synthesizing **Fender Studio Pro / Studio One `.song`** project files.

## Features

- **Zero third-party dependencies** (`requires-python >= 3.11`, pure stdlib): installs cleanly anywhere and runs in-memory on servers or client-side in **Pyodide (WebAssembly)**.
- **Complete `.song` inspection (`SongSession`):** Metadata (`metainfo.xml`), timeline (tempo, time signature, key signature, transport, markers, arranger sections, chord track), tracks & take layers (`Song/song.xml`), media pool (`Song/mediapool.xml`), mixer console (`Devices/audiomixer.xml` — channels, gain, pan + `Panner/@panX1`, mute, solo, automation modes, routing destinations, sends, pre/post-fader inserts across Stock, CLAP, VST3, VST2, and AU), MIDI performances (`Performances/*.musicx`), automation envelopes (`Envelopes/*.envelopex`), plugin presets (`Presets/*`), and song/channel notes (`notes.txt`, `notepad.xml`).
- **UBJSON (`x-format`), `.vstpreset` & `.clappreset` codecs:** Full byte-preserving UBJSON parser/serializer for `.musicx` and `.envelopex` files, binary Steinberg VST3 `.vstpreset` (`Comp`/`Cont`/`Info`) and Studio Pro CLAP `.clappreset` (`ClPr`) container parsers/builders, surgical insert preset transplanting (`set_insert_preset`, `set_vstpreset_state`, `replace_clappreset_state`), and PreSonus native JSON/XML preset readers.
- **Surgical validated patching & template mutation:** `SongSessionEditor` (`with song.edit() as ed:`), `SongPatchBuilder`, `SongBuffer` (preserving untouched ZIP entries byte-for-byte with atomic writes and baseline-aware round-trip verification), template track/folder/bus creation (`add_audio_track`, `add_folder`, `add_bus_folder`, `rename_track`, `register_audio_media`), empty folder, cascading orphaned downstream group-bus, and unused VCA pruning (`prune_empty_folders`, `prune_orphan_buses`, `prune_orphans`, `prune_unused_vcas`), Slot-1 insert & `Mixtool` gain/phase trim injection, native `InputFX` trim/phase, mixer gain/pan/mute/solo/color/`No Input` edits, Arrange view & scroll reset (`reset_arrange_view_top`), MIDI/automation/preset patching, and media relinking.
- **Routing graph exports & diagnostics:** Deterministic interactive offline **HTML**, **Mermaid**, **GraphML**, and **JSON** routing graphs (including main outputs, sends, plugin sidechains, cascading VCAs, and folders), semantic & entry-level `diff_songs`, `relink_check`, `health_report`, `generate_missing_audio_report`, and archive integrity verification.
- **Zero-donor synthesis (`SongSessionBuilder` / `SongSessionSpec`):** Declarative `.song` synthesizer targeting Fender Studio Pro 8 (`FormatVersion="9"`), producing clean sessions with folders, bus folders, unstretched mono/stereo WAV clips (`volumeCurve` clip gain & curved fades), Dual Pan, cascading VCAs, sends, and Slot-1 inserts.
- **Built-in CLI (`songlib`):** `info`, `tracks`, `mixer`, `graph`, `plugins`, `diff`, `verify`, `health`, `relink`, `patch`, `gen-missing`, `unpack`, and `new`.

## Installation

Requires Python 3.11+ (zero third-party dependencies, no `git` required when installing from release archives).

### Global CLI Tool (Recommended)

Install `songlib` once into an isolated environment so the `songlib` command is available from any directory:

```bash
# Using uv (recommended)
uv tool install "songlib @ https://github.com/tphzz/songlib/archive/refs/tags/v0.3.0.zip"

# Using pipx
pipx install "songlib @ https://github.com/tphzz/songlib/archive/refs/tags/v0.3.0.zip"
```

*(If `uv` notes that its tool bin directory is not on your `PATH`, run `uv tool update-shell` once and reopen your terminal.)*

Or run without installing via `uvx`:

```bash
uvx --from "https://github.com/tphzz/songlib/archive/refs/tags/v0.3.0.zip" songlib --help
```

### Python Library

```bash
pip install "songlib @ https://github.com/tphzz/songlib/archive/refs/tags/v0.3.0.zip"
```

Or pin it in `pyproject.toml`:

```toml
dependencies = [
    "songlib @ https://github.com/tphzz/songlib/archive/refs/tags/v0.3.0.zip",
]
```

## Public API Namespaces

`songlib` exposes four curated public namespaces mirroring `ptxlib`:

- **`songlib`** — High-level entry points (`SongSession`, `SongSessionEditor`, `SongSessionBuilder`, `SongSessionSpec`, `SongPatchBuilder`, `SongBuffer`), typed domain models, queries, routing graphs, and diagnostics.
- **`songlib.constants`** — Format constants, pan/automation scaling factors, channel kinds, stock plugin catalogs, and file-extension tables.
- **`songlib.patches`** — `SongBuffer`, `SongPatchBuilder`, `SongSessionEditor`, `SongSessionBuilder`, surgical buffer patchers, and validated offline writer helpers (`build_offline_song_bytes`, `write_offline_song`).
- **`songlib.lowlevel`** — ZIP archive helpers, XML span codecs, UBJSON (`x-format`) codec, `.vstpreset` & `.clappreset` (`ClPr`) container parsers/builders, unit helpers, audio header probing, and `SongBuffer`.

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

## CLI Usage

```bash
# Session summary, SHA-256, and archive integrity
songlib info MyMix.song

# Self-contained offline HTML Signal Flow Explorer (html is the default format)
songlib graph MyMix.song -o routing.html
songlib graph MyMix.song --format mermaid --no-sends -o routing_main.mmd
songlib graph MyMix.song --format graphml -o routing.graphml
songlib graph MyMix.song --format json --focus "Drum Bus" -o drums_focus.json

# Inspect decoded insert plugin states & identical-state clusters
songlib plugins MyMix.song
songlib plugins MyMix.song --plugin "Channel EQ" --diffs-only
songlib plugins MyMix.song --summary

# Semantic + ZIP entry diff
songlib diff MyMix_v1.song MyMix_v2.song

# Immutable-source offline patch via JSON recipe (creates MyMix_updated.song, never modifies source)
songlib patch MyMix.song recipe.json --suffix updated

# Audit media pool & synthesize placeholder WAVs for missing clips
songlib relink MyMix.song --search-dir ./Audio
songlib gen-missing MyMix.song --mode silence --dry-run

# Safely unpack archive entries with optional XML pretty-printing
songlib unpack MyMix.song -o ./unpacked_song --pretty-xml

# Synthesize a blank .song archive from scratch
songlib new BlankMix.song --title "New Mix" --sample-rate 48000 --bit-depth 24 --bpm 124
```

## License

MIT — see [LICENSE](LICENSE).
