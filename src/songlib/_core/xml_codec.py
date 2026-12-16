"""Tolerant PreSonus XML parser and surgical text-span editor (L1)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import html
import re
import xml.etree.ElementTree as ET

from .models import SongCorruptFileError, SongValidationError

PRESONUS_X_NS = "http://presonus.com"
X_ID_ATTR = f"{{{PRESONUS_X_NS}}}id"

_PROLOG_WS_RE = re.compile(r"\s+")
_ROOT_TAG_NAME_RE = re.compile(r"<([A-Za-z_][\w.:-]*)(?=[\s/>])")
_OPEN_TAG_HEAD_RE = re.compile(r"^\s*<([A-Za-z_][\w.:-]*)")
_OPEN_TAG_ATTR_RE = re.compile(r'(\s+)([A-Za-z_][\w.:-]*)(\s*=\s*)(?:"([^"]*)"|\'([^\']*)\')')
_XML_TAG_TOKEN_RE = re.compile(
    r'<!\[CDATA\[.*?\]\]>|<!--.*?-->|<\?.*?\?>|'
    r'<(/)?([A-Za-z_][\w.:-]*)((?:\s+[A-Za-z_][\w.:-]*\s*=\s*(?:"[^"]*"|\'[^\']*\'))*\s*)(/)?>',
    re.DOTALL,
)


def _skip_xml_prolog(xml_text: str) -> int:
    """Advance past leading BOM, whitespace, ``<?...?>``, ``<!--...-->``, and ``<!DOCTYPE ...>``."""
    pos = 1 if xml_text.startswith("\ufeff") else 0
    n = len(xml_text)
    while pos < n:
        ws = _PROLOG_WS_RE.match(xml_text, pos)
        if ws is not None:
            pos = ws.end()
            continue
        if xml_text.startswith("<?", pos):
            end = xml_text.find("?>", pos + 2)
            if end < 0:
                return pos
            pos = end + 2
            continue
        if xml_text.startswith("<!--", pos):
            end = xml_text.find("-->", pos + 4)
            if end < 0:
                return pos
            pos = end + 3
            continue
        if xml_text.startswith("<!", pos):
            end = xml_text.find(">", pos + 2)
            if end < 0:
                return pos
            pos = end + 1
            continue
        break
    return pos


def inject_presonus_namespace(xml_text: str) -> str:
    """Inject ``xmlns:x`` on the root element when ``x:`` prefixes appear without a declaration."""
    if "xmlns:x=" in xml_text or "x:" not in xml_text:
        return xml_text
    pos = _skip_xml_prolog(xml_text)
    match = _ROOT_TAG_NAME_RE.match(xml_text, pos)
    if match is None:
        return xml_text
    insert_at = match.end(1)
    return f'{xml_text[:insert_at]} xmlns:x="{PRESONUS_X_NS}"{xml_text[insert_at:]}'


def parse_presonus_xml(xml_text: str, *, label: str = "XML") -> ET.Element:
    """Parse PreSonus XML tolerating undeclared ``x:`` prefixes."""
    if not xml_text or not xml_text.strip():
        raise SongCorruptFileError(f"Empty {label} document")
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        patched = inject_presonus_namespace(xml_text)
        try:
            return ET.fromstring(patched)
        except ET.ParseError as exc:
            raise SongCorruptFileError(f"Malformed {label}: {exc}") from exc


def get_xid(elem: ET.Element) -> str | None:
    """Return an element's ``x:id`` attribute regardless of namespace form."""
    return elem.attrib.get(X_ID_ATTR) or elem.attrib.get("x:id")


def by_xid(parent: ET.Element | None, xid: str) -> ET.Element | None:
    """Find the first direct child of *parent* whose ``x:id`` equals *xid*."""
    if parent is None:
        return None
    for child in parent:
        if get_xid(child) == xid:
            return child
    return None


def kids(parent: ET.Element | None, tag: str | None = None) -> list[ET.Element]:
    """Return direct children of *parent*, optionally filtered by *tag*."""
    if parent is None:
        return []
    if tag is None:
        return list(parent)
    return [c for c in parent if c.tag == tag]


def walk(root: ET.Element | None, tag: str | None = None) -> Iterator[ET.Element]:
    """Yield *root* and all descendants, optionally filtered by *tag*."""
    if root is None:
        return
    if tag is None:
        yield from root.iter()
    else:
        yield from root.iter(tag)


def find_balanced_blocks(xml_text: str, tag: str) -> list[tuple[int, int, str]]:
    """Locate top-level balanced ``<tag ...>...</tag>`` or ``<tag .../>`` blocks as ``(start, end, open_tag)``."""
    return _find_blocks_by_tag(xml_text, tag, include_nested=False)


def find_all_balanced_blocks(xml_text: str, tag: str) -> list[tuple[int, int, str]]:
    """Locate balanced ``<tag ...>...</tag>`` or ``<tag .../>`` blocks at all nesting depths."""
    return _find_blocks_by_tag(xml_text, tag, include_nested=True)


def _find_blocks_by_tag(xml_text: str, tag: str, *, include_nested: bool) -> list[tuple[int, int, str]]:
    results: list[tuple[int, int, str]] = []
    stack: list[tuple[int, str]] = []
    for m in _XML_TAG_TOKEN_RE.finditer(xml_text):
        tname = m.group(2)
        if tname != tag:
            continue
        is_close = bool(m.group(1))
        is_self = bool(m.group(4))
        if is_self:
            if include_nested or not stack:
                results.append((m.start(), m.end(), m.group(0)))
        elif is_close:
            if stack:
                start_pos, open_tag = stack.pop()
                if include_nested or not stack:
                    results.append((start_pos, m.end(), open_tag))
        else:
            stack.append((m.start(), m.group(0)))
    results.sort(key=lambda item: (item[0], item[1]))
    return results


