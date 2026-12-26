"""The documents must not drift: their links and anchors lead somewhere, and the
`runthere` commands they tell people to type are commands that exist."""

import contextlib
import io
import re
import shlex
import unittest
from pathlib import Path

from runthere.cli import UsageExit, expand_short_form, parse

ROOT = Path(__file__).resolve().parents[1]
HERE = "https://github.com/ApoorvSaxena0109/runthere/"
RAW = "https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/"
REQUIRED = ("README.md", "SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "CHANGELOG.md",
            "docs/getting-started.md", "docs/reference.md", "docs/agents.md",
            "docs/troubleshooting.md", "docs/security.md")


def documents() -> list:
    return sorted(ROOT.glob("*.md")) + sorted((ROOT / "docs").glob("*.md"))


def split(path: Path) -> tuple:
    """The prose of a document, and its fenced blocks as `(language, lines)`."""
    prose, blocks, current = [], [], None
    for line in path.read_text(encoding="utf-8").split("\n"):
        fence = re.match(r"\s*```(\w*)", line)
        if fence:
            if current is None:
                current = (fence[1], [])
                blocks.append(current)
            else:
                current = None
        elif current is None:
            prose.append(line)
        else:
            current[1].append(line.strip())
    return prose, blocks


def anchors(path: Path) -> set:
    """The anchors GitHub gives the headings of a document."""
    found: dict = {}
    for line in split(path)[0]:
        heading = re.match(r"#{1,6} +(.*)", line)
        if not heading:
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading[1].strip())
        slug = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
        number = found.get(slug, -1) + 1
        found[slug] = number
        if number:
            found[f"{slug}-{number}"] = 0
    return set(found)


def links(path: Path) -> list:
    text = "\n".join(split(path)[0])
    return (re.findall(r"\]\(([^)\s]+)\)", text)
            + re.findall(r"""(?:src|srcset|href)=["']([^"']+)["']""", text))


def commands(line: str) -> list:
    """The `runthere` commands on a line of shell, as lists of words."""
    if "runthere " not in line or line.startswith("#"):
        return []
    found: list = [[]]
    for word in shlex.split(line, comments=True):
        if word == "&&":
            found.append([])
        else:
            found[-1].append(word)
    return [words for words in found
            if words[:1] == ["runthere"]
            or (words[1:2] == ["runthere"] and words[0].startswith("RUNTHERE_"))]


class HelpTests(unittest.TestCase):
    def help_text(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            parse([*args, "--help"])
        self.assertEqual(exc.exception.code, 0)
        return output.getvalue()

    def test_main_help_links_to_the_guide_and_troubleshooting(self):
        help_text = self.help_text()
        for name in ("getting-started.md", "troubleshooting.md"):
            self.assertIn(HERE + "blob/main/docs/" + name, help_text)

    def test_command_help_has_separate_examples_that_parse(self):
        for command in ("run", "wait", "pull"):
            with self.subTest(command=command):
                text = self.help_text(command)
                _, heading, epilog = text.partition("Examples:\n")
                self.assertTrue(heading)
                examples = [shlex.split(line) for line in epilog.splitlines() if line.strip()]
                self.assertIn(len(examples), (2, 3))
                for argv in examples:
                    self.assertEqual(argv[:2], ["runthere", command])
                    self.assertEqual(parse(argv[1:]).action, command)


class DocumentTests(unittest.TestCase):
    def test_contributor_module_map(self):
        guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        section = guide.split("## Where things are\n", 1)[1].split("\n## ", 1)[0]
        rows = [line.split("|")[1] for line in section.splitlines() if line.startswith("|")]
        for module in (ROOT / "src" / "runthere").glob("*.py"):
            if module.name not in {"__init__.py", "__main__.py"}:
                self.assertTrue(any(f"`{module.name}`" in cell for cell in rows), module.name)

    def test_the_documents_are_there(self):
        for name in REQUIRED:
            self.assertTrue((ROOT / name).is_file(), name)

    def test_links_and_anchors_lead_somewhere(self):
        for document in documents():
            for link in links(document):
                base = document.parent
                if link.startswith(RAW):
                    link, base = link[len(RAW):], ROOT
                elif link.startswith((HERE + "blob/main/", HERE + "tree/main/")):
                    link, base = link.split("/main/", 1)[1], ROOT
                elif "://" in link:
                    continue
                target, _, anchor = link.partition("#")
                target = (base / target) if target else document
                with self.subTest(document=document.name, link=link):
                    self.assertTrue(target.exists(), "no such file")
                    if anchor:
                        self.assertIn(anchor, anchors(target))

    def test_the_copy_for_skill_directories_is_the_skill(self):
        skill = ROOT / "src" / "runthere" / "SKILL.md"
        copy = ROOT / "skills" / "runthere" / "SKILL.md"
        if not copy.is_file() or copy.read_bytes() != skill.read_bytes():
            self.fail("skills/runthere/SKILL.md is missing or out of date: "
                      "copy src/runthere/SKILL.md over it")

    def test_the_readme_has_a_table_of_contents(self):
        listed = {link[1:] for link in links(ROOT / "README.md") if link.startswith("#")}
        sections = {re.sub(r"[^\w\- ]", "", line[3:].lower()).replace(" ", "-")
                    for line in split(ROOT / "README.md")[0] if line.startswith("## ")}
        self.assertEqual(sections - listed - {"contents"}, set())

    def test_the_commands_shown_are_understood(self):
        checked = 0
        for document in documents() + [ROOT / "src" / "runthere" / "SKILL.md"]:
            for language, lines in split(document)[1]:
                if language != "bash":
                    continue
                for line in lines:
                    for words in commands(line):
                        argv = words[words.index("runthere") + 1:]
                        with self.subTest(document=document.name, command=line):
                            checked += 1
                            if argv in (["--version"], ["--help"]):
                                continue
                            with contextlib.redirect_stderr(io.StringIO()):
                                try:
                                    parse(expand_short_form(argv))
                                except UsageExit as exc:
                                    self.fail(str(exc))
        self.assertGreater(checked, 30)


if __name__ == "__main__":
    unittest.main()
