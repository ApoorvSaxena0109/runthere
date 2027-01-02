"""What a release depends on: the version, the changelog entry, the package
metadata, the page PyPI would show and the workflow that publishes.

Python 3.9 has no tomllib, so pyproject.toml is read as text.
"""

import json
import re
import unittest
from pathlib import Path

from runthere import __version__

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"  # not part of the sdist
SITE = "https://apoorvsaxena0109.github.io/runthere/"


def read(*parts) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def changelog_entry() -> tuple:
    """The heading of this version's section of CHANGELOG.md, and its text."""
    found = re.search(rf"(?m)^## \[{re.escape(__version__)}\] - (.*)\n((?:(?!## |\[[^\]\n]*\]: ).*\n)*)",
                      read("CHANGELOG.md"))
    return (found[1], found[2]) if found else ("", "")


class VersionTests(unittest.TestCase):
    def test_the_two_version_numbers_agree(self):
        declared = re.search(r'(?m)^version = "([^"]+)"$', read("pyproject.toml"))[1]
        self.assertEqual(declared, __version__)

    def test_the_changelog_has_a_dated_entry_for_this_version(self):
        date, text = changelog_entry()
        self.assertRegex(date, r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(text.strip())

    def test_the_changelog_entry_works_as_release_notes(self):
        # The entry is copied to the GitHub release, where a relative link leads nowhere.
        links = re.findall(r"\]\(([^)\s]+)\)", changelog_entry()[1])
        self.assertEqual([link for link in links if not link.startswith("https://")], [])


class DirectoryTests(unittest.TestCase):
    """What the places that list agent tools read from this repository."""

    def test_it_installs_as_a_claude_code_plugin(self):
        plugin = json.loads(read(".claude-plugin", "plugin.json"))
        market = json.loads(read(".claude-plugin", "marketplace.json"))
        self.assertEqual((plugin["name"], plugin["version"]), ("runthere", __version__))
        self.assertEqual([(one["name"], one["source"]) for one in market["plugins"]], [("runthere", "./")])
        self.assertTrue((ROOT / "skills" / "runthere" / "SKILL.md").is_file())  # where it looks

    def test_the_mcp_registry_can_tell_whose_package_it_is(self):
        server = json.loads(read("server.json"))
        # The registry looks for this line in the description that PyPI shows.
        self.assertIn(f"<!-- mcp-name: {server['name']} -->", read("README.md"))
        package = server["packages"][0]
        self.assertEqual((package["identifier"], server["version"], package["version"]),
                         ("runthere", __version__, __version__))
        self.assertEqual([one["value"] for one in package["packageArguments"]], ["mcp"])


class ShownVersionTests(unittest.TestCase):
    """The places where the version is written by hand."""

    NUMBER = r"\d+\.\d+\.\d+(?:(?:a|b|rc|\.post|\.dev)\d+)*"

    def test_the_status_note_of_the_readme_and_its_translations(self):
        for path in [ROOT / "README.md", *sorted(ROOT.glob("i18n/README.*.md"))]:
            with self.subTest(file=path.name):
                notes = re.findall(r"(?m)^> .*$", path.read_text(encoding="utf-8"))
                shown = [found for note in notes for found in re.findall(self.NUMBER, note)]
                self.assertEqual(shown, [__version__])

    def test_the_version_in_sample_output(self):
        paths = [ROOT / "README.md", *ROOT.glob("i18n/README.*.md"),
                 ROOT / "docs" / "assets" / "demo.svg",
                 ROOT / "docs" / "assets" / "demo-tailscale.svg",
                 ROOT / "examples" / "several-workers" / "README.md",
                 # Not part of the sdist.
                 *ROOT.glob("website/demo/*.txt"),
                 *ROOT.glob(".github/ISSUE_TEMPLATE/bug_report.yml")]
        for path in paths:
            name = path.relative_to(ROOT).as_posix()
            with self.subTest(file=name):
                text = path.read_text(encoding="utf-8")
                for shown in re.findall(rf"runthere ({self.NUMBER})", text):
                    self.assertEqual(shown, __version__, f"{name} shows an old version")


class MetadataTests(unittest.TestCase):
    def test_the_project_links_include_the_website(self):
        text = read("pyproject.toml")
        urls = dict(re.findall(r'(?m)^(\w+) = "(https://[^"]+)"$', text))
        self.assertEqual(urls.get("Homepage"), SITE)
        self.assertLessEqual({"Documentation", "Repository", "Issues", "Changelog"}, set(urls))

    def test_the_classifiers_list_the_python_versions_ci_tests(self):
        if not WORKFLOWS.is_dir():
            self.skipTest("the workflows are not part of the source archive")
        matrix = re.search(r"(?m)^ +python: \[(.+)\]$", read(".github", "workflows", "ci.yml"))[1]
        tested = re.findall(r'"(3\.\d+)"', matrix)
        listed = re.findall(r'"Programming Language :: Python :: (3\.\d+)"', read("pyproject.toml"))
        self.assertEqual(listed, tested)


class ReadmeAsPackagePageTests(unittest.TestCase):
    """PyPI shows the README of the release, and it cannot be changed afterwards."""

    def test_every_link_and_image_is_absolute(self):
        text = read("README.md")
        links = (re.findall(r"\]\(([^)\s]+)\)", text)
                 + re.findall(r"""(?:src|srcset|href)=["']([^"']+)["']""", text))
        self.assertEqual([link for link in links if not link.startswith(("https://", "#"))], [])

    def test_it_does_not_say_that_there_is_no_release(self):
        text = " ".join(read("README.md").lower().split())
        for claim in ("no release", "not on pypi", "not yet on pypi", "unreleased"):
            self.assertNotIn(claim, text)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        if not WORKFLOWS.is_dir():
            self.skipTest("the workflows are not part of the source archive")

    def test_every_action_is_pinned_to_a_commit(self):
        for workflow in sorted(WORKFLOWS.glob("*.yml")):
            for used in re.findall(r"(?m)^\s*(?:- )?uses: (\S+)", workflow.read_text()):
                if used.startswith("./"):
                    continue
                with self.subTest(workflow=workflow.name, action=used):
                    self.assertRegex(used, r"@[0-9a-f]{40}$")

    def test_the_registry_is_told_last_and_its_program_is_checked(self):
        text = read(".github", "workflows", "release.yml")
        job = text[text.index("\n  mcp-registry:\n"):]
        self.assertIn("needs: pypi\n", job)
        self.assertRegex(job, r"releases/download/v[\d.]+/")
        self.assertRegex(job, r"SHA256: [0-9a-f]{64}\n")
        self.assertLess(job.index("sha256sum --check"), job.index("tar -xzf"))

    def test_publishing_to_pypi_is_opt_in_and_uses_no_stored_token(self):
        text = read(".github", "workflows", "release.yml")
        job = text[text.index("\n  pypi:\n"):text.index("\n  mcp-registry:\n")]
        self.assertIn("if: vars.PUBLISH_TO_PYPI == 'true'", job)
        self.assertIn("id-token: write", job)
        self.assertRegex(job, r"environment:\s+name: pypi\n")
        self.assertNotRegex(text, r"secrets\.|password:|PYPI_API_TOKEN")


if __name__ == "__main__":
    unittest.main()
