"""Fender Studio Pro / Studio One routing graph model and Mermaid / GraphML / JSON exporters (L2R)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
import json
import xml.etree.ElementTree as ET

from .._core.models import SongChannel, SongSessionLike

_GRAPHML_NS = "http://graphml.graphdrawing.org/xmlns"


@dataclass(frozen=True, slots=True)
class SongRoutingNode:
    """One mixer channel or external output endpoint in a Studio One routing graph."""

    node_id: str
    name: str
    channel_index: int | None
    channel_kind: str
    role: str
    format: str
    parent_folder: str | None
    stage_depth: int
    volume_db: float | None
    is_muted: bool
    is_solo: bool
    color_rgb: str | None
    insert_count: int
    send_count: int


@dataclass(frozen=True, slots=True)
class SongRoutingEdge:
    """One directed audio, send, VCA, or folder edge in a routing graph."""

    source_id: str
    target_id: str
    kind: str
    bus_name: str = ""
    slot: str = ""
    volume_db: float | None = None
    is_pre_fader: bool = False
    is_muted: bool = False
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class SongRoutingGraph:
    """Resolved Studio One routing graph with cycle-safe stage depths."""

    session_name: str
    sample_rate: int | None
    nodes: tuple[SongRoutingNode, ...]
    edges: tuple[SongRoutingEdge, ...]
    orphan_buses: tuple[str, ...]
    stage_order: tuple[int, ...]


def _channel_role(ch: SongChannel) -> str:
    k = ch.kind.lower()
    if "output" in k:
        return "master"
    if "vca" in k:
        return "vca"
    if "folder" in k:
        return "folder"
    if "bus" in k or "group" in k or "fx" in k:
        return "bus"
    if "synth" in k or "instrument" in k:
        return "instrument"
    return "audio"


def _parent_folder_by_channel(session: SongSessionLike) -> dict[int, str]:
    uid_to_idx = {ch.uid: ch.index for ch in session.channels if ch.uid}
    name_to_idx = {ch.label.lower(): ch.index for ch in session.channels}
    out: dict[int, str] = {}
    for trk in session.tracks:
        if not trk.parent_folder:
            continue
        idx = uid_to_idx.get(trk.channel_id) if trk.channel_id else None
        if idx is None:
            idx = name_to_idx.get(trk.name.lower())
        if idx is not None:
            out[idx] = trk.parent_folder
    return out


def _resolve_target_channel(
    name: str | None,
    obj_id: str | None,
    by_uid: dict[str, str],
    by_name: dict[str, str],
) -> str | None:
    if obj_id:
        base_uid = obj_id.split("/", 1)[0]
        if base_uid in by_uid:
            return by_uid[base_uid]
    if name:
        low = name.lower()
        if low in by_name:
            return by_name[low]
    return None


def _resolve_sidechain_target(
    name: str | None,
    obj_id: str | None,
    by_insert_uid: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    if obj_id:
        base_uid = obj_id.split("/", 1)[0]
        if base_uid in by_insert_uid:
            return by_insert_uid[base_uid]
    return None


def _append_send_edges(
    ch: SongChannel,
    src: str,
    by_uid: dict[str, str],
    by_name: dict[str, str],
    by_insert_uid: dict[str, tuple[str, str]],
    endpoints: dict[str, tuple[str, str, str]],
    edges: list[SongRoutingEdge],
    orphans: set[str],
) -> None:
    for sd in ch.sends:
        sc_hit = _resolve_sidechain_target(sd.destination_name, sd.destination_id, by_insert_uid)
        dst = _resolve_target_channel(sd.destination_name, sd.destination_id, by_uid, by_name)
        if sc_hit and sc_hit[0] != src:
            edges.append(
                SongRoutingEdge(
                    src, sc_hit[0], "sidechain", bus_name=sc_hit[1], slot=sd.slot_name,
                    volume_db=sd.level_db, is_pre_fader=sd.pre_fader,
                    is_muted=sd.bypassed, is_active=not sd.bypassed,
                )
            )
        elif dst and dst != src:
            edges.append(
                SongRoutingEdge(
                    src, dst, "send", bus_name=sd.destination_name, slot=sd.slot_name,
                    volume_db=sd.level_db, is_pre_fader=sd.pre_fader,
                    is_muted=sd.bypassed, is_active=not sd.bypassed,
                )
            )
        elif sd.destination_name:
            orphans.add(sd.destination_name)
            key = f"bus:{sd.destination_name.lower()}"
            if key not in endpoints:
                endpoints[key] = (f"bus_{len(endpoints)}", sd.destination_name, "bus")
            edges.append(
                SongRoutingEdge(
                    src, endpoints[key][0], "send", bus_name=sd.destination_name, slot=sd.slot_name,
                    volume_db=sd.level_db, is_pre_fader=sd.pre_fader,
                    is_muted=sd.bypassed, is_active=not sd.bypassed,
                )
            )


def _collect_edges_and_endpoints(
    session: SongSessionLike,
    *,
    include_sends: bool,
    include_vcas: bool,
    include_folders: bool,
    include_hardware_outputs: bool,
) -> tuple[list[SongRoutingEdge], dict[str, tuple[str, str, str]], list[str]]:
    by_uid = {ch.uid: f"c{ch.index}" for ch in session.channels if ch.uid}
    by_name: dict[str, str] = {}
    by_insert_uid: dict[str, tuple[str, str]] = {}
    for ch in session.channels:
        cid = f"c{ch.index}"
        by_name.setdefault(ch.label.lower(), cid)
        if ch.name:
            by_name.setdefault(ch.name.lower(), cid)
        for ins in ch.inserts:
            if ins.device_uid:
                by_insert_uid[ins.device_uid] = (cid, f"{ins.name} (SC)")

    edges: list[SongRoutingEdge] = []
    endpoints: dict[str, tuple[str, str, str]] = {}
    orphans: set[str] = set()

    for ch in session.channels:
        src = f"c{ch.index}"
        if ch.output_name or ch.output_id:
            sc_hit = _resolve_sidechain_target(ch.output_name, ch.output_id, by_insert_uid)
            dst = _resolve_target_channel(ch.output_name, ch.output_id, by_uid, by_name)
            if sc_hit and sc_hit[0] != src:
                edges.append(SongRoutingEdge(src, sc_hit[0], "sidechain", bus_name=sc_hit[1]))
            elif dst and dst != src:
                edges.append(SongRoutingEdge(src, dst, "main_output", bus_name=ch.output_name or ""))
            elif include_hardware_outputs and ch.output_name:
                key = f"io:{ch.output_name.lower()}"
                if key not in endpoints:
                    endpoints[key] = (f"io_{len(endpoints)}", ch.output_name, "io")
                edges.append(SongRoutingEdge(src, endpoints[key][0], "main_output", bus_name=ch.output_name))
        if include_sends:
            _append_send_edges(ch, src, by_uid, by_name, by_insert_uid, endpoints, edges, orphans)
        if include_vcas and (ch.vca_parent or ch.vca_parent_id):
            vca_id = _resolve_target_channel(ch.vca_parent, ch.vca_parent_id, by_uid, by_name)
            if vca_id and vca_id != src:
                edges.append(SongRoutingEdge(vca_id, src, "vca_control", bus_name=ch.vca_parent or ""))

    if include_folders:
        pf_map = _parent_folder_by_channel(session)
        for ch_idx, pf_name in pf_map.items():
            p_id = by_name.get(pf_name.lower())
            if p_id and p_id != f"c{ch_idx}":
                edges.append(SongRoutingEdge(f"c{ch_idx}", p_id, "folder_member", bus_name=pf_name))

    return edges, endpoints, sorted(orphans)


def _compute_stage_depths(
    channels: Sequence[SongChannel],
    edges: Sequence[SongRoutingEdge],
) -> dict[str, int]:
    depths: dict[str, int] = {
        f"c{ch.index}": (-1 if _channel_role(ch) == "vca" else 0) for ch in channels
    }
    active = {nid for nid, d in depths.items() if d >= 0}
    cap = max(1, len(channels))
    for _ in range(cap):
        changed = False
        for e in edges:
            if e.kind not in ("main_output", "send"):
                continue
            if e.source_id not in active or e.target_id not in active or e.source_id == e.target_id:
                continue
            cand = min(cap, depths[e.source_id] + 1)
            if cand > depths[e.target_id]:
                depths[e.target_id] = cand
                changed = True
        if not changed:
            break
    return depths


def build_routing_graph(
    session: SongSessionLike,
    *,
    include_sends: bool = True,
    include_vcas: bool = True,
    include_folders: bool = True,
    include_hardware_outputs: bool = True,
) -> SongRoutingGraph:
    """Build a cycle-safe routing graph from a parsed :class:`SongSession`."""
    edges, endpoints, orphans = _collect_edges_and_endpoints(
        session,
        include_sends=include_sends,
        include_vcas=include_vcas,
        include_folders=include_folders,
        include_hardware_outputs=include_hardware_outputs,
    )
    depths = _compute_stage_depths(session.channels, edges)
    max_stage = max((d for d in depths.values() if d >= 0), default=0)
    pf_map = _parent_folder_by_channel(session)

    nodes: list[SongRoutingNode] = []
    for ch in session.channels:
        role = _channel_role(ch)
        if role == "vca" and not include_vcas:
            continue
        nodes.append(
            SongRoutingNode(
                node_id=f"c{ch.index}",
                name=ch.label or ch.name or f"Channel {ch.index + 1}",
                channel_index=ch.index,
                channel_kind=ch.kind,
                role=role,
                format=ch.format or "",
                parent_folder=pf_map.get(ch.index),
                stage_depth=depths[f"c{ch.index}"],
                volume_db=ch.volume_db,
                is_muted=ch.muted,
                is_solo=ch.solo,
                color_rgb=ch.color,
                insert_count=len(ch.inserts),
                send_count=len(ch.sends),
            )
        )
    for nid, name, role in endpoints.values():
        nodes.append(
            SongRoutingNode(
                node_id=nid,
                name=name,
                channel_index=None,
                channel_kind="Output" if role == "io" else "Bus",
                role=role,
                format="",
                parent_folder=None,
                stage_depth=max_stage + 1,
                volume_db=None,
                is_muted=False,
                is_solo=False,
                color_rgb=None,
                insert_count=0,
                send_count=0,
            )
        )

    valid_ids = {n.node_id for n in nodes}
    kept_edges = tuple(e for e in edges if e.source_id in valid_ids and e.target_id in valid_ids)
    stages = tuple(sorted({n.stage_depth for n in nodes}))
    sess_name = session.info.title or session.source_path or "song"
    return SongRoutingGraph(
        session_name=sess_name,
        sample_rate=session.info.sample_rate,
        nodes=tuple(nodes),
        edges=kept_edges,
        orphan_buses=tuple(orphans),
        stage_order=stages,
    )


def filter_graph_focus(graph: SongRoutingGraph, focus_channels: Sequence[str]) -> SongRoutingGraph:
    """Filter *graph* to the upstream and downstream subgraph of *focus_channels*."""
    needles = {f.strip().lower() for f in focus_channels if f.strip()}
    seeds = {n.node_id for n in graph.nodes if n.name.lower() in needles}
    if not seeds:
        return graph
    fwd: dict[str, set[str]] = defaultdict(set)
    rev: dict[str, set[str]] = defaultdict(set)
    for e in graph.edges:
        fwd[e.source_id].add(e.target_id)
        rev[e.target_id].add(e.source_id)
    keep = set(seeds)
    for adj in (fwd, rev):
        stack = list(seeds)
        seen = set(seeds)
        while stack:
            cur = stack.pop()
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    keep.add(nxt)
                    stack.append(nxt)
    nodes = tuple(n for n in graph.nodes if n.node_id in keep)
    edges = tuple(e for e in graph.edges if e.source_id in keep and e.target_id in keep)
    stages = tuple(sorted({n.stage_depth for n in nodes}))
    return SongRoutingGraph(graph.session_name, graph.sample_rate, nodes, edges, graph.orphan_buses, stages)


def _mermaid_escape(text: str) -> str:
    return text.replace("\\", "/").replace("|", "/").replace('"', "'").replace("\r", " ").replace("\n", " ")


def _mermaid_node_label(node: SongRoutingNode) -> str:
    parts = [node.name]
    meta = node.channel_kind
    if node.volume_db is not None and abs(node.volume_db) >= 0.05:
        meta += f", {node.volume_db:+.1f} dB"
    parts.append(f"[{meta}]")
    return _mermaid_escape(" ".join(parts))


def _mermaid_edge_line(edge: SongRoutingEdge, *, show_bus_labels: bool) -> str:
    if edge.kind == "send":
        vol = f" {edge.volume_db:+.1f} dB" if edge.volume_db is not None else ""
        lbl = _mermaid_escape(f"{edge.slot}: {edge.bus_name}{vol}")
        return f'  {edge.source_id} -.->|"{lbl}"| {edge.target_id}'
    if edge.kind == "vca_control":
        return f"  {edge.source_id} -.- {edge.target_id}"
    if edge.kind == "folder_member":
        return f"  {edge.source_id} --- {edge.target_id}"
    if show_bus_labels and edge.bus_name:
        return f'  {edge.source_id} -->|"{_mermaid_escape(edge.bus_name)}"| {edge.target_id}'
    return f"  {edge.source_id} --> {edge.target_id}"


def export_routing_mermaid(
    session_or_graph: SongSessionLike | SongRoutingGraph,
    *,
    direction: str = "LR",
    group_by_stage: bool = True,
    include_sends: bool = True,
    include_vcas: bool = False,
    include_folders: bool = False,
    show_bus_labels: bool = False,
    focus_channels: Sequence[str] | None = None,
) -> str:
    """Export a Studio One routing graph as a Mermaid ``flowchart`` diagram."""
    graph = (
        session_or_graph
        if isinstance(session_or_graph, SongRoutingGraph)
        else build_routing_graph(
            session_or_graph,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
        )
    )
    if focus_channels:
        graph = filter_graph_focus(graph, focus_channels)
    dir_norm = direction if direction in ("LR", "RL", "TB", "TD", "BT") else "LR"
    lines: list[str] = [f"flowchart {dir_norm}"]
    max_ch_stage = max((n.stage_depth for n in graph.nodes if n.channel_index is not None), default=0)

    if group_by_stage:
        by_stage: dict[int, list[SongRoutingNode]] = defaultdict(list)
        for node in graph.nodes:
            by_stage[node.stage_depth].append(node)
        for stage in graph.stage_order:
            sg_id, title = (
                ("stage_vca", "VCAs")
                if stage == -1
                else ("stage_out", "Outputs & Unresolved Buses")
                if stage > max_ch_stage
                else (f"stage_{stage}", f"Stage {stage}")
            )
            lines.append(f'  subgraph {sg_id}["{title}"]')
            for node in by_stage[stage]:
                lines.append(f'    {node.node_id}["{_mermaid_node_label(node)}"]')
            lines.append("  end")
    else:
        for node in graph.nodes:
            lines.append(f'  {node.node_id}["{_mermaid_node_label(node)}"]')

    for edge in graph.edges:
        lines.append(_mermaid_edge_line(edge, show_bus_labels=show_bus_labels))
    return "\n".join(lines) + "\n"


def export_routing_graphml(
    session_or_graph: SongSessionLike | SongRoutingGraph,
    *,
    include_sends: bool = True,
    include_vcas: bool = True,
    include_folders: bool = False,
) -> str:
    """Export a Studio One routing graph as standards-compliant GraphML XML."""
    graph = (
        session_or_graph
        if isinstance(session_or_graph, SongRoutingGraph)
        else build_routing_graph(
            session_or_graph,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
        )
    )
    root = ET.Element("graphml", {"xmlns": _GRAPHML_NS})
    for kid, attr, typ in (
        ("n_name", "name", "string"),
        ("n_kind", "channel_kind", "string"),
        ("n_role", "role", "string"),
        ("n_stage", "stage_depth", "int"),
        ("n_vol", "volume_db", "double"),
        ("n_ins", "insert_count", "int"),
        ("n_snd", "send_count", "int"),
    ):
        ET.SubElement(root, "key", {"id": kid, "for": "node", "attr.name": attr, "attr.type": typ})
    for kid, attr, typ in (
        ("e_kind", "kind", "string"),
        ("e_bus", "bus_name", "string"),
        ("e_slot", "slot", "string"),
        ("e_vol", "volume_db", "double"),
    ):
        ET.SubElement(root, "key", {"id": kid, "for": "edge", "attr.name": attr, "attr.type": typ})

    g_el = ET.SubElement(root, "graph", {"id": "song_routing", "edgedefault": "directed"})
    for node in graph.nodes:
        n_el = ET.SubElement(g_el, "node", {"id": node.node_id})
        for kid, val in (
            ("n_name", node.name),
            ("n_kind", node.channel_kind),
            ("n_role", node.role),
            ("n_stage", node.stage_depth),
            ("n_vol", node.volume_db),
            ("n_ins", node.insert_count),
            ("n_snd", node.send_count),
        ):
            if val is not None:
                ET.SubElement(n_el, "data", {"key": kid}).text = str(val)
    for idx, edge in enumerate(graph.edges):
        e_el = ET.SubElement(g_el, "edge", {"id": f"e{idx}", "source": edge.source_id, "target": edge.target_id})
        for kid, val in (
            ("e_kind", edge.kind),
            ("e_bus", edge.bus_name),
            ("e_slot", edge.slot),
            ("e_vol", edge.volume_db),
        ):
            if val is not None and val != "":
                ET.SubElement(e_el, "data", {"key": kid}).text = str(val)
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def export_routing_json(
    session_or_graph: SongSessionLike | SongRoutingGraph,
    *,
    include_sends: bool = True,
    include_vcas: bool = True,
    include_folders: bool = False,
    indent: int = 2,
) -> str:
    """Export a Studio One routing graph as deterministic JSON."""
    graph = (
        session_or_graph
        if isinstance(session_or_graph, SongRoutingGraph)
        else build_routing_graph(
            session_or_graph,
            include_sends=include_sends,
            include_vcas=include_vcas,
            include_folders=include_folders,
        )
    )
    payload = {
        "session_name": graph.session_name,
        "sample_rate": graph.sample_rate,
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "orphan_buses": list(graph.orphan_buses),
        "stage_order": list(graph.stage_order),
        "nodes": [asdict(n) for n in graph.nodes],
        "edges": [asdict(e) for e in graph.edges],
    }
    return json.dumps(payload, indent=indent) + "\n"
