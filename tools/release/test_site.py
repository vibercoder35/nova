#!/usr/bin/env python3
"""Offline checks for the website and the user docs. Run from this folder: python -m unittest"""
import unittest
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SITE = REPO / "site"
BASE = "https://frxncyyy.github.io/nova/"
PAGES = ["index.html", "features.html", "install.html", "update.html", "webcam.html", "faq.html"]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.links = []                 # href / src / srcset URLs
        self.imgs = []                  # (src, alt)
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "meta":
            key = a.get("property") or a.get("name")
            if key:
                self.meta[key] = a.get("content", "")
        for attr in ("href", "src"):
            if a.get(attr):
                self.links.append(a[attr])
        if a.get("srcset"):
            for part in a["srcset"].split(","):
                url = part.strip().split(" ")[0]
                if url:
                    self.links.append(url)
        if tag == "img":
            self.imgs.append((a.get("src", ""), a.get("alt")))


def parse(path: Path) -> Page:
    p = Page()
    p.feed(path.read_text(encoding="utf-8"))
    return p


class TestSiteMetaAndLinks(unittest.TestCase):
    def test_all_expected_pages_exist(self):
        self.assertEqual(sorted(p.name for p in SITE.glob("*.html")), sorted(PAGES))

    def test_social_meta_is_absolute_and_complete(self):
        image = BASE + "assets/social-preview.jpg"
        self.assertTrue((SITE / "assets" / "social-preview.jpg").is_file())
        for name in PAGES:
            p = parse(SITE / name)
            with self.subTest(page=name):
                self.assertEqual(p.meta.get("og:image"), image)
                self.assertEqual(p.meta.get("og:url"), BASE if name == "index.html" else BASE + name)
                self.assertEqual(p.meta.get("og:type"), "website")
                self.assertEqual(p.meta.get("twitter:card"), "summary_large_image")
                self.assertEqual(p.meta.get("twitter:image"), image)
                self.assertTrue(p.meta.get("og:title"))
                self.assertTrue(p.meta.get("og:description"))

    def test_local_links_and_anchors_resolve(self):
        for name in PAGES:
            p = parse(SITE / name)
            for url in p.links:
                if url.startswith(("http://", "https://", "mailto:", "data:", "tel:")):
                    continue
                with self.subTest(page=name, url=url):
                    path_part, _, frag = url.partition("#")
                    path_part = path_part.split("?", 1)[0]
                    target = SITE / name if not path_part else (SITE / path_part)
                    if path_part:
                        self.assertTrue(target.is_file(), f"{name}: missing local target {url}")
                    if frag:
                        tpage = parse(target)
                        self.assertIn(frag, tpage.ids, f"{name}: missing anchor #{frag} in {target.name}")

    def test_every_image_has_alt_text(self):
        for name in PAGES:
            for src, alt in parse(SITE / name).imgs:
                with self.subTest(page=name, src=src):
                    self.assertTrue(alt and alt.strip(), f"{name}: {src} has no alt text")


class TestFeaturesAltTexts(unittest.TestCase):
    def test_distinct_images_do_not_share_alt_text(self):
        p = parse(SITE / "features.html")
        alt_to_src = {}
        for src, alt in p.imgs:
            if alt == "NOVA":                       # the logo in the header
                continue
            self.assertNotIn("– more", alt, src)
            alt_to_src.setdefault(alt, set()).add(src)
        self.assertGreaterEqual(len(alt_to_src), 12)
        for alt, srcs in alt_to_src.items():
            self.assertEqual(len(srcs), 1, f"alt text {alt!r} is used for different images: {sorted(srcs)}")

    def test_features_screens_all_exist(self):
        p = parse(SITE / "features.html")
        for src, _ in p.imgs:
            if src.startswith("assets/screens/"):
                self.assertTrue((SITE / src).is_file(), src)


class TestSiteScript(unittest.TestCase):
    def test_tabs_support_home_end_and_guard_missing_panels(self):
        js = (SITE / "assets" / "site.js").read_text(encoding="utf-8")
        self.assertIn("'ArrowLeft'", js)
        self.assertIn("'ArrowRight'", js)
        self.assertIn("'Home'", js)
        self.assertIn("'End'", js)
        self.assertIn("e.preventDefault()", js)
        self.assertIn("if (panel) panel.hidden", js)
        self.assertIn("aria-selected", js)


class TestDocs(unittest.TestCase):
    def test_readme_download_lists_nova_card(self):
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        section = readme.split("## Download", 1)[1].split("\n## ", 1)[0]
        self.assertIn("nova_card.py", section)
        self.assertNotIn("webcam CLI", readme)

    def test_user_guide_downgrade_wording_matches_installer_notes(self):
        guide = (REPO / "docs" / "installation-first-time.md").read_text(encoding="utf-8")
        self.assertNotIn("refuses a firmware that is not newer", guide)
        self.assertIn("marked as\n  newer", guide)
        self.assertIn("emulator", guide)
        self.assertIn("never been tried on a camera", guide)

    def test_single_webcam_engine_copy(self):
        self.assertTrue((REPO / "webcam" / "engine" / "gx80cam.py").is_file())
        self.assertFalse((REPO / "tools" / "webcam" / "gx80cam.py").exists())


if __name__ == "__main__":
    unittest.main()
