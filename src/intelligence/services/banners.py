"""Topic banners: a strict SVG sanitizer and banner selection.

Model output is parsed and re-serialised from a whitelist of elements and
attributes; nothing passes through verbatim. No scripts, event handlers,
foreignObject, images, text, CSS rules or external references survive.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

import psycopg

from intelligence.db.repo import audit
from intelligence.services import GateError

MAX_BYTES = 400_000
MAX_ELEMENTS = 6000
MAX_DEPTH = 24
VIEWBOX = "0 0 1600 400"

ELEMENTS = {
    "svg", "g", "defs", "symbol", "use", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "linearGradient", "radialGradient", "stop", "pattern", "clipPath", "mask", "filter",
    "feTurbulence", "feDisplacementMap", "feGaussianBlur", "feColorMatrix", "feBlend", "feComposite",
    "feOffset", "feFlood", "feMerge", "feMergeNode", "feMorphology", "feDropShadow", "feComponentTransfer",
    "feFuncR", "feFuncG", "feFuncB", "feFuncA", "feSpecularLighting", "feDiffuseLighting", "fePointLight",
    "feDistantLight", "feTile",
}
ATTRS = {
    # identity and structure
    "id", "class", "transform", "viewBox", "preserveAspectRatio", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy",
    "r", "rx", "ry", "fx", "fy", "fr", "width", "height", "d", "points", "pathLength", "href",
    # paint
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit", "opacity", "color",
    "clip-path", "clip-rule", "mask", "filter", "mix-blend-mode", "isolation", "paint-order",
    "vector-effect", "shape-rendering", "visibility", "display", "style",
    # gradients, patterns, clip/mask units
    "offset", "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "spreadMethod",
    "patternUnits", "patternContentUnits", "patternTransform", "clipPathUnits", "maskUnits", "maskContentUnits",
    # filters
    "filterUnits", "primitiveUnits", "in", "in2", "result", "type", "values", "baseFrequency", "numOctaves",
    "seed", "stitchTiles", "scale", "xChannelSelector", "yChannelSelector", "stdDeviation", "edgeMode", "mode",
    "operator", "k1", "k2", "k3", "k4", "dx", "dy", "flood-color", "flood-opacity", "radius",
    "tableValues", "slope", "intercept", "amplitude", "exponent", "surfaceScale", "specularConstant",
    "specularExponent", "diffuseConstant", "lighting-color", "azimuth", "elevation", "z",
    "color-interpolation-filters",
}
STYLE_PROPS = {"fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
               "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "opacity", "mix-blend-mode",
               "stop-color", "stop-opacity", "flood-color", "flood-opacity", "isolation", "filter", "clip-path",
               "mask", "paint-order", "display", "visibility", "color", "lighting-color"}
_URL = re.compile(r"url\(\s*([^)]*)\)", re.I)
_SAFE_REF = re.compile(r"^['\"]?#[A-Za-z_][\w.\-:]*['\"]?$")
_BAD = re.compile(r"javascript:|data:|expression\s*\(|@import|\\|<|>", re.I)


class SvgRejected(ValueError):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_value(name: str, value: str) -> str | None:
    value = value.strip()
    if len(value) > 20_000 or _BAD.search(value):
        return None
    if name != "style":
        for ref in _URL.findall(value):
            if not _SAFE_REF.match(ref.strip()):
                return None
    if name == "href" and not re.fullmatch(r"#[A-Za-z_][\w.\-:]*", value):
        return None
    if name == "style":
        kept = []
        for decl in value.split(";"):
            if ":" not in decl:
                continue
            prop, val = (p.strip() for p in decl.split(":", 1))
            if prop.lower() in STYLE_PROPS and _clean_value(prop, val) is not None:
                kept.append(f"{prop}:{val}")
        return ";".join(kept) or None
    return value


def sanitize_svg(raw: str, viewbox: str = VIEWBOX) -> str:
    """Return a safe, self-contained SVG with the given viewBox (1600×400 banners by default), or raise SvgRejected."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```\w*\s*|\s*```$", "", raw)
    if len(raw.encode()) > MAX_BYTES:
        raise SvgRejected(f"SVG larger than {MAX_BYTES // 1000} kB")
    if re.search(r"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet", raw, re.I):
        raise SvgRejected("DOCTYPE, entities and stylesheets are not allowed")
    raw = re.sub(r"^<\?xml[^>]*\?>", "", raw).strip()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise SvgRejected(f"not well-formed XML: {e}") from e
    if _local(root.tag) != "svg":
        raise SvgRejected("root element must be <svg>")

    count = 0
    dropped: set[str] = set()

    def emit(el: ET.Element, depth: int) -> str:
        nonlocal count
        tag = _local(el.tag)
        if tag not in ELEMENTS:
            dropped.add(tag)
            return ""
        count += 1
        if count > MAX_ELEMENTS or depth > MAX_DEPTH:
            raise SvgRejected("SVG too complex")
        attrs: dict[str, str] = {}
        for k, v in el.attrib.items():
            name = _local(k)
            if name.lower().startswith("on") or name not in ATTRS:
                continue
            clean = _clean_value(name, v)
            if clean is not None:
                attrs[name] = clean
        if depth == 0:
            attrs = {k: v for k, v in attrs.items() if k not in ("width", "height", "x", "y", "style")}
            attrs["viewBox"] = viewbox
            attrs["preserveAspectRatio"] = "xMidYMid slice"
        inner = "".join(emit(c, depth + 1) for c in el)
        head = (' xmlns="http://www.w3.org/2000/svg"' if depth == 0 else "") + "".join(
            f" {k}={quoteattr(v)}" for k, v in attrs.items())
        return f"<{tag}{head}>{inner}</{tag}>" if inner else f"<{tag}{head}/>"

    out = emit(root, 0)
    drawn = sum(1 for el in root.iter() if _local(el.tag) in
                {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use"})
    if drawn < 3:
        raise SvgRejected("SVG draws almost nothing")
    return out


# --------------------------------------------------------------------------- selection

def history(conn: psycopg.Connection, topic_id: UUID) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, style_key, renderer, alt, brief, prompt, model, created_at FROM topic_banner "
                        "WHERE topic_id = %s ORDER BY created_at DESC", (topic_id,)).fetchall()


def recent_styles(conn: psycopg.Connection, topic_id: UUID, n: int = 5) -> list[str]:
    return [r["style_key"] for r in conn.execute(
        "SELECT style_key FROM topic_banner WHERE topic_id = %s ORDER BY created_at DESC LIMIT %s",
        (topic_id, n))]


def styles_in_use(conn: psycopg.Connection, workspace_id: str, except_topic: UUID | None = None) -> list[str]:
    return [r["style_key"] for r in conn.execute(
        """SELECT b.style_key FROM topic t JOIN topic_banner b ON b.id = t.banner_id
           WHERE t.workspace_id = %s AND t.id IS DISTINCT FROM %s""", (workspace_id, except_topic))]


def select(conn: psycopg.Connection, topic_id: UUID, banner_id: UUID, actor: str = "owner") -> None:
    ok = conn.execute("SELECT 1 FROM topic_banner WHERE id = %s AND topic_id = %s", (banner_id, topic_id)).fetchone()
    if ok is None:
        raise GateError("banner does not belong to this topic")
    conn.execute("UPDATE topic SET banner_id = %s, updated_at = now() WHERE id = %s", (banner_id, topic_id))
    audit(conn, actor, "topic.banner_selected", "topic", topic_id, banner_id=str(banner_id))


def set_lock(conn: psycopg.Connection, topic_id: UUID, locked: bool, actor: str = "owner") -> None:
    n = conn.execute("UPDATE topic SET banner_locked = %s WHERE id = %s", (locked, topic_id)).rowcount
    if not n:
        raise GateError("topic not found")
    audit(conn, actor, "topic.banner_locked" if locked else "topic.banner_unlocked", "topic", topic_id)


def store(conn: psycopg.Connection, topic_id: UUID, *, style_key: str, svg: str | None = None,
          image: bytes | None = None, prompt: str | None = None, brief: str, alt: str, model: str | None,
          job_id: UUID | None, make_current: bool = True) -> UUID:
    """Save a sanitised SVG or a re-encoded WebP banner; it becomes current unless the topic's banner is locked."""
    if (svg is None) == (image is None):
        raise ValueError("a banner is either an SVG or an image")
    renderer, image_type = ("svg", None) if image is None else ("image", "image/webp")
    bid = conn.execute(
        """INSERT INTO topic_banner (topic_id, style_key, renderer, svg, image, image_type, prompt, brief, alt,
                                     model, job_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (topic_id, style_key, renderer, svg, image, image_type, prompt, brief, alt, model, job_id)).fetchone()["id"]
    if make_current:
        conn.execute("UPDATE topic SET banner_id = %s, updated_at = now() WHERE id = %s AND NOT banner_locked",
                     (bid, topic_id))
    return bid
