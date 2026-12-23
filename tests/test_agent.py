"""`runthere agent install` and `show`, and the skill they hand out."""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_cli import environment

from runthere import agent, cli


class AgentCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.shared = self.home / ".agents" / "skills" / "runthere"
        self.claude = self.home / ".claude" / "skills" / "runthere"

    def cli(self, *args, **env):
        settings = environment(self.root / "state", HOME=str(self.home), **env)
        if "CLAUDE_CONFIG_DIR" not in env:
            settings.pop("CLAUDE_CONFIG_DIR", None)
        return subprocess.run([sys.executable, "-m", "runthere", "agent", *args],
                              cwd=self.project, env=settings, capture_output=True, text=True,
                              timeout=60)

    def install(self, *args, **env):
        result = self.cli("install", *args, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def text(self) -> str:
        return self.cli("show").stdout

    def everything(self, folder: Path) -> list:
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


class InstallTests(AgentCase):
    def test_for_every_agent_of_the_user(self):
        self.install()
        self.assertEqual((self.shared / "SKILL.md").read_text(), self.text())
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(os.readlink(self.claude), "../../.agents/skills/runthere")
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())
        self.install()  # again changes nothing
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(self.everything(self.home / ".agents"),
                         ["skills", "skills/runthere", "skills/runthere/SKILL.md"])

    def test_claude_config_dir(self):
        config = self.root / "elsewhere"
        self.install(CLAUDE_CONFIG_DIR=str(config))
        self.assertEqual((config / "skills" / "runthere" / "SKILL.md").read_text(), self.text())
        self.assertFalse((self.home / ".claude").exists())

    def test_an_existing_folder_is_updated_in_place(self):
        self.claude.mkdir(parents=True)
        (self.claude / "SKILL.md").write_text("old")
        (self.claude / "notes").write_text("mine")
        self.install()
        self.assertFalse(self.claude.is_symlink())
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())
        self.assertEqual((self.claude / "notes").read_text(), "mine")

    def test_a_skills_folder_that_is_already_shared(self):
        (self.home / ".agents" / "skills").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "skills").symlink_to("../.agents/skills")
        self.install()
        self.assertFalse(self.shared.is_symlink())
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())

    def test_links_are_replaced_and_never_written_through(self):
        other = self.root / "other"
        other.mkdir()
        (other / "SKILL.md").write_text("theirs")
        (other / "kept").write_text("theirs")
        self.claude.parent.mkdir(parents=True)
        self.claude.symlink_to(other)
        self.shared.mkdir(parents=True)
        (self.shared / "SKILL.md").symlink_to(other / "kept")
        self.install()
        self.assertEqual((other / "SKILL.md").read_text(), "theirs")
        self.assertEqual((other / "kept").read_text(), "theirs")
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())

    def test_a_copy_where_linking_fails(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), \
                mock.patch.object(agent.os, "symlink", side_effect=OSError("no links here")):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            done = agent.install()
        self.assertEqual([entry["how"] for entry in done], ["written", "copy"])
        self.assertFalse(self.claude.is_symlink())
        self.assertEqual((self.claude / "SKILL.md").read_bytes(), agent.SKILL.read_bytes())

    def test_into_a_project(self):
        (self.project / "CLAUDE.md").write_text("the user's")
        (self.project / "AGENTS.md").write_text("the user's")
        done = json.loads(self.install("--project", "--json").stdout)
        self.assertEqual(done["data"]["installed_total"], 2)
        self.assertEqual(os.readlink(self.project / ".claude" / "skills" / "runthere"),
                         "../../.agents/skills/runthere")
        self.assertEqual((self.project / ".claude/skills/runthere/SKILL.md").read_text(),
                         self.text())
        self.assertEqual([p.name for p in self.home.iterdir()], [])
        self.assertEqual((self.project / "CLAUDE.md").read_text(), "the user's")
        self.assertEqual((self.project / "AGENTS.md").read_text(), "the user's")

    def test_a_project_that_leads_outside_gets_nothing(self):
        outside = self.root / "outside"
        for link in (".agents", ".claude", ".agents/skills", ".claude/skills/runthere",
                     ".agents/skills/runthere/SKILL.md"):
            with self.subTest(link=link):
                outside.mkdir(exist_ok=True)
                path = self.project / link
                path.parent.mkdir(parents=True, exist_ok=True)
                target = outside / "file" if link.endswith(".md") else outside
                path.symlink_to(target)
                result = self.cli("install", "--project")
                self.assertEqual(result.returncode, 125, result.stderr)
                self.assertIn("outside the project", result.stderr)
                self.assertEqual(list(outside.iterdir()), [])
                self.assertEqual([p for p in self.project.rglob("SKILL.md")
                                  if not p.is_symlink()], [])
                path.unlink()

    def test_one_copy_into_another_folder(self):
        folder = self.root / "skills"
        self.install("--dir", str(folder))
        self.assertEqual((folder / "runthere" / "SKILL.md").read_text(), self.text())
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.cli("install", "--dir", str(folder), "--project").returncode, 2)

    def test_the_old_command_is_gone(self):
        with self.assertRaises(cli.UsageExit), mock.patch("sys.stderr"):
            cli.parse(["skill"])


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.text = agent.SKILL.read_text()

    def test_front_matter(self):
        _, front, body = self.text.split("---\n", 2)
        fields = dict(line.split(": ", 1) for line in front.splitlines())
        self.assertEqual(set(fields), {"name", "description"})
        self.assertEqual(fields["name"], "runthere")
        self.assertLess(len(self.text.splitlines()), 500)
        self.assertTrue(body.strip())

    def test_every_command_in_it_parses(self):
        commands = re.findall(r"(?m)^(runthere [^\n]*)$", self.text)
        commands += re.findall(r"`(runthere [^`\n]*)`", self.text)
        self.assertGreater(len(commands), 6)
        for command in commands:
            words = shlex.split(command.replace("JOB_ID", "0" * 12))[1:]
            with self.subTest(command=command):
                cli.parse(cli.expand_short_form(words))

    def test_it_keeps_agents_away_from_pairing_and_the_default(self):
        for command in re.findall(r"(?m)^(runthere [^\n]*)$", self.text):
            self.assertNotIn(command.split()[1], ("pair", "login", "token", "new-token", "use"))


if __name__ == "__main__":
    unittest.main()
