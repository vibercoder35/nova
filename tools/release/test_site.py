#!/usr/bin/env python3
"""Offline checks for the website and the user docs. Run from this folder: python -m unittest"""
import json
import re
import shutil
import subprocess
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
        self.tags = []                  # (tag, attrs) in document order

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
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


class TestTabsWithoutScript(unittest.TestCase):
    def test_tabs_have_initial_aria_state_and_hidden_panels(self):
        for name in ("install.html", "webcam.html"):
            p = parse(SITE / name)
            tabs = [a for tag, a in p.tags if tag == "button" and a.get("role") == "tab"]
            panels = [a for tag, a in p.tags if tag == "div" and a.get("role") == "tabpanel"]
            with self.subTest(page=name):
                self.assertEqual(len(tabs), 3)
                self.assertEqual(len(panels), 3)
                self.assertEqual(tabs[0].get("type"), "button")
                self.assertEqual(tabs[0].get("aria-selected"), "true")
                self.assertEqual(tabs[0].get("tabindex"), "0")
                self.assertNotIn("hidden", panels[0])
                for tab in tabs[1:]:
                    self.assertEqual(tab.get("type"), "button")
                    self.assertEqual(tab.get("aria-selected"), "false")
                    self.assertEqual(tab.get("tabindex"), "-1")
                for panel in panels[1:]:
                    self.assertIn("hidden", panel)
                for tab, panel in zip(tabs, panels):
                    self.assertEqual(tab.get("aria-controls"), panel.get("id"))
                    self.assertEqual(panel.get("aria-labelledby"), tab.get("id"))


