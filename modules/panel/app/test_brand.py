"""Tests for brand.py (logo from an operator-supplied SVG). Only made-up shapes here: the official
logo file is never part of the repository."""
import os
import tempfile
import unittest

import brand

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="10 20 100 40">'
       '<defs><style>.a{fill:#FA582D}.b { fill: #141414; }</style><linearGradient id="g"/></defs>'
       '<g class="b"><path d="M10 20h10v10h-10z"/><rect class="a" x="30" y="20" width="10" height="10" '
       'transform="translate(5 0) rotate(90 35 25)"/></g>'
       '<polygon fill="#fff" points="50 20 60 20 55 30"/><circle cx="80" cy="40" r="5" fill="black"/>'
       '<path fill="none" d="M0 0L1 1"/></svg>')


class Parse(unittest.TestCase):
    def test_shapes_fills_and_viewbox_offset(self):
        logo = brand.load(SVG)
        self.assertEqual((logo.width, logo.height), (100, 40))
        fills = [f for f, _ in logo.shapes]
        self.assertEqual(fills, ["#141414", "#fa582d", "#ffffff", "#000000"])   # fill="none" skipped
        closed, segs = logo.shapes[0][1][0]
        self.assertTrue(closed)
        self.assertEqual(segs[0], ("M", 0.0, 0.0))                               # viewBox origin removed
        self.assertEqual(segs[2], ("L", 10.0, 10.0))
        rot = logo.shapes[1][1][0][1]                                           # rect rotated 90 deg about its centre
        self.assertAlmostEqual(rot[0][1], 45.0 - 10)   # (30,20) -> rotate -> (40,20) -> translate -> (45,20)
        self.assertAlmostEqual(rot[0][2], 20.0 - 20)

    def test_path_commands(self):
        subs = brand.parse_path("M0 0 10 0l0 10H0V5zm5 5c1 1 2 2 3 3s4 4 5 5q1 1 2 2t2 2")
        self.assertEqual(len(subs), 2)
        first, second = subs
        self.assertEqual(first[1], [("M", 0, 0), ("L", 10, 0), ("L", 10, 10), ("L", 0, 10), ("L", 0, 5)])
        self.assertEqual(second[1][0], ("M", 5, 5))                              # relative to the start after z
        self.assertEqual(second[1][1], ("C", 6, 6, 7, 7, 8, 8))
        self.assertEqual(second[1][2][1:3], (9, 9))                              # S mirrors the last control point
        self.assertEqual(second[1][-1][0], "C")                                  # Q / T become cubics
        self.assertEqual(second[1][-1][-2:], (17, 17))

    def test_unsupported_input_is_refused(self):
        bad = [
            SVG.replace('<circle', '<text x="1">x</text><circle'),
            SVG.replace('d="M10 20h10v10h-10z"', 'd="M0 0A5 5 0 0 1 10 10"'),
            SVG.replace('fill="#fff"', 'fill="url(#g)"'),
            SVG.replace('<polygon', '<polygon clip-path="url(#c)"'),
            SVG.replace('<polygon', '<polygon opacity=".5"'),
            '<!DOCTYPE svg [<!ENTITY x "y">]>' + SVG,
            "<html/>", "not xml", "",
            SVG.replace('viewBox="10 20 100 40"', ''),
        ]
        for text in bad:
            with self.assertRaises(brand.BrandError, msg=text[:80]):
                brand.load(text)

    def test_svg_output_is_plain_and_has_a_dark_variant(self):
        with self.assertRaises(brand.BrandError):                               # a script refuses the whole file
            brand.load(SVG.replace("<g ", '<script>alert(1)</script><g '))
        logo = brand.load(SVG.replace("<g ", '<g onclick="x()" '))
        light, dark = logo.svg(), logo.svg(dark=True)
        for out in (light, dark):
            self.assertNotIn("script", out)
            self.assertNotIn("onclick", out)
            self.assertNotIn("style", out)
            self.assertEqual(len(brand.load(out).shapes), 4)                    # round trip
        self.assertIn('fill="#141414"', light)
        self.assertNotIn('fill="#141414"', dark)                                # dark lettering turns white
        self.assertIn('fill="#fa582d"', dark)                                   # the brand colour stays

    def test_load_file_never_raises(self):
        self.assertIsNone(brand.load_file(""))
        self.assertIsNone(brand.load_file("/nonexistent/logo.svg"))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "logo.svg")
            with open(p, "w") as f:
                f.write("<svg><text>x</text></svg>")
            self.assertIsNone(brand.load_file(p))
            with open(p, "w") as f:
                f.write(SVG)
            self.assertIsNotNone(brand.load_file(p))

    def test_width_for(self):
        self.assertEqual(brand.load(SVG).width_for(20), 50)


if __name__ == "__main__":
    unittest.main()
