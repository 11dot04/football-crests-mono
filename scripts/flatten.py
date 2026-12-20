#!/usr/bin/env python3
import argparse
import json
import math
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from PIL import Image

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

RGB_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", re.I)


def parse_css_fills(root: ET.Element) -> dict[str, str]:
    fills = {}
    for style in root.findall(f".//{{{SVG_NS}}}style"):
        if not style.text:
            continue
        for cls, body in re.findall(r"\.([\w-]+)\s*\{([^}]*)\}", style.text):
            m = re.search(r"fill\s*:\s*([^;}\s]+)", body)
            if m:
                fills[cls] = m.group(1)
    return fills


def get_fill(el: ET.Element, css: dict[str, str]) -> str:
    style = el.get("style", "")
    m = re.search(r"fill\s*:\s*([^;}\s]+)", style)
    if m:
        return m.group(1)
    if el.get("fill"):
        return el.get("fill")
    return css.get(el.get("class", "").strip(), "#000")


def parse_css_strokes(root: ET.Element) -> dict[str, str]:
    strokes = {}
    for style in root.findall(f".//{{{SVG_NS}}}style"):
        if not style.text:
            continue
        for cls, body in re.findall(r"\.([\w-]+)\s*\{([^}]*)\}", style.text):
            m = re.search(r"(?<![\w-])stroke\s*:\s*([^;}\s]+)", body)
            if m:
                strokes[cls] = m.group(1)
    return strokes


def get_stroke(el: ET.Element, css_strokes: dict[str, str]) -> str:
    style = el.get("style", "")
    m = re.search(r"(?<![\w-])stroke\s*:\s*([^;}\s]+)", style)
    if m:
        return m.group(1)
    if el.get("stroke"):
        return el.get("stroke")
    return css_strokes.get(el.get("class", "").strip(), "none")


def has_no_paint(value: str) -> bool:
    return value.strip().lower() in ("none", "transparent")


_COLOR_TOKEN = re.compile(r"#[0-9a-fA-F]{8}\b|#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3,4}\b|rgba?\([^)]*\)|hsla?\([^)]*\)", re.I)
_NAMED = re.compile(r"(?:fill|stroke|stop-color|color)\s*[:=]\s*[\"']?\s*([a-zA-Z]+)", re.I)
_GREYISH_NAMES = {"none", "black", "white", "transparent", "currentcolor", "inherit", "gray", "grey", "silver", "gainsboro",
                  "whitesmoke", "lightgray", "lightgrey", "darkgray", "darkgrey", "dimgray", "dimgrey", "url"}


def is_mono_source(svg_text: str) -> bool:
    """True when the drawing only uses black, white and greys (the site's own monochrome files). Those are rendered and
    thresholded as they are: every stroke, outline and opacity is then honoured, which the per-path logic cannot do."""
    low = svg_text.lower()
    if any(tag in low for tag in ("<lineargradient", "<radialgradient", "<image", "<filter", "<pattern")):
        return False
    text = re.sub(r"url\(#[^)]*\)", "", svg_text)
    text = re.sub(r"(?:xlink:)?href\s*=\s*[\"']#[^\"']*[\"']", "", text)
    text = re.sub(r"\bid\s*=\s*[\"'][^\"']*[\"']", "", text)
    for tok in _COLOR_TOKEN.findall(text):
        r, g, b = parse_rgb(tok)
        if max(r, g, b) - min(r, g, b) > 24:
            return False
    for name in _NAMED.findall(text):
        if name.lower() not in _GREYISH_NAMES and not name.lower().startswith("rgb"):
            return False
    return True


def parse_rgb(color: str) -> tuple[int, int, int]:
    c = color.strip().lower()
    if c == "white":
        return (255, 255, 255)
    if c == "black":
        return (0, 0, 0)
    if c.startswith("#"):
        h = c[1:]
        if len(h) == 3:
            return tuple(int(ch * 2, 16) for ch in h)  # type: ignore[return-value]
        if len(h) >= 6:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    m = RGB_RE.match(c)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return (0, 0, 0)


