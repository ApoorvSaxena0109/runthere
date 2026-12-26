"""Translations of README.md may fall behind the English, but must never tell
people to type, or open, something that the English does not."""

import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_translations",
                                              ROOT / "i18n" / "check_translations.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

ENGLISH = """# runthere

[Install](#install) it on both machines, then see [the guide](https://example.org/guide).

## Install

```bash
runthere serve
```

Then type `runthere check`.
"""

# The same document with its prose and headings translated.
SPANISH = """# runthere

[Instalar](#instalación): en las dos máquinas. Vea [la guía](https://example.org/guide).

## Instalación

```bash
runthere serve
```

Luego escriba `runthere check`.
"""


class CommittedTranslations(unittest.TestCase):
    def test_nothing_is_broken(self):
        # Being behind the English is a warning; `check_translations.py` lists those.
        self.assertEqual(tool.check(ROOT)[0], [])


class CheckerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "i18n").mkdir()
        self.write("README.md", tool.bar() + "\n" + ENGLISH)
        for code, _ in tool.LANGUAGES:
            self.translate(code, ENGLISH)

    def write(self, name, text):
        (self.root / name).write_bytes(text.encode("utf-8"))

    def translate(self, code, body, header=None):
        header = header or tool.header(tool.read(self.root / "README.md"))
        self.write("i18n/README.%s.md" % code, "%s\n%s\n%s" % (header, tool.bar(code), body))

    def found(self):
        errors, warnings = tool.check(self.root)
        return ([message for _, message in errors], [message for _, message in warnings])

    def assert_error(self, text):
        errors = self.found()[0]
        self.assertTrue(any(text in message for message in errors), errors)

    def change_english(self, old, new):
        readme = tool.read(self.root / "README.md")
        self.assertIn(old, readme)
        self.write("README.md", readme.replace(old, new))

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True, encoding="utf-8")

    def init_history(self):
        self.git("init", "--quiet")
        self.git("config", "user.name", "Translation test")
        self.git("config", "user.email", "translation-test@example.invalid")
        self.git("add", "README.md")
        self.git("commit", "--quiet", "-m", "English v1")

    def diff(self, language="es"):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = tool.main(["--root", str(self.root), "--diff", language])
        return status, output.getvalue()

    def test_a_faithful_translation_passes(self):
        self.translate("es", SPANISH)
        self.assertEqual(self.found(), ([], []))

    def test_windows_line_endings_make_no_difference(self):
        readme = tool.read(self.root / "README.md")
        self.write("README.md", readme.replace("\n", "\r\n"))
        self.assertEqual(self.found(), ([], []))

    def test_a_changed_code_block_fails(self):
        self.translate("es", SPANISH.replace("runthere serve", "runthere servir"))
        self.assert_error("code block missing or changed")

    def test_a_comment_added_to_a_code_block_fails(self):
        self.translate("es", SPANISH.replace("runthere serve", "runthere serve  # compartir"))
        self.assert_error("code block missing or changed")

    def test_a_translated_command_in_the_text_fails(self):
        self.translate("es", SPANISH.replace("`runthere check`", "`runthere comprobar`"))
        self.assert_error("inline code missing or changed")

    def test_a_changed_link_target_fails(self):
        self.translate("es", SPANISH.replace("example.org/guide", "example.net/guide"))
        self.assert_error("link target missing or changed")

    def test_an_added_address_fails(self):
        self.translate("es", SPANISH + "\nhttps://example.net/more\n")
        self.assert_error("link target not in the English")

    def test_a_link_to_a_heading_that_is_not_there_fails(self):
        self.translate("es", SPANISH.replace("](#instalación)", "](#install)"))
        self.assert_error("no heading for link")

    def test_a_link_to_the_wrong_heading_fails(self):
        self.translate("es", SPANISH.replace("](#instalación)", "](#runthere)"))
        self.assert_error("lead to other headings")

    def test_a_missing_heading_fails(self):
        self.translate("es", SPANISH + "\n## Otra\n")
        self.assert_error("the headings differ")

    def test_new_english_text_only_warns(self):
        self.translate("es", SPANISH)
        self.change_english("## Install", "## New\n\nRun `runthere jobs`.\n\n```bash\nrunthere jobs\n```\n\n## Install")
        errors, warnings = self.found()
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), len(tool.LANGUAGES))
        self.assertIn("older README.md; new in English: code block, inline code, heading", warnings[-1])

    def test_a_command_that_the_english_dropped_fails_although_it_is_behind(self):
        self.translate("es", SPANISH)
        self.change_english("runthere serve", "runthere serve --bind 127.0.0.1")
        self.assert_error("code block that the English no longer has")

    def test_a_placeholder_warns_and_may_not_hold_commands(self):
        pending = "<!-- i18n-source: README.md pending -->"
        self.translate("es", "# runthere\n\nPending.\n", header=pending)
        self.assertEqual(self.found(), ([], ["not translated yet"]))
        self.translate("es", "Type `runthere serve`.\n", header=pending)
        self.assert_error("marked pending")

    def test_a_translation_needs_its_first_line(self):
        self.translate("es", SPANISH, header="<!-- translated -->")
        self.assert_error("the first line must be")

    def test_a_missing_or_unknown_file_fails(self):
        (self.root / "i18n" / "README.es.md").rename(self.root / "i18n" / "README.xx.md")
        self.assert_error("not a known language")
        self.assert_error("the language bar links to it")

    def test_the_language_bars_can_be_rewritten(self):
        self.write("README.md", ENGLISH)
        self.write("i18n/README.es.md",
                   tool.header(ENGLISH) + "\n" + SPANISH)
        self.assert_error("language bar")
        self.assertEqual(tool.fix_bars(self.root), ["README.md", "i18n/README.es.md"])
        self.assertEqual(self.found(), ([], []))
        self.assertEqual(tool.fix_bars(self.root), [])

    def test_diff_says_when_the_translation_is_current(self):
        status, output = self.diff()
        self.assertEqual(status, 0)
        self.assertIn("translation is current", output)

    def test_diff_shows_changes_since_the_recorded_readme(self):
        self.init_history()
        old_header = tool.header(tool.read(self.root / "README.md"))
        self.change_english("Then type `runthere check`.",
                            "Then type `runthere status`.\n\nNew note.")
        self.git("add", "README.md")
        self.git("commit", "--quiet", "-m", "English v2")
        self.translate("es", SPANISH, header=old_header)

        status, output = self.diff()

        self.assertEqual(status, 0)
        self.assertIn("runthere check", output)
        self.assertIn("runthere status", output)
        self.assertIn("New note.", output)

    def test_diff_explains_when_the_source_is_not_in_local_history(self):
        self.init_history()
        self.translate("es", SPANISH,
                       header="<!-- i18n-source: README.md sha256:0000000000000000 -->")

        status, output = self.diff()

        self.assertEqual(status, 1)
        self.assertIn("not in local Git history", output)
        self.assertIn("may be shallow", output)


if __name__ == "__main__":
    unittest.main()
