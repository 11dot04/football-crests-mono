import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import flatten  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HAVE_TOOLS = all(shutil.which(t) for t in ("rsvg-convert", "potrace", "svgo"))

# a black disc with a white ring cut out of it, and inside that two details drawn as outlines only (no fill)
MONO_WITH_STROKES = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
  <path d="M100 10a90 90 0 1 0 .01 0z" fill="#000"/>
  <path d="M100 40a60 60 0 1 0 .01 0z" fill="#fff"/>
  <path d="M100 60a40 40 0 1 0 .01 0z" fill="none" stroke="#000" stroke-width="8"/>
  <path d="M70 100h60" fill="none" stroke="#000" stroke-width="10"/>
</svg>"""

# a blue disc with a gold ring and a gold bar drawn as outlines only
COLOUR_WITH_STROKES = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
  <path d="M100 10a90 90 0 1 0 .01 0z" fill="#1a3fa0"/>
  <path d="M100 60a40 40 0 1 0 .01 0z" fill="none" stroke="#e0b030" stroke-width="10"/>
  <path d="M60 100h80" fill="none" stroke="#e0b030" stroke-width="8"/>
</svg>"""


def flatten_to_pixels(svg_text: str, size: int = 200):
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src, dst, png = tmp / "in.svg", tmp / "out.svg", tmp / "out.png"
        src.write_text(svg_text)
        _, err = flatten.flatten_one((src, dst, None, (ROOT / "svgo.config.mjs").resolve(), 512))
        if err:
            raise AssertionError(err)
        subprocess.run(["rsvg-convert", "-w", str(size), "-b", "white", str(dst), "-o", str(png)], check=True)
        return Image.open(png).convert("L").point(lambda v: 0 if v < 128 else 255)


class MonoDetection(unittest.TestCase):
    def test_black_white_and_grey_is_mono(self):
        self.assertTrue(flatten.is_mono_source(MONO_WITH_STROKES))
        self.assertTrue(flatten.is_mono_source('<svg><path d="M0 0" fill="#333"/><path d="M1 1" stroke="gray"/></svg>'))
        self.assertTrue(flatten.is_mono_source('<svg><path d="M0 0" style="fill:rgb(40,40,40)"/><g fill="currentColor"/></svg>'))
        self.assertTrue(flatten.is_mono_source('<svg><path d="M0 0"/></svg>'))  # no colour at all: black

    def test_colour_is_not_mono(self):
        self.assertFalse(flatten.is_mono_source(COLOUR_WITH_STROKES))
        self.assertFalse(flatten.is_mono_source('<svg><path d="M0 0" fill="rgb(200,30,30)"/></svg>'))
        self.assertFalse(flatten.is_mono_source('<svg><path d="M0 0" style="fill:#d4af37"/></svg>'))
        self.assertFalse(flatten.is_mono_source('<svg><path d="M0 0" fill="red"/></svg>'))
        self.assertFalse(flatten.is_mono_source('<svg><defs><linearGradient id="g"/></defs><path d="M0 0" fill="url(#g)"/></svg>'))
        self.assertFalse(flatten.is_mono_source('<svg><image href="x.png"/></svg>'))

    def test_ids_that_look_like_colours_do_not_count(self):
        self.assertTrue(flatten.is_mono_source('<svg><clipPath id="add"><path d="M0 0"/></clipPath><g clip-path="url(#add)" fill="#000"/></svg>'))


@unittest.skipUnless(HAVE_TOOLS, "needs rsvg-convert, potrace and svgo")
class Flattening(unittest.TestCase):
    def test_outlines_survive_in_a_mono_source(self):
        """The old flattener filled every unfilled path solid: a crest's outlined lion became a black disc."""
        img = flatten_to_pixels(MONO_WITH_STROKES)
        self.assertEqual(img.getpixel((100, 20)), 0)     # the black rim
        self.assertEqual(img.getpixel((100, 50)), 255)   # the white ring cut out of it
        self.assertEqual(img.getpixel((100, 60)), 0)     # the outline
        self.assertEqual(img.getpixel((100, 78)), 255)   # inside the outline: empty, not filled
        self.assertEqual(img.getpixel((100, 100)), 0)    # the bar

    def test_outlines_in_a_colour_source_are_judged_by_their_colour(self):
        img = flatten_to_pixels(COLOUR_WITH_STROKES)
        self.assertEqual(img.getpixel((100, 25)), 0)     # the blue field is ink
        self.assertEqual(img.getpixel((100, 60)), 255)   # a gold outline on blue is knocked out
        self.assertEqual(img.getpixel((100, 100)), 255)  # so is the gold bar


if __name__ == "__main__":
    unittest.main()
