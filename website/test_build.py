"""The website built from this repository holds together.

    python -m pip install -r website/requirements.txt
    python -m unittest discover -s website

Kept out of tests/, which needs nothing beyond what runthere itself needs.
"""

import contextlib
import io
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import build  # noqa: E402

SITE = "https://apoorvsaxena0109.github.io/runthere/"
GITHUB = "https://github.com/ApoorvSaxena0109/runthere"


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids, self.links, self.base, self.words = set(), [], None, []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "base":
            self.base = attrs.get("href")
            return
        for name in ("href", "src"):
            if attrs.get(name):
                self.links.append((tag, attrs.get("class", ""), attrs.get("rel", ""), attrs[name]))

    def handle_data(self, data):
        self.words.append(data)

    def text(self):
        return " ".join("".join(self.words).split())


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.out = Path(temporary.name) / "site"
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            cls.status = build.main(["--root", str(ROOT), "--out", str(cls.out), "--strict"])
        cls.said = said.getvalue()
        cls.pages = {path.name: Page(path.read_text(encoding="utf-8"))
                     for path in cls.out.glob("*.html")}

    def test_a_strict_build_of_the_repository_succeeds(self):
        self.assertEqual(self.status, 0, self.said)

    def test_section_links_are_visible_without_hover(self):
        links = self.pages["getting-started.html"].links
        self.assertTrue(any(cls == "anchor" and href.startswith("#")
                            for _, cls, _, href in links))
        css = (self.out / "assets" / "style.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"@media\s*\(hover:\s*none\)\s*\{[^}]*\.anchor\s*\{[^}]*opacity:\s*1\b")

    def test_every_document_has_a_page(self):
        self.assertEqual(set(self.pages), {
            "index.html", "docs.html", "404.html", "quick-start.html", "getting-started.html",
            "troubleshooting.html", "agents.html", "reference.html", "security.html",
            "security-policy.html", "contributing.html", "code-of-conduct.html",
            "changelog.html"})

    def test_copy_buttons_for_powershell_and_the_agent_prompt(self):
        windows = (self.out / "getting-started.html").read_text(encoding="utf-8")
        agents = (self.out / "agents.html").read_text(encoding="utf-8")
        for command in ("py -m pip install --user pipx", "mkdir runthere-test"):
            self.assertIn('data-copy><pre tabindex="0"><code>' + command, windows)
        self.assertIn('data-copy="prompt"><pre tabindex="0"><code>Run `runthere check`', agents)
        for lang in ("text", ""):
            self.assertNotIn("data-copy", build.code_block(lang, "sample output"))

    def test_internal_links_work_under_the_project_path(self):
        checked = 0
        for name, page in self.pages.items():
            # A missing page can be asked for at any depth.
            address = SITE + ("no/such/page" if name == "404.html" else name)
            base = urljoin(address, page.base) if page.base else address
            for tag, _, rel, link in page.links:
                url = urlsplit(urljoin(base, link))
                if url.netloc != urlsplit(SITE).netloc:
                    continue
                checked += 1
                with self.subTest(page=name, link=link):
                    self.assertTrue(url.path.startswith("/runthere/"), url.path)
                    target = unquote(url.path[len("/runthere/"):]) or "index.html"
                    self.assertTrue((self.out / target).is_file(), "no such file")
                    if url.fragment and target in self.pages:
                        self.assertIn(unquote(url.fragment), self.pages[target].ids)
        self.assertGreater(checked, 200)

    def test_links_to_documents_stay_on_the_site(self):
        documents = [ROOT / "README.md", *(ROOT / "docs").glob("*.md")] + [
            ROOT / name for name in ("SECURITY.md", "CONTRIBUTING.md", "CHANGELOG.md",
                                     "CODE_OF_CONDUCT.md")]
        away = {"%s/blob/main/%s" % (GITHUB, path.relative_to(ROOT).as_posix()) for path in documents}
        for name, page in self.pages.items():
            for _, _, _, link in page.links:
                with self.subTest(page=name, link=link):
                    self.assertNotIn(link.partition("#")[0], away)

    def test_nothing_is_loaded_from_another_site(self):
        for name, page in self.pages.items():
            for tag, _, rel, link in page.links:
                if tag != "a" and rel != "canonical":
                    with self.subTest(page=name, link=link):
                        self.assertEqual(urlsplit(link).scheme, "")

    def test_the_front_page_takes_status_safety_and_commands_from_the_readme(self):
        home = self.pages["index.html"].text()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        status = re.search(r"(?m)^> \*\*Status:\*\* (.+)$", readme)[1]
        self.assertIn(status.replace("`", ""), home)
        self.assertIn("A token lets its holder run any command on the worker", home)
        self.assertIn("runthere run --changed -- make", home)
        for line in re.findall(r"(?m)^(?:uv tool|pipx|brew) install .+$", readme):
            self.assertIn(line, home)

    def test_the_readme_demo_is_part_of_the_site(self):
        demo = ROOT / "docs" / "assets" / "demo.svg"
        self.assertEqual((self.out / "assets" / "demo.svg").read_bytes(), demo.read_bytes())

    def test_a_page_has_one_table_of_contents(self):
        # The site lists the headings beside the text, so the list kept for GitHub is dropped.
        for name, page in self.pages.items():
            with self.subTest(page=name):
                self.assertNotIn("contents", page.ids)

    def test_platforms_are_not_overstated(self):
        for name, page in self.pages.items():
            with self.subTest(page=name):
                self.assertNotIn("through WSL2", page.text())

    def test_llms_txt_lists_the_markdown_of_every_document(self):
        text = (self.out / "llms.txt").read_text(encoding="utf-8")
        self.assertRegex(text, r"\A# runthere\n\n> runthere is [^\n]+\n")
        self.assertEqual(re.findall(r"(?m)^## (.+)$", text), ["Start here", "Reference", "Optional"])
        raw = "https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/"
        listed = re.findall(r"(?m)^- \[[^\]]+\]\((\S+)\): \S", text)
        documents = {"README.md", "SECURITY.md", "CONTRIBUTING.md", "CHANGELOG.md",
                     "CODE_OF_CONDUCT.md"} | {"docs/" + p.name for p in (ROOT / "docs").glob("*.md")}
        self.assertEqual(sorted(listed), sorted(raw + name for name in documents))

    def test_transcripts_show_no_real_machine(self):
        for path in (HERE / "demo").glob("*.txt"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(transcript=path.name):
                self.assertNotRegex(text, r"/(home|Users|tmp)/")
                self.assertNotRegex(text, r"rt_[\w-]{20}")
                for address in re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", text):
                    self.assertTrue(address.startswith("192.168.1."), address)


class WorkflowTests(unittest.TestCase):
    def test_actions_are_pinned_by_commit(self):
        text = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        used = re.findall(r"(?m)^[ -]*uses: *(\S+)", text)
        self.assertGreaterEqual(len(used), 5)
        for action in used:
            with self.subTest(action=action):
                self.assertRegex(action, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
