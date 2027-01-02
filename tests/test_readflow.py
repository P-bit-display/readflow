"""ReadFlow 核心单元测试（零外部网络依赖，毫秒级运行）。"""

import tempfile
import unittest
import zipfile
from pathlib import Path
from bs4 import BeautifulSoup

from src.models import BookIntent
from src.delivery import _extract_csrf_token
from src.epub_builder import build_epub
from src.http_utils import clean_filename, title_matches, title_similarity
from src.open_sources import OPEN_SOURCE_FUNCS
from src.searchers import (
    ZLibEngine,
    _extract_main_title,
    _normalize_author,
    _select_best_zlib_card,
)


class TestZLibStrictMatcher(unittest.TestCase):
    def test_extract_main_title_strips_subtitles_and_brackets(self):
        self.assertEqual(_extract_main_title("夜航(《小王子》作者圣埃克苏佩里)"), "夜航")
        self.assertEqual(_extract_main_title("2049：未来10000天的可能"), "2049")
        self.assertEqual(_extract_main_title("三体全集（共3册）"), "三体全集")
        self.assertEqual(
            _extract_main_title("Pride and Papercuts: Inspired by Jane Austen's Pride and Prejudice"),
            "prideandpapercuts",
        )

    def test_rejects_subtitle_false_positive_and_honeypot(self):
        html = """
        <z-bookcard extension="epub" href="/book/wrong">
            <div slot="title">夜航(《小王子》作者圣埃克苏佩里)</div>
            <div slot="author">安托万·德·圣埃克苏佩里</div>
        </z-bookcard>
        <z-bookcard extension="epub" href="/book/honeypot">
            <div slot="title">小王子</div>
            <div slot="author">小王子</div>
        </z-bookcard>
        <z-bookcard extension="epub" href="/book/real">
            <div slot="title">小王子（作者亲绘插图精装版）</div>
            <div slot="author">[法] 圣埃克苏佩里</div>
        </z-bookcard>
        """
        cards = BeautifulSoup(html, "html.parser").select("z-bookcard")
        best = _select_best_zlib_card(cards, BookIntent(title="小王子", author="圣埃克苏佩里"))
        self.assertIsNotNone(best)
        self.assertEqual(best.get("href"), "/book/real")

    def test_rejects_derivative_title(self):
        html = """
        <z-bookcard extension="epub" href="/book/derivative">
            <div slot="title">Pride and Papercuts: Inspired by Jane Austen's Pride and Prejudice</div>
            <div slot="author">Staci Hart</div>
        </z-bookcard>
        """
        cards = BeautifulSoup(html, "html.parser").select("z-bookcard")
        best = _select_best_zlib_card(cards, BookIntent(title="Pride and Prejudice", author="Jane Austen"))
        self.assertIsNone(best)

    def test_allow_pdf_for_textbooks_and_tech_books(self):
        html = """
        <z-bookcard extension="pdf" href="/book/oled-pdf">
            <div slot="title">OLED Fundamentals: Materials, Devices, and Processing</div>
            <div slot="author">Daniel J. Gaspar</div>
        </z-bookcard>
        """
        cards = BeautifulSoup(html, "html.parser").select("z-bookcard")
        intent = BookIntent(title="OLED Fundamentals", author="Daniel J. Gaspar")
        self.assertIsNone(_select_best_zlib_card(cards, intent, allowed_exts=("epub",)))
        hit = _select_best_zlib_card(cards, intent, allowed_exts=("epub", "pdf"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.get("href"), "/book/oled-pdf")

    def test_normalize_author(self):
        self.assertEqual(_normalize_author("[美] 凯文·凯利"), "凯文凯利")
        self.assertEqual(_normalize_author("（清）曹雪芹"), "曹雪芹")


class TestDeliveryAndUtils(unittest.TestCase):
    def test_extract_csrf_token_both_attribute_orders(self):
        html1 = '<input type="hidden" name="csrf_token" value="abc.123.xyz">'
        html2 = '<input value="xyz.987.abc" name="csrf_token" type="hidden">'
        self.assertEqual(_extract_csrf_token(html1), "abc.123.xyz")
        self.assertEqual(_extract_csrf_token(html2), "xyz.987.abc")

    def test_clean_filename_and_title_similarity(self):
        self.assertEqual(clean_filename("a/b:c*d?e"), "a_b_c_d_e")
        self.assertTrue(title_matches("Algebra 1", "Algebra 1 (OpenStax)"))
        self.assertGreater(title_similarity("义务教育教科书数学一年级上册", "义务教育教科书数学一年级上册"), 0.99)

    def test_open_source_registry_contains_new_sources(self):
        keys = {k for k, _, _ in OPEN_SOURCE_FUNCS}
        for required in (
            "china_textbook",
            "libretexts",
            "core_knowledge",
            "openalex_oa",
            "shuge",
            "wikisource",
            "open_textbook_library",
        ):
            self.assertIn(required, keys)

    def test_zlib_domain_preference_avoids_sticky_low_hit_mirror(self):
        old_active = ZLibEngine.active_domain
        try:
            ZLibEngine.active_domain = "z-lib.is"
            domains = ZLibEngine.get_domains()
            self.assertNotEqual(domains[0], "z-lib.is")
        finally:
            ZLibEngine.active_domain = old_active

    def test_build_epub_creates_valid_zip_epub(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sample.epub"
            result = build_epub(
                title="测试书名",
                author="测试作者",
                body_html="<h1>第一章</h1><p>正文内容测试</p>",
                out_path=out,
                language="zh",
            )
            self.assertTrue(Path(result).exists())
            with open(result, "rb") as f:
                self.assertTrue(f.read(4).startswith(b"PK\x03\x04"))
            with zipfile.ZipFile(result) as z:
                self.assertIn("mimetype", z.namelist())

    def test_pt_size_parser(self):
        from src.pt_source import _parse_size_mb
        self.assertAlmostEqual(_parse_size_mb("37.64 MB"), 37.64, places=2)
        self.assertAlmostEqual(_parse_size_mb("512 KB"), 0.5, places=2)
        self.assertAlmostEqual(_parse_size_mb("1.5 GB"), 1536.0, places=1)


if __name__ == "__main__":
    unittest.main()
