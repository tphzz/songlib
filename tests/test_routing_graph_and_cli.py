"""Unit tests for routing graph export (Mermaid/GraphML/JSON/HTML) and CLI."""

from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from songlib import (
    SongSendSpec,
    SongSession,
    SongSessionBuilder,
    SongSessionEditor,
    build_routing_graph,
    export_routing_html,
    filter_graph_focus,
)
from songlib.cli import main as cli_main


def _make_routed_song(path: Path) -> Path:
    (
        SongSessionBuilder(title="Routed Mix", sample_rate=48000, tempo_bpm=120.0)
        .add_folder("Drums")
        .add_bus("Drum Bus", volume_db=-1.5, output_name="Main")
        .add_bus("Hall Reverb", kind="FXChannel", output_name="Main")
        .add_audio_track(
            "Kick",
            output_name="Drum Bus",
            parent_folder="Drums",
            sends=(SongSendSpec(destination_name="Hall Reverb", level_db=-12.0),),
        )
        .add_audio_track("Snare", output_name="Drum Bus", parent_folder="Drums")
        .save(path)
    )
    return path


def test_routing_graph_exporters_mermaid_graphml_json_html(tmp_path: Path) -> None:
    song_path = _make_routed_song(tmp_path / "routed.song")
    sess = SongSession.open(song_path)

    graph = build_routing_graph(sess, include_sends=True, include_vcas=True, include_folders=True)
    node_names = {n.name for n in graph.nodes}
    assert {"Kick", "Snare", "Drum Bus", "Hall Reverb", "Main"} <= node_names
    edge_kinds = {e.kind for e in graph.edges}
    assert "main_output" in edge_kinds
    assert "send" in edge_kinds

    focused = filter_graph_focus(graph, ["Kick"])
    assert any(n.name == "Kick" for n in focused.nodes)
    assert any(n.name == "Main" for n in focused.nodes)

    mmd = sess.to_mermaid(show_bus_labels=True)
    assert mmd.startswith("flowchart LR")
    assert "Kick" in mmd and "Drum Bus" in mmd

    gml = sess.to_graphml()
    root = ET.fromstring(gml)
    assert root.tag.endswith("graphml")

    js_data = json.loads(sess.to_routing_json())
    assert js_data["node_count"] >= 5

    html_doc = export_routing_html(sess, title="Routed <Mix>")
    assert 'id="song-graph-data"' in html_doc
    assert "Routed &lt;Mix&gt;" in html_doc
    assert "<!DOCTYPE html>" in html_doc


def test_cli_end_to_end_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    song_a = _make_routed_song(tmp_path / "a.song")
    song_b = tmp_path / "b.song"
    SongSessionEditor.open(song_a).channel("Kick").set_volume_db(-4.0).done().save(song_b)

    assert cli_main(["info", str(song_a), "--json"]) == 0
    info_json = json.loads(capsys.readouterr().out)
    assert info_json["info"]["title"] == "Routed Mix"

    assert cli_main(["tracks", str(song_a)]) == 0
    assert "Kick" in capsys.readouterr().out

    assert cli_main(["mixer", str(song_a)]) == 0
    assert "Drum Bus" in capsys.readouterr().out

    assert cli_main(["plugins", str(song_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    assert cli_main(["plugins", str(song_a), "--summary", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total_instances"] == 0

    assert cli_main(["verify", str(song_a)]) == 0
    assert "OK:" in capsys.readouterr().out

    assert cli_main(["health", str(song_a)]) == 0
    assert "Health report" in capsys.readouterr().out

    assert cli_main(["diff", str(song_a), str(song_b), "--json"]) == 0
    diff_json = json.loads(capsys.readouterr().out)
    assert "Kick" in diff_json["channel_changes"]

    html_out = tmp_path / "graph.html"
    assert cli_main(["graph", str(song_a), "--format", "html", "-o", str(html_out)]) == 0
    assert html_out.is_file()
    capsys.readouterr()

    blank_out = tmp_path / "blank.song"
    assert cli_main(["new", str(blank_out), "--title", "CLI Blank", "--bpm", "125"]) == 0
    assert SongSession.open(blank_out).info.title == "CLI Blank"


def test_routing_graph_handles_vca_channels() -> None:
    builder = SongSessionBuilder(title="VCA Song")
    builder.add_audio_track("Gtr L", output_name="Main").add_vca("Gtr VCA")
    sess = SongSession.from_bytes(builder.to_bytes())
    graph = sess.routing_graph(include_vcas=True)
    assert any(n.role == "vca" for n in graph.nodes)
