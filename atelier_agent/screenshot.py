"""Lightweight browserless HTML/CSS/SVG screenshot renderer powered by blitz-py."""

from __future__ import annotations

import base64
import io
import json
import re
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from PIL import Image

MIN_WIDTH = 200
MAX_WIDTH = 2000
DEFAULT_WIDTH = 1200
MIN_HEIGHT = 100
MAX_HEIGHT = 4000
DEFAULT_HEIGHT = 900
MIN_SCALE = 0.5
MAX_SCALE = 2.0
DEFAULT_SCALE = 1.0

MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_RESOURCE_FILES = 200
MAX_RESOURCE_FILE_BYTES = 5 * 1024 * 1024
MAX_RESOURCES_TOTAL_BYTES = 20 * 1024 * 1024
MAX_PNG_BYTES = 4 * 1024 * 1024
MAX_TRACKED_ELEMENTS = 1500
# Sites publish under /<site-name>/, so pages render from a subpath: root-absolute links fail here like they do live.
SITE_PREFIX = "/site/"

_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_SKIP_SUBTREE_TAGS = frozenset({"head", "script", "style", "template", "svg", "noscript", "title"})
_SKIP_ID_TAGS = frozenset(
    {"html", "head", "body", "meta", "link", "br", "hr", "wbr", "col", "colgroup", "source", "track", "param", "area", "base"}
)
_LANDMARK_TAGS = frozenset({"header", "nav", "main", "footer", "h1", "h2"})
_BAD_PATH_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')
_REMOTE_LINK_RE = re.compile(r"""<link\b[^>]*\bhref\s*=\s*["']?\s*(?:https?:)?//[^>]*>""", re.IGNORECASE)
_SVG_START_RE = re.compile(r"^\s*(?:<\?xml[^>]*>\s*)?(?:<!--[\s\S]*?-->\s*)*<svg[\s>]", re.IGNORECASE)


@dataclass
class _TrackedNode:
    index: int
    el_id: str
    tag: str
    ancestors: frozenset[int]
    text_parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self.text_parts).split())[:40]