def is_white(rgb: tuple[int, int, int]) -> bool:
    return rgb[0] > 245 and rgb[1] > 245 and rgb[2] > 245


def color_dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def strip_clutter(root: ET.Element) -> None:
    for tag in ("metadata", "defs", "style"):
        for parent in root.iter():
            for child in list(parent):
                if child.tag == f"{{{SVG_NS}}}{tag}":
                    parent.remove(child)


def auto_mask(root: ET.Element, paths: list[ET.Element], css: dict[str, str], probe_size: int = 96,
              css_strokes: dict[str, str] | None = None) -> list[int]:
    """Infer keep (1) vs cutout (0) per path by tracking canvas ink state and color contrast."""
    vb = root.get("viewBox")
    w_attr = root.get("width")
    h_attr = root.get("height")

    ink: bytearray | None = None
    top_rgb: list[tuple[int, int, int] | None] = []
    bits: list[int] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        svg_p = tmp_dir / "p.svg"
        png_p = tmp_dir / "p.png"

        for p in paths:
            fill = get_fill(p, css)
            stroke = get_stroke(p, css_strokes or {})
            stroke_only = has_no_paint(fill) and not has_no_paint(stroke)
            # a path painted by its outline alone is judged by the colour of that outline
            orig_rgb = parse_rgb(stroke if stroke_only else fill)

            # Build a minimal single-path SVG to measure its exact pixel footprint
            wrapper = ET.Element(f"{{{SVG_NS}}}svg")
            if vb:
                wrapper.set("viewBox", vb)
            elif w_attr and h_attr:
                wrapper.set("width", w_attr)
                wrapper.set("height", h_attr)

            clone = ET.SubElement(wrapper, f"{{{SVG_NS}}}path", {"d": p.get("d", ""), "fill": "none" if stroke_only else "#000000"})
            if p.get("fill-rule"):
                clone.set("fill-rule", p.get("fill-rule"))  # type: ignore[arg-type]
            if not has_no_paint(stroke):
                clone.set("stroke", "#000000")
                for attr in ("stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-miterlimit"):
                    if p.get(attr):
                        clone.set(attr, p.get(attr))  # type: ignore[arg-type]

            svg_p.write_text(ET.tostring(wrapper, encoding="unicode"), encoding="utf-8")
            subprocess.run(
                ["rsvg-convert", "-w", str(probe_size), "-b", "white", str(svg_p), "-o", str(png_p)],
                check=True,
                capture_output=True,
            )

            img = Image.open(png_p).convert("L")
            data = img.tobytes()
            if ink is None:
                ink = bytearray(len(data))
                top_rgb = [None] * len(data)

            pixels = [idx for idx, val in enumerate(data) if val < 128]
            if not pixels:
                bits.append(0 if is_white(orig_rgb) else 1)
                continue

            ink_hits = sum(1 for idx in pixels if ink[idx] == 1)
            frac_ink = ink_hits / len(pixels)

            if is_white(orig_rgb):
                keep = False
            elif frac_ink < 0.45:
                # Sits mostly on empty space -> draw as ink
                keep = True
            else:
                # Sits on top of existing ink -> merge if same-hue shading, else flip to cutout
                same_hits = sum(
                    1 for idx in pixels
                    if top_rgb[idx] is not None and color_dist(orig_rgb, top_rgb[idx]) < 35.0
                )
                keep = (same_hits / len(pixels)) >= 0.35

            bits.append(1 if keep else 0)
            val_bit = 1 if keep else 0
            for idx in pixels:
                ink[idx] = val_bit
                top_rgb[idx] = orig_rgb

    return bits


