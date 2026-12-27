import importlib.util
import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS


# fontsampler only needs TTFont when run as a command. Stub that import so these
# unit tests can exercise the table logic without requiring the optional tools.
if importlib.util.find_spec("fontTools") is None:
    fonttools = types.ModuleType("fontTools")
    ttlib = types.ModuleType("fontTools.ttLib")
    varlib = types.ModuleType("fontTools.varLib")
    instancer = types.ModuleType("fontTools.varLib.instancer")
    ttlib.TTFont = object
    instancer.instantiateVariableFont = object
    fonttools.ttLib = ttlib
    fonttools.varLib = varlib
    varlib.instancer = instancer
    sys.modules["fontTools"] = fonttools
    sys.modules["fontTools.ttLib"] = ttlib
    sys.modules["fontTools.varLib"] = varlib
    sys.modules["fontTools.varLib.instancer"] = instancer

import fontsource
import fontsampler
from unittest import mock


def value(amount=0):
    return NS(XAdvance=amount)


class FakeFont(dict):
    def __init__(self, cmap, **tables):
        super().__init__(tables)
        self.cmap = cmap

    def getBestCmap(self):
        return self.cmap


class FontSamplerTests(unittest.TestCase):
    @staticmethod
    def decode_rice(encoded, pixel_count):
        bit = 0
        decoded = []
        run_of_on = False

        def read_bit():
            nonlocal bit
            value = (encoded[bit >> 3] >> (7 - (bit & 7))) & 1
            bit += 1
            return value

        while len(decoded) < pixel_count:
            quotient = 0
            while not read_bit():
                quotient += 1
            remainder = 0
            for _ in range(4):
                remainder = (remainder << 1) | read_bit()
            decoded.extend([run_of_on] * (quotient * 16 + remainder))
            run_of_on = not run_of_on
        return decoded

    @classmethod
    def decode_bitmap(cls, encoded, width, height):
        repeat_size = (height + 7) // 8
        repeat_rows = encoded[:repeat_size]
        literal_count = 0
        for y in range(height):
            if not (repeat_rows[y >> 3] & (0x80 >> (y & 7))):
                literal_count += width
        literals = cls.decode_rice(encoded[repeat_size:], literal_count)
        pixels = []
        literal = 0
        for y in range(height):
            if repeat_rows[y >> 3] & (0x80 >> (y & 7)):
                pixels.extend(pixels[-width:])
            else:
                pixels.extend(literals[literal:literal + width])
                literal += width
        return pixels

    def test_rice_encoding_round_trip(self):
        pixels = ([False] * 35 + [True] * 15 + [False, True] * 20
                  + [True] * 31)
        encoded = fontsampler.FontSampler.encode_rice_pixels(pixels)

        self.assertEqual(self.decode_rice(encoded, len(pixels)), pixels)

    def test_bitmap_encoding_repeats_identical_rows(self):
        pixels = [True, False, True, False, False, True]
        encoded = fontsampler.FontSampler.encode_bitmap(pixels, 2, 3)

        self.assertEqual(encoded, [0x40, 0x84, 0x65, 0x10])
        self.assertEqual(self.decode_bitmap(encoded, 2, 3), pixels)

    def sampler_with_glyphs(self):
        sampler = fontsampler.FontSampler([])
        for code in (97, 66, 65):
            sampler.m_glyphs[code] = fontsampler.Glyph(
                chr(code), code, 1, 1, 0, 0, code, 1)
        return sampler

    def test_identical_kerning_rows_are_shared(self):
        sampler = self.sampler_with_glyphs()
        sampler.m_kerns = [
            fontsampler.Kern(65, 66, -10),
            fontsampler.Kern(97, 66, -10),
        ]
        sampled_font = NS(size=1000)
        tt_font = FakeFont({}, head=NS(unitsPerEm=1000))

        glyph_rows, rows, entries = sampler.buildKernRows(sampled_font, tt_font)

        self.assertEqual(glyph_rows, [0, 0xffff, 0])
        self.assertEqual(rows, [(0, 1)])
        self.assertEqual(entries, [(1, -10)])

    def test_compact_kerning_is_generated_when_values_fit(self):
        sampler = self.sampler_with_glyphs()
        sampler.m_kerns = [
            fontsampler.Kern(65, 66, -10),
            fontsampler.Kern(97, 66, -10),
        ]
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=1000,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (800, 200),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            generated = output.read_text()

        self.assertIn("// Font kerning table: 9 bytes", generated)
        self.assertIn(
            "static const uint8_t Test_Font_glyph_kern_rows[3]", generated)
        self.assertIn("0,255,0", generated)
        self.assertIn(
            "static const uint16_t Test_Font_kern_rows[2]", generated)
        self.assertIn("0,1", generated)
        self.assertIn("PTE_COMPACT_KERN_ENTRY(1,-10)", generated)
        self.assertIn("PTE_KERN_FORMAT_COMPACT", generated)

    def test_wide_kerning_falls_back_to_legacy_format(self):
        sampler = self.sampler_with_glyphs()
        sampler.m_kerns = [fontsampler.Kern(65, 66, -129)]
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=1000,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (800, 200),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            generated = output.read_text()

        self.assertIn(
            "static const uint16_t Test_Font_glyph_kern_rows[3]", generated)
        self.assertIn("static const pte_kern_row Test_Font_kern_rows[1]",
                      generated)
        self.assertIn(" { 1,-129 }", generated)
        self.assertIn("PTE_KERN_FORMAT_LEGACY", generated)
        self.assertTrue(fontsampler.FontSampler.canCompactKern(
            [0] * 257, [(0, 1)], [(1, -1)]))
        self.assertFalse(fontsampler.FontSampler.canCompactKern(
            [0] * 257, [(0, 1)], [(256, -1)]))

    def test_large_font_with_low_second_glyph_indices_stays_compact(self):
        sampler = fontsampler.FontSampler([])
        for code in range(1, 258):
            sampler.m_glyphs[code] = fontsampler.Glyph(
                chr(code), code, 1, 1, 0, 0, 0, 1)
        # The first glyph is beyond index 255, but the second glyph, 'A', is
        # index 64 and therefore fits the compact pair entry.
        sampler.m_kerns = [fontsampler.Kern(257, 65, -1)]
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=1000,
            getname=lambda: ("Large Font", "Regular"),
            getmetrics=lambda: (800, 200),
        )
        tt_font = FakeFont({}, head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            generated = output.read_text()

        self.assertIn(
            "static const uint8_t Large_Font_glyph_kern_rows[257]", generated)
        self.assertIn("PTE_COMPACT_KERN_ENTRY(64,-1)", generated)
        self.assertIn("PTE_KERN_FORMAT_COMPACT", generated)

    def test_zero_scaled_kerning_is_omitted(self):
        sampler = self.sampler_with_glyphs()
        sampler.m_kerns = [fontsampler.Kern(65, 66, 1)]
        sampled_font = NS(size=128)
        tt_font = FakeFont({}, head=NS(unitsPerEm=1000))

        glyph_rows, rows, entries = sampler.buildKernRows(sampled_font, tt_font)

        self.assertEqual(glyph_rows, [0xffff, 0xffff, 0xffff])
        self.assertEqual(rows, [])
        self.assertEqual(entries, [])

    def test_glyph_output_is_sorted(self):
        sampler = self.sampler_with_glyphs()
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            glyph_table = output.read_text().split("_glyphs[", 1)[1].split("};", 1)[0]
            glyph_lines = [line.strip() for line in glyph_table.splitlines()
                           if line.startswith(" { ")]

        self.assertEqual([int(line.split(",", 1)[0][2:]) for line in glyph_lines],
                         [65, 66, 97])

    def test_generated_accessor_does_not_include_source_size(self):
        sampler = self.sampler_with_glyphs()
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            generated = output.read_text()

        self.assertIn("pte_base_font *get_Test_Font()", generated)
        self.assertNotIn("get_Test_Font128", generated)

    def test_generated_font_uses_ascent_as_baseline(self):
        sampler = self.sampler_with_glyphs()
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output)
            generated = output.read_text()

        self.assertIn(
            "0,0,0,120, 100, PTE_KERN_FORMAT_LEGACY };", generated)

    def test_generation_command_is_embedded(self):
        sampler = self.sampler_with_glyphs()
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.c"
            sampler.convertFont(sampled_font, tt_font, output,
                                "python fontsampler.py --font font.ttf --output font.c")
            generated = output.read_text()

        self.assertIn("// Recreate with:\n// python fontsampler.py --font font.ttf --output font.c",
                      generated)

    def test_range_and_symbols_options_can_be_mixed(self):
        args = fontsampler.create_argument_parser().parse_args([
            "--font", "font.ttf", "--output", "font.c",
            "--range", "0x41-0x42,", "67-67",
            "--range", "0x44-0x44", "--symbols", "€A",
        ])

        self.assertEqual(args.ranges, [(65, 66), (67, 67), (68, 68)])
        sampler = fontsampler.FontSampler(
            unicode_ranges=args.ranges, symbols=args.symbols)
        selected = []
        sampler.convertGlyph = lambda font, character: selected.append(character)
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )

        with tempfile.TemporaryDirectory() as directory:
            sampler.convertFont(sampled_font, {}, Path(directory) / "font.c")

        self.assertEqual([ord(character) for character in selected],
                         [65, 66, 67, 68, 8364])

    def test_symbols_only_does_not_include_default_ranges(self):
        sampler = fontsampler.FontSampler([], "€✓")
        selected = []
        sampler.convertGlyph = lambda font, character: selected.append(character)
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=128,
            getname=lambda: ("Test Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )

        with tempfile.TemporaryDirectory() as directory:
            sampler.convertFont(sampled_font, {}, Path(directory) / "font.c")

        self.assertEqual([ord(character) for character in selected], [8364, 10003])

    def test_all_glyphs_uses_the_font_cmap(self):
        sampler = fontsampler.FontSampler([], all_glyphs=True)
        selected = []
        sampler.convertGlyph = lambda font, character: selected.append(character)
        sampler.calcAllKerns = lambda tt_font: None
        sampled_font = NS(
            size=128,
            getname=lambda: ("Icon Font", "Regular"),
            getmetrics=lambda: (100, 20),
        )
        tt_font = FakeFont({0x41: "A", 0xe000: "icon"},
                           head=NS(unitsPerEm=1000))

        with tempfile.TemporaryDirectory() as directory:
            sampler.convertFont(sampled_font, tt_font,
                                Path(directory) / "font.c")

        self.assertEqual([ord(character) for character in selected], [0x41, 0xe000])

    def test_invalid_range_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args(
                    ["--font", "font.ttf", "--range", "0x100-0x20"])

    def test_charset_option_has_been_removed(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args(
                    ["--font", "font.ttf", "--charset", "aAn"])

    def test_font_and_output_options(self):
        parser = fontsampler.create_argument_parser()

        args = parser.parse_args([
            "--font", "font.ttf", "--output", "generated.c"])

        self.assertEqual(args.font_file, "font.ttf")
        self.assertEqual(args.output_file, "generated.c")

    def test_all_axis_and_name_options(self):
        args = fontsampler.create_argument_parser().parse_args([
            "--font", "font.ttf", "--output", "generated.c", "--all",
            "--axis", "wght=700", "--axis", "wdth=100",
            "--name", "Roboto_Bold",
        ])

        self.assertTrue(args.all_glyphs)
        self.assertEqual(args.axis, [("wght", 700.0), ("wdth", 100.0)])
        self.assertEqual(args.font_name, "Roboto_Bold")

    def test_invalid_c_name_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args([
                    "--font", "font.ttf", "--output", "generated.c",
                    "--name", "Roboto-Bold",
                ])

    def test_output_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args(
                    ["--font", "font.ttf"])

    def test_positional_font_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args(["font.ttf"])

    def test_legacy_and_gpos_kerns_are_merged_and_sorted(self):
        sampler = self.sampler_with_glyphs()
        legacy = NS(kernTables=[NS(kernTable={("A", "B"): -10})])

        class2 = NS(
            Format=2,
            Coverage=NS(glyphs=["A"]),
            ClassDef1=NS(classDefs={"A": 1}),
            ClassDef2=NS(classDefs={"B": 1}),
            Class1Record=[
                NS(Class2Record=[NS(Value1=value()), NS(Value1=value())]),
                NS(Class2Record=[NS(Value1=value()), NS(Value1=value(-20))]),
            ],
        )
        pair_record = NS(SecondGlyph="A", Value1=value(-5))
        class1 = NS(Format=1, Coverage=NS(glyphs=["a"]),
                    PairSet=[NS(PairValueRecord=[pair_record])])
        extension = NS(ExtensionLookupType=2, ExtSubTable=class1)
        lookups = [NS(LookupType=2, SubTable=[class2]),
                   NS(LookupType=9, SubTable=[extension])]
        feature = NS(FeatureTag="kern", Feature=NS(LookupListIndex=[0, 1]))
        gpos = NS(table=NS(
            LookupList=NS(Lookup=lookups),
            FeatureList=NS(FeatureRecord=[feature]),
        ))
        tt_font = FakeFont({65: "A", 66: "B", 97: "a"},
                           kern=legacy, GPOS=gpos)

        sampler.calcAllKerns(tt_font)

        self.assertEqual([(kern.first, kern.second, kern.amount)
                          for kern in sampler.m_kerns],
                         [(65, 66, -20), (97, 65, -5)])


class FontSourceTests(unittest.TestCase):
    def test_is_url_detects_schemes(self):
        self.assertTrue(fontsource.is_url("https://example.com/font.ttf"))
        self.assertTrue(fontsource.is_url("http://example.com/font.ttf"))
        self.assertFalse(fontsource.is_url("fonts/MyFont.ttf"))
        self.assertFalse(fontsource.is_url("ftp://example.com/font.ttf"))

    def test_default_cache_dir_prefers_environment_override(self):
        with mock.patch.dict("os.environ", {"PTE_FONT_CACHE": "/tmp/pte"}):
            self.assertEqual(fontsource.default_cache_dir(), Path("/tmp/pte"))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertNotIn(str(Path("/tmp/pte")),
                             str(fontsource.default_cache_dir()))

    def test_resolve_font_returns_existing_local_file(self):
        with tempfile.TemporaryDirectory() as directory:
            font = Path(directory) / "MyFont.ttf"
            font.write_bytes(b"\x00\x01\x00\x00")

            self.assertEqual(fontsource.resolve_font(str(font)), font)

    def test_resolve_font_rejects_missing_file(self):
        with self.assertRaises(fontsource.FontSourceError):
            fontsource.resolve_font("missing/MyFont.ttf")

    def test_download_font_caches_downloads(self):
        data = b"\x00\x01\x00\x00font"
        calls = []

        def fake_fetch(url, user_agent=None):
            calls.append(url)
            return data

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(fontsource, "_fetch", side_effect=fake_fetch):
                cached = fontsource.download_font(
                    "https://example.com/fonts/MyFont.ttf", directory)
                again = fontsource.download_font(
                    "https://example.com/fonts/MyFont.ttf", directory)

            self.assertEqual(calls,
                             ["https://example.com/fonts/MyFont.ttf"])
            self.assertEqual(again, cached)
            self.assertTrue(cached.name.endswith("-MyFont.ttf"))
            self.assertEqual(cached.read_bytes(), data)

    def test_download_font_rejects_html_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(fontsource, "_fetch", return_value=b"""
                    <!DOCTYPE html><html><body>Not found</body></html>"""):
                with self.assertRaises(fontsource.FontSourceError):
                    fontsource.download_font(
                        "https://example.com/fonts/MyFont.ttf", directory)

    def test_download_font_rejects_non_url(self):
        with self.assertRaises(fontsource.FontSourceError):
            fontsource.download_font("fonts/MyFont.ttf")

    def test_resolve_google_font_downloads_truetype_subset(self):
        css = """
        @font-face {
          font-family: 'Roboto';
          src: url(https://fonts.gstatic.com/s/roboto/v30/latin-ext.woff2)
               format('woff2');
        }
        @font-face {
          font-family: 'Roboto';
          src: url(https://fonts.gstatic.com/s/roboto/v30/latin.woff2)
               format('woff2');
        }
        """
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(fontsource, "_request_css", return_value=css), \
                 mock.patch.object(fontsource, "_fetch",
                                   return_value=b"\x00\x01\x00\x00font") as fetch:
                cached = fontsource.resolve_google_font("Roboto", directory)

            requested = fetch.call_args[0][0]
            self.assertEqual(
                requested,
                "https://fonts.gstatic.com/s/roboto/v30/latin.woff2")
            self.assertEqual(cached.parent, Path(directory))

    def test_resolve_google_font_prefers_truetype_urls(self):
        css = ("src: url(https://fonts.gstatic.com/s/f/v1/full.woff) "
               "format('woff');"
               "src: url(https://fonts.gstatic.com/s/f/v1/full.ttf) "
               "format('truetype');")
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(fontsource, "_request_css", return_value=css), \
                 mock.patch.object(fontsource, "_fetch",
                                   return_value=b"\x00\x01\x00\x00font") as fetch:
                fontsource.resolve_google_font("Roboto", directory)

            self.assertTrue(fetch.call_args[0][0].endswith("full.ttf"))

    def test_resolve_google_font_rejects_unknown_family(self):
        with mock.patch.object(fontsource, "_fetch",
                               side_effect=fontsource.FontSourceError(
                                   "server returned 404")):
            with self.assertRaises(fontsource.FontSourceError):
                fontsource.resolve_google_font("NoSuchFont", "/tmp/opencode")

    def test_resolve_google_font_rejects_empty_name(self):
        with self.assertRaises(fontsource.FontSourceError):
            fontsource.resolve_google_font("  ")


class FontOptionTests(unittest.TestCase):
    def test_google_font_and_cache_dir_options(self):
        args = fontsampler.create_argument_parser().parse_args([
            "--google-font", "Roboto:wght@700", "--output", "generated.c",
            "--font-cache-dir", ".font-cache",
        ])

        self.assertEqual(args.google_font, "Roboto:wght@700")
        self.assertEqual(args.font_cache_dir, ".font-cache")
        self.assertIsNone(args.font_file)

    def test_font_accepts_a_url(self):
        args = fontsampler.create_argument_parser().parse_args([
            "--font", "https://example.com/fonts/MyFont.ttf",
            "--output", "generated.c",
        ])

        self.assertEqual(args.font_file,
                         "https://example.com/fonts/MyFont.ttf")
        self.assertIsNone(args.google_font)

    def test_font_and_google_font_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args([
                    "--font", "font.ttf", "--google-font", "Roboto",
                    "--output", "generated.c",
                ])

    def test_font_or_google_font_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                fontsampler.create_argument_parser().parse_args(
                    ["--output", "generated.c"])


if __name__ == "__main__":
    unittest.main()
