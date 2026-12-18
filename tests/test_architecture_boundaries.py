"""Architectural boundary, zero-dependency, layer, private-import, and function-size guard tests for ``songlib``."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = REPO_ROOT / "src" / "songlib"
MAX_FUNCTION_LINES = 80
MAX_INTERNAL_FUNCTION_PARAMS = 9

LAYER_RANK: dict[str, int] = {
    # L0 (rank 0): Package metadata & pure domain models / protocols / exceptions
    "_version": 0,
    "_core.__init__": 0,
    "_core.models": 0,
    # L1 (rank 1): Safe I/O, ZIP archive, XML codec, UBJSON, .vstpreset, units, audio media, HTML template
    "_core.io": 1,
    "_core.archive": 1,
    "_core.xml_codec": 1,
    "_core.ubjson": 1,
    "_core.clappreset": 1,
    "_core.vstpreset": 1,
    "_core.units": 1,
    "_core.audio_media": 1,
    "_core.graph_html_template": 1,
    # L2R (rank 2): Read-only parsers, timeline, arrangement, queries, relink, routing graphs
    "_parsing.__init__": 2,
    "_parsing.timeline": 2,
    "_parsing.parser_mediapool": 2,
    "_parsing.parser_musicx": 2,
    "_parsing.parser_envelopes": 2,
    "_parsing.plugin_decoders": 2,
    "_parsing.parser_plugins": 2,
    "_parsing.parser_mixer": 2,
    "_parsing.parser_song": 2,
    "_parsing.parser": 2,
    "_parsing.arrangement": 2,
    "_parsing.queries": 2,
    "_parsing.relink": 2,
    "_parsing.graph_export": 2,
    "_parsing.graph_html": 2,
    # L2W (rank 3): Pure zero-donor synthesis writers (disjoint from L2R)
    "_writing.__init__": 3,
    "_writing.specs": 3,
    "_writing.xml_builders": 3,
    "_writing.skeleton": 3,
    # L3 (rank 4): Validated buffer & surgical archive patchers
    "_patching.__init__": 4,
    "_patching.document": 4,
    "_patching.mixer": 4,
    "_patching.musicx": 4,
    "_patching.envelopes": 4,
    "_patching.inserts": 4,
    "_patching.presets": 4,
    "_patching.mediapool": 4,
    "_patching.metadata": 4,
    "_patching.tracks": 4,
    "_patching.track_creation": 4,
    # L4 (rank 5): High-level orchestration workflows
    "patch_builder": 5,
    "writer": 5,
    "editor": 5,
    "builder": 5,
    "diagnostics": 5,
    # L5 (rank 6): Curated public facades & CLI
    "session": 6,
    "constants": 6,
    "patches": 6,
    "lowlevel": 6,
    "cli": 6,
    "__init__": 6,
}


def _resolve_module_key(candidate: str) -> str | None:
    if candidate in LAYER_RANK:
        return candidate
    if f"{candidate}.__init__" in LAYER_RANK:
        return f"{candidate}.__init__"
    return None


def _resolve_import_targets(mod: str, node: ast.AST) -> list[str]:
    pkg_parts = mod.split(".")[:-1]
    targets: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.startswith("songlib."):
                resolved = _resolve_module_key(alias.name[len("songlib.") :])
                if resolved is not None:
                    targets.append(resolved)
    elif isinstance(node, ast.ImportFrom) and node.level > 0:
        up = node.level - 1
        assert up <= len(pkg_parts), f"Relative import escapes songlib in {mod} at line {node.lineno}"
        base_parts = pkg_parts[: len(pkg_parts) - up] if up else list(pkg_parts)
        if node.module:
            cand = ".".join([*base_parts, *node.module.split(".")])
            resolved = _resolve_module_key(cand)
            if resolved is not None:
                targets.append(resolved)
            for alias in node.names:
                sub = _resolve_module_key(f"{cand}.{alias.name}")
                if sub is not None:
                    targets.append(sub)
        else:
            for alias in node.names:
                cand = ".".join([*base_parts, alias.name])
                resolved = _resolve_module_key(cand)
                if resolved is not None:
                    targets.append(resolved)
    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.startswith("songlib."):
        cand = node.module[len("songlib.") :]
        resolved = _resolve_module_key(cand)
        if resolved is not None:
            targets.append(resolved)
        for alias in node.names:
            sub = _resolve_module_key(f"{cand}.{alias.name}")
            if sub is not None:
                targets.append(sub)
    return targets


def test_songlib_is_pure_stdlib_zero_dependencies() -> None:
    """Every module in src/songlib must import only Python stdlib or songlib itself."""
    stdlib = sys.stdlib_module_names
    violations: list[str] = []
    for path in sorted(PKG_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top not in stdlib and top != "songlib":
                        violations.append(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top not in stdlib and top != "songlib":
                    violations.append(f"{rel}:{node.lineno} imports {node.module}")
    assert not violations, "Non-stdlib imports in songlib:\n" + "\n".join(violations)


def test_songlib_layer_boundaries_and_acyclic_imports() -> None:
    """Enforce 7-tier L0..L5 layering, L2R/L2W disjointness, and strict acyclicity."""
    actual = {".".join(p.relative_to(PKG_DIR).with_suffix("").parts) for p in PKG_DIR.rglob("*.py")}
    unclassified = sorted(actual - set(LAYER_RANK))
    stale = sorted(set(LAYER_RANK) - actual)
    assert not unclassified, f"Unclassified songlib modules: {unclassified}"
    assert not stale, f"Stale entries in LAYER_RANK: {stale}"

    adj: dict[str, set[str]] = defaultdict(set)
    violations: list[str] = []
    for path in sorted(PKG_DIR.rglob("*.py")):
        mod = ".".join(path.relative_to(PKG_DIR).with_suffix("").parts)
        src_rank = LAYER_RANK[mod]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            for target in _resolve_import_targets(mod, node):
                if target != mod:
                    adj[mod].add(target)
                if LAYER_RANK[target] > src_rank:
                    violations.append(
                        f"{mod} (rank {src_rank}) -> {target} (rank {LAYER_RANK[target]}) at line {getattr(node, 'lineno', 0)}"
                    )
                if mod.startswith("_writing.") and target.startswith("_parsing."):
                    violations.append(f"L2W {mod} must not import L2R {target}")
    assert not violations, "Layer boundary violations:\n" + "\n".join(violations)

    state: dict[str, int] = {}

    def _dfs(u: str) -> None:
        state[u] = 1
        for v in sorted(adj.get(u, ())):
            assert state.get(v, 0) != 1, f"Import cycle detected involving {u} -> {v}"
            if state.get(v, 0) == 0:
                _dfs(v)
        state[u] = 2

    for mod in sorted(LAYER_RANK):
        if state.get(mod, 0) == 0:
            _dfs(mod)


def test_no_cross_module_private_imports() -> None:
    """No module in src/songlib may import ``_``-prefixed symbols from another module."""
    violations: list[str] = []
    for path in sorted(PKG_DIR.rglob("*.py")):
        mod = ".".join(path.relative_to(PKG_DIR).with_suffix("").parts)
        pkg_parts = mod.split(".")[:-1]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            is_internal = node.level > 0 or (node.module is not None and node.module.startswith("songlib"))
            if not is_internal or node.module == "_version":
                continue
            up = max(0, node.level - 1)
            base_parts = (
                pkg_parts[: len(pkg_parts) - up]
                if (node.level > 0 and up)
                else (list(pkg_parts) if node.level > 0 else [])
            )
            for alias in node.names:
                if not alias.name.startswith("_") or alias.name == "__version__":
                    continue
                cand_parts = [*base_parts, *(node.module.split(".") if node.module else ()), alias.name]
                if not node.level and cand_parts and cand_parts[0] == "songlib":
                    cand_parts = cand_parts[1:]
                if _resolve_module_key(".".join(cand_parts)) is not None:
                    continue
                violations.append(
                    f"{rel}:{node.lineno} imports private symbol {alias.name!r} from {node.module or '.'!r}"
                )
    assert not violations, "Cross-module private symbol imports:\n" + "\n".join(violations)


def test_function_size_and_internal_parameter_limits() -> None:
    """Keep all songlib production functions <= 80 lines and internal helpers <= 9 params."""
    size_violations: list[str] = []
    param_violations: list[str] = []
    for path in sorted(PKG_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length > MAX_FUNCTION_LINES:
                size_violations.append(f"{rel}::{node.name} = {length} lines (max {MAX_FUNCTION_LINES})")
            if node.name.startswith("_") and not (node.name.startswith("__") and node.name.endswith("__")):
                args = node.args
                positional = [a.arg for a in args.posonlyargs + args.args]
                if positional and positional[0] in ("self", "cls"):
                    positional = positional[1:]
                total = len(positional) + len(args.kwonlyargs) + (1 if args.vararg else 0) + (1 if args.kwarg else 0)
                if total > MAX_INTERNAL_FUNCTION_PARAMS:
                    param_violations.append(
                        f"{rel}::{node.name} has {total} params (max {MAX_INTERNAL_FUNCTION_PARAMS})"
                    )
    assert not size_violations, "Functions over size ceiling:\n" + "\n".join(size_violations)
    assert not param_violations, "Internal helpers over param ceiling:\n" + "\n".join(param_violations)


def test_all_exports_sorted_and_resolvable() -> None:
    """Verify __all__ is strictly sorted, unique, and resolvable on all four public facades."""
    import songlib
    import songlib.constants
    import songlib.lowlevel
    import songlib.patches

    for mod in (songlib, songlib.constants, songlib.patches, songlib.lowlevel):
        exports = mod.__all__
        assert exports == sorted(exports), f"{mod.__name__}.__all__ is not strictly sorted"
        assert len(exports) == len(set(exports)), f"{mod.__name__}.__all__ contains duplicates"
        for name in exports:
            assert hasattr(mod, name), f"Missing export in {mod.__name__}: {name}"

    assert songlib.SongBuffer is songlib.lowlevel.SongBuffer
    assert songlib.SongSessionBuilder is songlib.patches.SongSessionBuilder
    assert songlib.__version__ == "0.2.1"
