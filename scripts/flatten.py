#!/usr/bin/env python3
import argparse
import json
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

WHITE_RE = re.compile(r"^(#fff(fff)?|white|rgba?\(\s*255\s*,\s*255\s*,\s*255\b)", re.I)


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


def strip_clutter(root: ET.Element) -> None:
    for tag in ("metadata", "defs", "style"):
        for parent in root.iter():
            for child in list(parent):
                if child.tag == f"{{{SVG_NS}}}{tag}":
                    parent.remove(child)


def prepare_bw_svg(src: Path, mask_bits: list[int] | None) -> str:
    tree = ET.parse(src)
    root = tree.getroot()
    css = parse_css_fills(root)
    strip_clutter(root)

    for i, p in enumerate(root.findall(f".//{{{SVG_NS}}}path")):
        orig_fill = get_fill(p, css)
        if mask_bits is not None:
            keep = bool(mask_bits[i]) if i < len(mask_bits) else True
        else:
            keep = not bool(WHITE_RE.match(orig_fill))

        color = "#000000" if keep else "#ffffff"
        p.set("fill", color)
        if p.get("stroke") and p.get("stroke") != "none":
            p.set("stroke", color)
        p.attrib.pop("class", None)
        p.attrib.pop("style", None)

    return ET.tostring(root, encoding="unicode")


def flatten_one(args: tuple[Path, Path, list[int] | None, Path, int]) -> tuple[str, str | None]:
    src, dst, mask_bits, svgo_cfg, size = args
    try:
        bw_svg = prepare_bw_svg(src, mask_bits)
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