def prepare_bw_svg(src: Path, mask_bits: list[int] | None) -> str:
    tree = ET.parse(src)
    root = tree.getroot()
    css = parse_css_fills(root)
    css_strokes = parse_css_strokes(root)
    strip_clutter(root)

    paths = root.findall(f".//{{{SVG_NS}}}path")
    bits = mask_bits if mask_bits is not None else auto_mask(root, paths, css, css_strokes=css_strokes)

    for i, p in enumerate(paths):
        keep = bool(bits[i]) if i < len(bits) else True
        color = "#000000" if keep else "#ffffff"
        fill, stroke = get_fill(p, css), get_stroke(p, css_strokes)
        stroke_only = has_no_paint(fill) and not has_no_paint(stroke)
        p.set("fill", "none" if stroke_only else color)
        if not has_no_paint(stroke):
            p.set("stroke", color)
        p.attrib.pop("class", None)
        p.attrib.pop("style", None)

    return ET.tostring(root, encoding="unicode")


def flatten_one(args: tuple[Path, Path, list[int] | None, Path, int]) -> tuple[str, str | None]:
    src, dst, mask_bits, svgo_cfg, size = args
    try:
        source_text = src.read_text(encoding="utf-8", errors="replace")
        # the site's own one-colour files go through as drawn; a hand-made mask always wins
        bw_svg = source_text if mask_bits is None and is_mono_source(source_text) else prepare_bw_svg(src, mask_bits)
        dst.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bw_path = tmp_dir / "bw.svg"
            png_path = tmp_dir / "bw.png"
            pbm_path = tmp_dir / "bw.pbm"
            raw_svg = tmp_dir / "traced.svg"

            bw_path.write_text(bw_svg, encoding="utf-8")

            subprocess.run(
                ["rsvg-convert", "-w", str(size), "-b", "white", str(bw_path), "-o", str(png_path)],
                check=True,
                capture_output=True,
            )

            img = Image.open(png_path).convert("L").point(lambda x: 0 if x < 128 else 255, "1")
            img.save(pbm_path)

            subprocess.run(
                ["potrace", "-s", "-o", str(raw_svg), str(pbm_path)],
                check=True,
                capture_output=True,
            )

            subprocess.run(
                ["svgo", "--config", str(svgo_cfg), str(raw_svg), "-o", str(dst)],
                check=True,
                capture_output=True,
            )

        final_svg = dst.read_text(encoding="utf-8")
        final_svg = re.sub(r"<path\b(?![^>]*fill-rule)", '<path fill-rule="evenodd"', final_svg)
        dst.write_text(final_svg, encoding="utf-8")
        return (str(src), None)
    except Exception as e:
        return (str(src), str(e))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw_dir", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--masks", type=Path, default=Path("masks.json"))
    ap.add_argument("--svgo-config", type=Path, default=Path("svgo.config.mjs"))
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    masks: dict[str, list[int]] = {}
    masks_mtime = 0.0
    if args.masks.exists():
        masks = json.loads(args.masks.read_text(encoding="utf-8"))
        masks_mtime = args.masks.stat().st_mtime

    jobs = []
    for src in sorted(args.raw_dir.rglob("*.svg")):
        rel = src.relative_to(args.raw_dir)
        key = rel.with_suffix("").as_posix()
        dst = args.out_dir / rel

        if not args.force and dst.exists():
            dst_mtime = dst.stat().st_mtime
            if dst_mtime >= src.stat().st_mtime and (key not in masks or dst_mtime >= masks_mtime):
                continue

        jobs.append((src, dst, masks.get(key), args.svgo_config.resolve(), args.size))

    print(f"Processing {len(jobs)} SVGs...")
    errors = []
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        for future in as_completed(pool.submit(flatten_one, j) for j in jobs):
            src_str, err = future.result()
            if err:
                errors.append((src_str, err))
                print(f"FAIL {src_str}: {err}")

    print(f"Done. {len(jobs) - len(errors)} succeeded, {len(errors)} failed.")
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