class TestSiteScript(unittest.TestCase):
    def test_tabs_show_hidden_panels_when_javascript_is_off(self):
        css = (SITE / "assets" / "style.css").read_text(encoding="utf-8")
        self.assertIn('.js-off .tabs [role="tabpanel"][hidden] { display: block; }', css)

    def test_tabs_support_home_end_and_guard_missing_panels(self):
        js = (SITE / "assets" / "site.js").read_text(encoding="utf-8")
        self.assertIn("'ArrowLeft'", js)
        self.assertIn("'ArrowRight'", js)
        self.assertIn("'Home'", js)
        self.assertIn("'End'", js)
        self.assertIn("e.preventDefault()", js)
        self.assertIn("if (panel) panel.hidden", js)
        self.assertIn("aria-selected", js)

    def test_mobile_user_agents_do_not_pick_a_desktop_tab(self):
        js = (SITE / "assets" / "site.js").read_text(encoding="utf-8")
        m = re.search(r"function pickPlatform\(ua, touch\) \{.*?\n\}", js, re.S)
        self.assertIsNotNone(m, "site.js must define pickPlatform(ua, touch)")
        node = shutil.which("node")
        if node is None:
            self.assertIn("if (/Android|iPhone|iPad|iPod|Mobile/i.test(ua)) return null;", js)
            return
        cases = [
            ["Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", 5, None],
            ["Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X)", 5, None],
            ["Mozilla/5.0 (Linux; Android 15; Pixel 9)", 5, None],
            ["Mozilla/5.0 (Windows NT 10.0; Win64; x64)", 0, "win"],
            ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 0, "mac"],
            ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15", 5, None],
            ["Mozilla/5.0 (X11; Linux x86_64)", 0, "linux"],
        ]
        script = m.group(0) + "\nconst cases = " + json.dumps(cases) + ";\n" + \
            "process.stdout.write(JSON.stringify(cases.map(c => [c[0], c[2], pickPlatform(c[0], c[1])])));"
        r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for ua, want, actual in got:
            self.assertEqual(actual, want, ua)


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

    def test_user_docs_use_https_panasonic_link(self):
        for rel in ("README.md", "docs/installation-first-time.md", "docs/troubleshooting.md"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertNotIn("http://panasonic.jp", text, rel)
            self.assertIn("https://av.jpn.support.panasonic.com/support/global/cs/dsc/", text, rel)
        targets = json.loads((REPO / "installer" / "data" / "targets.json").read_text(encoding="utf-8"))
        sites = [fw["official_package"]["download_site"] for fw in targets["firmware"]]
        self.assertTrue(sites)
        for site in sites:
            self.assertEqual(site, "https://av.jpn.support.panasonic.com/support/global/cs/dsc/")

    def test_site_does_not_hardcode_an_old_release(self):
        for name in PAGES:
            text = (SITE / name).read_text(encoding="utf-8")
            self.assertNotIn("NOVA-1.0.0.zip", text, name)
            self.assertNotIn("Download v1.0.0", text, name)


class TestMarkdownDocs(unittest.TestCase):
    DOC_FILES = [REPO / "README.md", REPO / "installer" / "README.md", *sorted((REPO / "docs").glob("*.md")),
                 *sorted((REPO / "developer").glob("*.md")), *sorted((REPO / "tools" / "release").glob("*.md"))]

    @staticmethod
    def _strip_code(text: str) -> str:
        out, fence = [], None
        for line in text.splitlines():
            s = line.lstrip()
            m = re.match(r"(`{3,}|~{3,})", s)
            if m:
                if fence is None:
                    fence = m.group(1)
                elif s.startswith(fence):
                    fence = None
                out.append("")
                continue
            out.append("" if fence is not None else line)
        return "\n".join(out)

    @staticmethod
    def _slugs(text: str) -> set[str]:
        slugs, seen = set(), {}
        for line in text.splitlines():
            m = re.match(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
            if m:
                title = m.group(1)
                title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", title)
                title = re.sub(r"`([^`]*)`", r"\1", title)
                title = re.sub(r"<[^>]+>", "", title)
                slug = re.sub(r"[^\w\s-]", "", title.lower())
                slug = re.sub(r"\s", "-", slug)
                n = seen.get(slug, 0)
                seen[slug] = n + 1
                slugs.add(slug if n == 0 else f"{slug}-{n}")
            for a in re.findall(r"<a\s+[^>]*(?:name|id)=\"([^\"]+)\"", line):
                slugs.add(a)
        return slugs

    def test_relative_links_images_and_anchors_resolve(self):
        slug_cache: dict[Path, set[str]] = {}
        checked = 0

        def anchors(path: Path) -> set[str]:
            if path not in slug_cache:
                slug_cache[path] = self._slugs(self._strip_code(path.read_text(encoding="utf-8")))
            return slug_cache[path]

        for md in self.DOC_FILES:
            text = self._strip_code(md.read_text(encoding="utf-8"))
            targets = [m.group(1) for m in re.finditer(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", text)]
            targets += [m.group(1) for m in re.finditer(r"\b(?:src|href)=\"([^\"]+)\"", text)]
            for m in re.finditer(r"\bsrcset=\"([^\"]+)\"", text):
                targets += [part.strip().split(" ")[0] for part in m.group(1).split(",") if part.strip()]
            for url in targets:
                url = url.strip("<>")
                if not url or url.startswith(("http://", "https://", "mailto:", "data:", "tel:")):
                    continue
                rel = md.relative_to(REPO)
                checked += 1
                with self.subTest(file=str(rel), url=url):
                    path_part, _, frag = url.partition("#")
                    path_part = path_part.split("?", 1)[0]
                    target = md if not path_part else (md.parent / path_part).resolve()
                    self.assertTrue(target.exists(), f"{rel}: missing target {url}")
                    if not frag or not target.is_file():
                        continue
                    if target.suffix.lower() == ".md":
                        self.assertIn(frag, anchors(target), f"{rel}: missing anchor #{frag} in {target.name}")
                    elif target.suffix.lower() == ".html":
                        ids = set(re.findall(r"\bid=\"([^\"]+)\"", target.read_text(encoding="utf-8")))
                        self.assertIn(frag, ids, f"{rel}: missing anchor #{frag} in {target.name}")
        self.assertGreater(checked, 50, "the Markdown link checker found unexpectedly few links")


if __name__ == "__main__":
    unittest.main()