class _LayoutInstrumenter(HTMLParser):
    """Inject temporary ids on a shadow HTML copy so Blitz can report laid-out element boxes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.nodes: list[_TrackedNode] = []
        self._stack: list[tuple[str, int | None]] = []
        self._skip_tag: str | None = None
        self._skip_depth = 0
        self._used_ids: set[str] = set()
        self._seq = 0

    def _current_node_index(self) -> int | None:
        for _, idx in reversed(self._stack):
            if idx is not None:
                return idx
        return None

    def _ancestor_indices(self) -> frozenset[int]:
        return frozenset(idx for _, idx in self._stack if idx is not None)

    def _alloc_id(self) -> str:
        while True:
            cand = f"__nib_m{self._seq}"
            self._seq += 1
            if cand not in self._used_ids:
                self._used_ids.add(cand)
                return cand

    def _handle_open(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        low = tag.lower()
        raw = self.get_starttag_text() or f"<{tag}>"
        if self._skip_tag is not None:
            self.out.append(raw)
            if not self_closing and low == self._skip_tag:
                self._skip_depth += 1
            return
        if low in _SKIP_SUBTREE_TAGS:
            self.out.append(raw)
            if not self_closing and low not in _VOID_TAGS:
                self._skip_tag = low
                self._skip_depth = 1
            return

        node_idx: int | None = None
        if low not in _SKIP_ID_TAGS and len(self.nodes) < MAX_TRACKED_ELEMENTS:
            existing_id: str | None = None
            for k, v in attrs:
                if k.lower() == "id" and v and v.strip():
                    existing_id = v.strip()
                    break
            if existing_id is not None:
                self._used_ids.add(existing_id)
                el_id = existing_id
                self.out.append(raw)
            else:
                el_id = self._alloc_id()
                if raw.endswith("/>"):
                    self.out.append(f'{raw[:-2]} id="{el_id}"/>')
                elif raw.endswith(">"):
                    self.out.append(f'{raw[:-1]} id="{el_id}">')
                else:
                    self.out.append(raw)
            node_idx = len(self.nodes)
            self.nodes.append(_TrackedNode(node_idx, el_id, low, self._ancestor_indices()))
        else:
            self.out.append(raw)

        if not self_closing and low not in _VOID_TAGS:
            self._stack.append((low, node_idx))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_open(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_open(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        self.out.append(f"</{tag}>")
        if self._skip_tag is not None:
            if low == self._skip_tag:
                self._skip_depth -= 1
                if self._skip_depth <= 0:
                    self._skip_tag = None
                    self._skip_depth = 0
            return
        for pos in range(len(self._stack) - 1, -1, -1):
            if self._stack[pos][0] == low:
                del self._stack[pos:]
                break

    def handle_data(self, data: str) -> None:
        self.out.append(data)
        if self._skip_tag is None and data.strip():
            idx = self._current_node_index()
            if idx is not None and len(self.nodes[idx].text_parts) < 8:
                self.nodes[idx].text_parts.append(data.strip()[:60])

    def handle_entityref(self, name: str) -> None:
        self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self.out.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self.out.append(f"<?{data}>")

    def unknown_decl(self, data: str) -> None:
        self.out.append(f"<![{data}]>")


def _validate_rel_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/").lstrip("/")
    parts = cleaned.split("/")
    if not cleaned or len(cleaned) > 240 or any(not p or p in (".", "..") or _BAD_PATH_CHARS.search(p) for p in parts):
        raise ValueError(f"invalid relative path: {raw}")
    return "/".join(parts)


def _load_workspace_resources(root_dir: str) -> tuple[Path, dict[str, bytes]]:
    root = Path(root_dir).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"workspace directory not found: {root_dir}")

    resources: dict[str, bytes] = {}
    total_bytes = 0
    file_count = 0

    def walk(current: Path) -> None:
        nonlocal total_bytes, file_count
        for entry in sorted(current.iterdir(), key=lambda p: p.name):
            if entry.name.startswith(".") or entry.name == "node_modules":
                continue
            if entry.is_symlink():
                continue
            if entry.is_dir():
                walk(entry)
            elif entry.is_file():
                if file_count >= MAX_RESOURCE_FILES:
                    return
                size = entry.stat().st_size
                if size > MAX_RESOURCE_FILE_BYTES or total_bytes + size > MAX_RESOURCES_TOTAL_BYTES:
                    continue
                rel = entry.relative_to(root).as_posix()
                data = entry.read_bytes()
                resources[f"{SITE_PREFIX}{rel}"] = data
                total_bytes += len(data)
                file_count += 1

    walk(root)
    return root, resources


def _wrap_svg_if_needed(markup: str, is_svg_file: bool) -> str:
    if not is_svg_file and not _SVG_START_RE.match(markup):
        return markup
    return (
        "<!doctype html><html><head><style>"
        "html,body{margin:0;padding:0;width:100%;height:100%;display:flex;align-items:center;justify-content:center;}"
        "svg{max-width:100%;max-height:100%;display:block;}"
        "</style></head><body>"
        f"{markup}"
        "</body></html>"
    )


def _node_label(node: _TrackedNode) -> str:
    id_part = "" if node.el_id.startswith("__nib_m") else f"#{node.el_id}"
    txt = node.text
    return f'{node.tag}{id_part} "{txt}"' if txt else f"{node.tag}{id_part}"


def _measure_layout(
    blitz_py: Any,
    html: str,
    *,
    width: int,
    measure_height: int,
    color_scheme: str,
    background: str,
    base_url: str,
    resources: dict[str, bytes] | None,
) -> dict[str, Any]:
    parser = _LayoutInstrumenter()
    parser.feed(html)
    parser.close()
    instrumented = "".join(parser.out)

    tpl = blitz_py.Template(
        instrumented,
        width=width,
        height=measure_height,
        color_scheme=color_scheme,
        background=background,
        base_url=base_url,
        resources=resources or None,
        allow_file_urls=False,
    )
    boxes: dict[str, tuple[float, float, float, float]] = tpl.boxes()

    max_bottom = 0.0
    overflow_hits: list[tuple[float, str]] = []
    text_rects: list[tuple[_TrackedNode, tuple[float, float, float, float]]] = []
    landmarks: list[tuple[float, str]] = []

    for node in parser.nodes:
        rect = boxes.get(node.el_id)
        if rect is None:
            continue
        x, y, w, h = rect
        if w <= 1.0 or h <= 1.0:
            continue
        bottom = y + h
        right = x + w
        if bottom > max_bottom:
            max_bottom = bottom
        if right > width + 1.5:
            overflow_hits.append((right, f"{_node_label(node)} right={round(right)}px"))
        if node.text and right > 0 and bottom > 0:
            inset = h * 0.2
            text_rects.append((node, (x, y + inset, right, bottom - inset)))
        if node.tag in _LANDMARK_TAGS:
            landmarks.append((y, f"{_node_label(node)}: y{round(y)}..{round(bottom)}"))

    overflow_hits.sort(key=lambda item: -item[0])
    seen_overflow: list[str] = []
    for _, label in overflow_hits:
        if label not in seen_overflow:
            seen_overflow.append(label)
        if len(seen_overflow) >= 5:
            break

    collisions: list[list[str]] = []
    n_text = len(text_rects)
    for i in range(n_text):
        node_a, a = text_rects[i]
        for j in range(i + 1, n_text):
            node_b, b = text_rects[j]
            if node_a.index in node_b.ancestors or node_b.index in node_a.ancestors:
                continue
            if a[0] < b[2] - 1.0 and b[0] < a[2] - 1.0 and a[1] < b[3] - 1.0 and b[1] < a[3] - 1.0:
                collisions.append([_node_label(node_a), _node_label(node_b)])
                if len(collisions) >= 10:
                    break
        if len(collisions) >= 10:
            break

    landmarks.sort(key=lambda item: item[0])
    return {
        "content_height": round(max_bottom),
        "overflow_x": bool(seen_overflow),
        "overflow_elements": seen_overflow,
        "collisions": collisions,
        "landmarks": [label for _, label in landmarks[:10]],
    }


def _clamp_png(png_bytes: bytes, *, max_pixel_height: int | None) -> tuple[bytes, int, int, bool]:
    cropped = False
    with Image.open(io.BytesIO(png_bytes)) as im:
        w, h = im.size
        work = im
        if max_pixel_height is not None and h > max_pixel_height:
            work = im.crop((0, 0, w, max_pixel_height))
            h = max_pixel_height
            cropped = True
        if cropped or len(png_bytes) > MAX_PNG_BYTES:
            buf = io.BytesIO()
            work.save(buf, format="PNG", optimize=True)
            out = buf.getvalue()
            if len(out) > MAX_PNG_BYTES:
                ratio = (MAX_PNG_BYTES / len(out)) ** 0.5 * 0.9
                new_w = max(1, int(w * ratio))
                new_h = max(1, int(h * ratio))
                resized = work.resize((new_w, new_h), Image.Resampling.LANCZOS)
                buf2 = io.BytesIO()
                resized.save(buf2, format="PNG", optimize=True)
                return buf2.getvalue(), new_w, new_h, cropped
            return out, w, h, cropped
        return png_bytes, w, h, cropped


def render_screenshot(
    *,
    html: str | None = None,
    root_dir: str | None = None,
    path: str | None = None,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    full_page: bool = False,
    scale: float = DEFAULT_SCALE,
    color_scheme: str = "light",
    background: str = "#ffffff",
) -> dict[str, Any]:
    """Render HTML/SVG from inline text or a local workspace directory to PNG + layout metrics."""
    try:
        import blitz_py
    except ImportError as exc:
        raise RuntimeError(
            "blitz-py is not installed; install dependencies with `pip install -r requirements.txt`"
        ) from exc

    if not isinstance(width, int) or width < MIN_WIDTH or width > MAX_WIDTH:
        raise ValueError(f"width must be an integer between {MIN_WIDTH} and {MAX_WIDTH}")
    if not isinstance(height, int) or height < MIN_HEIGHT or height > MAX_HEIGHT:
        raise ValueError(f"height must be an integer between {MIN_HEIGHT} and {MAX_HEIGHT}")
    if not isinstance(scale, (int, float)) or scale < MIN_SCALE or scale > MAX_SCALE:
        raise ValueError(f"scale must be between {MIN_SCALE} and {MAX_SCALE}")
    if color_scheme not in ("light", "dark"):
        raise ValueError("color_scheme must be 'light' or 'dark'")
    if html is None and root_dir is None:
        raise ValueError("provide either html or a file inside a site/workspace")

    resources: dict[str, bytes] | None = None
    entry_rel = "index.html"
    if root_dir is not None:
        real_root, resources = _load_workspace_resources(root_dir)
        if html is None:
            entry_rel = _validate_rel_path(path or "index.html")
            target = (real_root / entry_rel)
            if target.is_symlink():
                raise ValueError(f"invalid file path: {entry_rel}")
            resolved = target.resolve(strict=False)
            if not resolved.is_relative_to(real_root) or not resolved.is_file():
                raise ValueError(f"no file named {entry_rel}")
            if resolved.stat().st_size > MAX_HTML_BYTES:
                raise ValueError(f"{entry_rel} exceeds {MAX_HTML_BYTES} bytes")
            html = resolved.read_text(encoding="utf-8", errors="replace")

    assert html is not None
    if len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise ValueError(f"html exceeds {MAX_HTML_BYTES} bytes")

    markup = _REMOTE_LINK_RE.sub("", _wrap_svg_if_needed(html, is_svg_file=entry_rel.lower().endswith(".svg")))
    base_url = f"http://site.local{SITE_PREFIX}{entry_rel}"

    def render(render_height: int | None) -> bytes:
        return blitz_py.render_png(
            markup,
            width=width,
            height=render_height,
            scale=float(scale),
            color_scheme=color_scheme,
            background=background,
            base_url=base_url,
            resources=resources or None,
            allow_file_urls=False,
        )

    too_tall = False
    if full_page:
        try:
            png_bytes = render(None)
        except ValueError:
            # Blitz refuses auto heights past its output limit; capture the top MAX_HEIGHT px instead.
            png_bytes = render(MAX_HEIGHT)
            too_tall = True
    else:
        png_bytes = render(height)
    max_px_h = int(MAX_HEIGHT * float(scale)) if full_page else None
    png_bytes, out_w, out_h, cropped = _clamp_png(png_bytes, max_pixel_height=max_px_h)
    cropped = cropped or too_tall

    metrics: dict[str, Any]
    try:
        measure_h = min(MAX_HEIGHT, max(height, round(out_h / float(scale))))
        metrics = _measure_layout(
            blitz_py,
            markup,
            width=width,
            measure_height=measure_h,
            color_scheme=color_scheme,
            background=background,
            base_url=base_url,
            resources=resources,
        )
    except Exception as exc:
        metrics = {
            "content_height": round(out_h / float(scale)),
            "overflow_x": False,
            "overflow_elements": [],
            "collisions": [],
            "landmarks": [],
            "measurement_error": str(exc),
        }

    return {
        "mime_type": "image/png",
        "data_base64": base64.b64encode(png_bytes).decode("ascii"),
        "width": out_w,
        "height": out_h,
        "viewport_width": width,
        "viewport_height": round(out_h / float(scale)) if full_page else height,
        "full_page": full_page,
        "cropped": cropped,
        "bytes": len(png_bytes),
        **metrics,
    }


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        result = render_screenshot(
            html=payload.get("html"),
            root_dir=payload.get("root_dir"),
            path=payload.get("path"),
            width=payload.get("width", DEFAULT_WIDTH),
            height=payload.get("height", DEFAULT_HEIGHT),
            full_page=bool(payload.get("full_page", False)),
            scale=payload.get("scale", DEFAULT_SCALE),
            color_scheme=payload.get("color_scheme", "light"),
            background=payload.get("background", "#ffffff"),
        )
    except Exception as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