def iter_direct_child_blocks(
    block_text: str,
    open_tag: str,
    tag_filter: str | frozenset[str] | set[str] | None = None,
) -> list[tuple[int, int, str, str]]:
    """Return ``(start, end, tag_name, child_open_tag)`` for direct child elements of *block_text*."""
    if open_tag.endswith("/>"):
        return []
    inner_start = len(open_tag)
    close_idx = block_text.rfind("</")
    if close_idx < inner_start:
        return []
    inner = block_text[inner_start:close_idx]
    want: set[str] | frozenset[str] | None = (
        frozenset({tag_filter}) if isinstance(tag_filter, str) else tag_filter
    )
    results: list[tuple[int, int, str, str]] = []
    depth = 0
    open_at_zero: tuple[int, str, str] | None = None
    for m in _XML_TAG_TOKEN_RE.finditer(inner):
        tname = m.group(2)
        if tname is None:
            continue
        is_close = bool(m.group(1))
        is_self = bool(m.group(4))
        if is_self:
            if depth == 0 and (want is None or tname in want):
                results.append((inner_start + m.start(), inner_start + m.end(), tname, m.group(0)))
        elif is_close:
            if depth > 0:
                depth -= 1
                if depth == 0 and open_at_zero is not None:
                    s_pos, o_name, o_tag = open_at_zero
                    open_at_zero = None
                    if want is None or o_name in want:
                        results.append((inner_start + s_pos, inner_start + m.end(), o_name, o_tag))
        else:
            if depth == 0:
                open_at_zero = (m.start(), tname, m.group(0))
            depth += 1
    return results


def _iter_open_tag_attrs(tag_text: str) -> Iterator[tuple[int, int, str, str, str, str]]:
    """Yield ``(start, end, prefix, name, quote_char, raw_value)`` for genuine XML tag attributes."""
    head = _OPEN_TAG_HEAD_RE.match(tag_text)
    if head is None:
        return
    pos = head.end()
    while pos < len(tag_text):
        m = _OPEN_TAG_ATTR_RE.match(tag_text, pos)
        if m is None:
            break
        q = '"' if m.group(4) is not None else "'"
        raw_val = m.group(4) if m.group(4) is not None else m.group(5)
        yield m.start(), m.end(), m.group(1) + m.group(2) + m.group(3), m.group(2), q, raw_val
        pos = m.end()


def extract_xml_attr(tag_text: str, attr: str) -> str | None:
    """Extract and XML-unescape an attribute value from a single XML opening tag string."""
    for _s, _e, _prefix, name, _q, raw in _iter_open_tag_attrs(tag_text):
        if name == attr:
            return html.unescape(raw)
    return None


def xml_escape_attr(value: str, *, quote_char: str = '"') -> str:
    """Escape *value* for safe inclusion inside a quoted XML attribute."""
    out = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if quote_char == "'":
        return out.replace("'", "&apos;")
    return out.replace('"', "&quot;")


def set_xml_attr(tag_text: str, attr: str, value: str | None) -> str:
    """Set or remove *attr* on a single opening/self-closing XML tag without disturbing siblings."""
    for start, end, prefix, name, q, _raw in _iter_open_tag_attrs(tag_text):
        if name == attr:
            if value is None:
                return tag_text[:start] + tag_text[end:]
            return f"{tag_text[:start]}{prefix}{q}{xml_escape_attr(value, quote_char=q)}{q}{tag_text[end:]}"
    if value is None:
        return tag_text
    escaped = xml_escape_attr(value)
    if tag_text.endswith("/>"):
        return f'{tag_text[:-2]} {attr}="{escaped}"/>'
    if tag_text.endswith(">"):
        return f'{tag_text[:-1]} {attr}="{escaped}">'
    raise SongValidationError(f"Malformed XML tag fragment: {tag_text[:60]!r}")


def expand_self_closing_block(open_tag: str, child_xml: str, close_indent: str = "") -> str:
    """Expand a self-closing ``<Tag .../>`` into ``<Tag ...>\\r\\n{child_xml}{close_indent}</Tag>``."""
    head = _OPEN_TAG_HEAD_RE.match(open_tag)
    if head is None or not open_tag.endswith("/>"):
        raise SongValidationError(f"Expected self-closing XML tag, got: {open_tag[:60]!r}")
    tag_name = head.group(1)
    return f"{open_tag[:-2]}>\r\n{child_xml}{close_indent}</{tag_name}>"


def coalesce_spans(edits: Sequence[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Drop spans completely contained inside a wider outer span (sorted by start ascending)."""
    ordered = sorted(edits, key=lambda item: (item[0], -item[1]))
    kept: list[tuple[int, int, str]] = []
    for span in ordered:
        if kept and span[0] >= kept[-1][0] and span[1] <= kept[-1][1]:
            continue
        kept.append(span)
    return kept


def replace_spans(text: str, edits: Sequence[tuple[int, int, str]]) -> str:
    """Apply non-overlapping ``(start, end, replacement)`` edits from right to left."""
    ordered = sorted(edits, key=lambda item: (item[0], item[1]))
    for prev, curr in zip(ordered, ordered[1:], strict=False):
        if prev[1] > curr[0]:
            raise SongValidationError(f"Overlapping XML span edits: {prev[:2]} vs {curr[:2]}")
    buf = text
    for start, end, replacement in reversed(ordered):
        buf = buf[:start] + replacement + buf[end:]
    return buf


def pretty_xml(xml_text: str) -> str:
    """Return deterministically formatted XML text for human inspection and diffing."""
    root = parse_presonus_xml(xml_text)
    ET.register_namespace("x", PRESONUS_X_NS)
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode")
