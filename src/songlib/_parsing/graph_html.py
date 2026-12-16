"""Self-contained interactive HTML routing graph exporter for Studio One sessions (L2R)."""

from __future__ import annotations

from collections.abc import Sequence
import html
import json
import math
import re
from typing import Literal

from .._core.graph_html_template import ROUTING_HTML_TEMPLATE
from .._core.models import SongChannel, SongSessionLike
from .graph_export import (
    SongRoutingEdge,
    SongRoutingGraph,
    SongRoutingNode,
    build_routing_graph,
    filter_graph_focus,
)

RoutingHtmlView = Literal["main", "sends", "vca"]

_VALID_VIEWS: frozenset[str] = frozenset({"main", "sends", "vca"})
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_DEFAULT_NODE_COLOR = "#64748b"
_PLACEHOLDER_RE = re.compile(r"__(TITLE|DATA_JSON)__")


def _safe_round_db(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    rounded = round(float(val), 1)
    return 0.0 if rounded == 0.0 else rounded


def _safe_hex_color(rgb: str | None) -> str:
    if rgb and _HEX_COLOR_RE.match(rgb):
        return rgb.lower()
    return _DEFAULT_NODE_COLOR


def _resolve_html_title(graph: SongRoutingGraph, title: str | None) -> str:
    if title is not None and title.strip():
        return title.strip()
    raw = (graph.session_name or "").strip().replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].strip()
    return base or "Studio One Song"


def _build_node_payload(node: SongRoutingNode, ch: SongChannel | None) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": node.node_id,
        "n": node.name,
        "t": node.channel_kind,
        "r": node.role,
        "c": _safe_hex_color(node.color_rgb),
    }
    if node.channel_index is not None:
        payload["i"] = node.channel_index
    if node.format:
        payload["f"] = node.format
    if node.parent_folder:
        payload["p"] = node.parent_folder
    db = _safe_round_db(node.volume_db)
    if db is not None and db != 0.0:
        payload["db"] = db
    if node.is_muted:
        payload["mu"] = 1
    if node.insert_count:
        payload["ic"] = node.insert_count
    if node.send_count:
        payload["sc"] = node.send_count
    if ch is not None:
        if ch.output_name:
            payload["out"] = ch.output_name
        if ch.inserts:
            payload["ins"] = [
                [ins.slot_name, ins.name, 1 + (2 if ins.bypassed else 0)]
                for ins in ch.inserts
            ]
        if ch.sends:
            payload["snd"] = [
                [
                    sd.slot_name,
                    sd.destination_name,
                    _safe_round_db(sd.level_db),
                    (0 if sd.bypassed else 1) + (2 if sd.pre_fader else 0) + (4 if sd.bypassed else 0),
                ]
                for sd in ch.sends
                if sd.destination_name
            ]
    return payload


def _build_edge_payload(edge: SongRoutingEdge) -> dict[str, object]:
    payload: dict[str, object] = {"s": edge.source_id, "t": edge.target_id, "k": edge.kind}
    if edge.bus_name:
        payload["b"] = edge.bus_name
    if edge.slot:
        payload["sl"] = edge.slot
    db = _safe_round_db(edge.volume_db)
    if db is not None:
        payload["db"] = db
    if edge.is_pre_fader:
        payload["pr"] = 1
    if edge.is_muted:
        payload["mu"] = 1
    if not edge.is_active:
        payload["ia"] = 1
    return payload


def _encode_json_for_script(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return (
        raw.replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )


def build_routing_html_payload(
    session_or_graph: SongSessionLike | SongRoutingGraph,
    *,
    title: str | None = None,
    include_sends: bool = True,
    include_vcas: bool = True,
    include_folders: bool = True,
    include_hardware_outputs: bool = True,
    default_view: RoutingHtmlView = "main",
    focus_channels: Sequence[str] | None = None,
) -> dict[str, object]:
    """Build the JSON-serializable routing payload consumed by the interactive HTML explorer."""
    if default_view not in _VALID_VIEWS:
        raise ValueError(f"Unsupported default_view {default_view!r}; expected one of {sorted(_VALID_VIEWS)}")
    session = None if isinstance(session_or_graph, SongRoutingGraph) else session_or_graph
    graph = (
        session_or_graph
        if isinstance(session_or_graph, SongRoutingGraph)
        else build_routing_graph(
            session_or_graph,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
            include_hardware_outputs=include_hardware_outputs,
        )
    )
    if focus_channels:
        graph = filter_graph_focus(graph, focus_channels)
    resolved_title = _resolve_html_title(graph, title)
    ch_by_idx = {ch.index: ch for ch in session.channels} if session is not None else {}
    valid_ids = {n.node_id for n in graph.nodes}
    present_names = {n.name for n in graph.nodes}
    nodes_payload = [
        _build_node_payload(n, ch_by_idx.get(n.channel_index) if n.channel_index is not None else None)
        for n in graph.nodes
    ]
    edges_payload = [
        _build_edge_payload(e)
        for e in graph.edges
        if e.source_id in valid_ids and e.target_id in valid_ids
    ]
    meta: dict[str, object] = {
        "title": resolved_title,
        "default_view": default_view,
        "sr": graph.sample_rate,
        "bd": session.info.bit_depth if session is not None else None,
        "tracks": sum(1 for n in graph.nodes if n.channel_index is not None),
        "nodes": len(nodes_payload),
        "edges": len(edges_payload),
        "orphans": [b for b in graph.orphan_buses if b in present_names],
    }
    return {"meta": meta, "nodes": nodes_payload, "edges": edges_payload}


def export_routing_html(
    session_or_graph: SongSessionLike | SongRoutingGraph,
    *,
    title: str | None = None,
    include_sends: bool = True,
    include_vcas: bool = True,
    include_folders: bool = True,
    include_hardware_outputs: bool = True,
    default_view: RoutingHtmlView = "main",
    focus_channels: Sequence[str] | None = None,
) -> str:
    """Export a Studio One routing graph as a deterministic, self-contained interactive HTML file."""
    payload = build_routing_html_payload(
        session_or_graph,
        title=title,
        include_sends=include_sends,
        include_vcas=include_vcas,
        include_folders=include_folders,
        include_hardware_outputs=include_hardware_outputs,
        default_view=default_view,
        focus_channels=focus_channels,
    )
    meta = payload["meta"]
    resolved_title = str(meta["title"]) if isinstance(meta, dict) else "Studio One Song"
    replacements = {
        "TITLE": html.escape(resolved_title, quote=True),
        "DATA_JSON": _encode_json_for_script(payload),
    }
    return _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], ROUTING_HTML_TEMPLATE)
