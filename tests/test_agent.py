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

from runthere import agent, cli, manifest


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
        # Path.home() reads USERPROFILE on Windows, including in the CLI subprocess.
        home = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        home.start()
        self.addCleanup(home.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def require_symlinks(self):
        if os.name == "nt":
            probe = self.root / "probe"
            try:
                probe.symlink_to(self.home, target_is_directory=True)
            except OSError as error:
                if error.winerror == 1314:
                    self.skipTest("Windows requires permission to create symbolic links")
                raise
            probe.unlink()

    def cli(self, *args, **env):
        settings = environment(self.root / "state", **env)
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
    def test_install_explains_what_to_do_next(self):
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                result = self.install("--dir", str(self.root / "skills"), *args)
                self.assertIn("start a new agent session", result.stderr)
                self.assertIn("Run this project's tests on another machine with runthere",
                              result.stderr)
                if args:
                    report = json.loads(result.stdout)
                    self.assertEqual(report["data"]["installed_total"], 1)
                else:
                    self.assertEqual(result.stdout, "")

    def test_for_every_agent_of_the_user(self):
        self.require_symlinks()
        self.install()
        self.assertEqual((self.shared / "SKILL.md").read_text(), self.text())
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(self.claude.readlink().as_posix(), "../../.agents/skills/runthere")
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
        self.require_symlinks()
        (self.home / ".agents" / "skills").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        # Windows cannot follow a link whose target is written with forward slashes.
        (self.home / ".claude" / "skills").symlink_to(os.path.join("..", ".agents", "skills"),
                                                      target_is_directory=True)
        self.install()
        self.assertFalse(self.shared.is_symlink())
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())

    def test_links_are_replaced_and_never_written_through(self):
        self.require_symlinks()
        other = self.root / "other"
        other.mkdir()
        (other / "SKILL.md").write_text("theirs")
        (other / "kept").write_text("theirs")
        self.claude.parent.mkdir(parents=True)
        self.claude.symlink_to(other, target_is_directory=True)
        self.shared.mkdir(parents=True)
        (self.shared / "SKILL.md").symlink_to(other / "kept")
        self.install()
        self.assertEqual((other / "SKILL.md").read_text(), "theirs")
        self.assertEqual((other / "kept").read_text(), "theirs")
        self.assertEqual((self.claude / "SKILL.md").read_text(), self.text())

    def test_a_copy_where_linking_fails(self):
        with mock.patch.object(agent.os, "symlink", side_effect=OSError("no links here")):
            done = agent.install()
        self.assertEqual([entry["how"] for entry in done], ["written", "copy"])
        self.assertFalse(self.claude.is_symlink())
        self.assertEqual((self.claude / "SKILL.md").read_bytes(), agent.SKILL.read_bytes())

    def test_into_a_project(self):
        self.require_symlinks()
        (self.project / "CLAUDE.md").write_text("the user's")
        (self.project / "AGENTS.md").write_text("the user's")
        done = json.loads(self.install("--project", "--json").stdout)
        self.assertEqual(done["data"]["installed_total"], 2)
        self.assertEqual((self.project / ".claude" / "skills" / "runthere").readlink().as_posix(),
                         "../../.agents/skills/runthere")
        self.assertEqual((self.project / ".claude/skills/runthere/SKILL.md").read_text(),
                         self.text())
        self.assertEqual([p.name for p in self.home.iterdir()], [])
        self.assertEqual((self.project / "CLAUDE.md").read_text(), "the user's")
        self.assertEqual((self.project / "AGENTS.md").read_text(), "the user's")

    def test_project_skill_alias_is_not_reported_as_a_skipped_upload(self):
        self.require_symlinks()
        self.install("--project")
        alias = self.project / ".claude" / "skills" / "runthere"
        (self.project / "other-link").symlink_to("nowhere")
        files, _, skipped = manifest.scan(self.project)
        self.assertIn(".agents/skills/runthere/SKILL.md", [entry[0] for entry in files])
        self.assertEqual(skipped, ["other-link"])

        # If the canonical copy is not included, the alias is still an omitted file.
        (self.project / ".runthereignore").write_text(".agents/\n")
        self.assertCountEqual(manifest.scan(self.project)[2],
                              [".claude/skills/runthere", "other-link"])
        (self.project / ".runthereignore").unlink()

        # A link to a different target must still be reported.
        alias.unlink()
        alias.symlink_to(self.project, target_is_directory=True)
        self.assertCountEqual(manifest.scan(self.project)[2],
                              [".claude/skills/runthere", "other-link"])

    def test_a_project_that_leads_outside_gets_nothing(self):
        self.require_symlinks()
        outside = self.root / "outside"
        for link in (".agents", ".claude", ".agents/skills", ".claude/skills/runthere",
                     ".agents/skills/runthere/SKILL.md"):
            with self.subTest(link=link):
                outside.mkdir(exist_ok=True)
                path = self.project / link
                path.parent.mkdir(parents=True, exist_ok=True)
                target = outside / "file" if link.endswith(".md") else outside
                path.symlink_to(target, target_is_directory=target == outside)
                result = self.cli("install", "--project")
                self.assertEqual(result.returncode, 125, result.stderr)
                self.assertIn("outside the project", result.stderr)
                self.assertEqual(list(outside.iterdir()), [])
                self.assertEqual([p for p in self.project.rglob("SKILL.md")
                                  if not p.is_symlink()], [])
                path.unlink()

    def check_broken_skills_link(self, link: Path, *args):
        self.require_symlinks()
        link.parent.mkdir(parents=True, exist_ok=True)
        target = self.root / "missing"
        link.symlink_to(target, target_is_directory=True)
        original = os.readlink(link)

        result = self.cli("install", *args, "--json")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), original)
        self.assertFalse(target.exists())

        message = f"{link} points nowhere; repair the link or remove it and try again"
        self.assertIn(message, result.stderr)
        self.assertEqual(json.loads(result.stdout)["error"], {"type": "usage", "message": message})

    def test_a_broken_claude_skills_link(self):
        self.check_broken_skills_link(self.claude.parent)

    def test_a_broken_shared_skills_link(self):
        self.check_broken_skills_link(self.shared.parent)

    def test_a_broken_ancestor_of_the_dir(self):
        link = self.root / "other"
        self.check_broken_skills_link(link, "--dir", str(link / "skills"))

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

    def test_it_says_how_to_stop_a_job_that_hangs(self):
        for phrase in ("--timeout SECONDS", "`timeout`", "124", "runthere cancel JOB_ID --json"):
            self.assertIn(phrase, self.text)

    def test_it_says_how_to_see_earlier_output(self):
        for phrase in ("`output_tail` holds only the end", "`runthere logs JOB_ID`", "grep -n"):
            self.assertIn(phrase, self.text)

    def test_it_keeps_agents_away_from_pairing_and_the_default(self):
        for command in re.findall(r"(?m)^(runthere [^\n]*)$", self.text):
            self.assertNotIn(command.split()[1], ("pair", "login", "token", "new-token", "use"))


class ShowTests(AgentCase):
    def test_short_is_a_few_lines_without_front_matter(self):
        result = self.cli("show", "--short")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, agent.SHORT)
        self.assertNotIn("---", result.stdout)
        self.assertLess(len(result.stdout.splitlines()), 20)
        for phrase in ("runthere check --json", "run --json", "next",
                       "Never pair", "manage tokens", "runthere agent show"):
            self.assertIn(phrase, result.stdout)

    def test_short_forbids_what_the_skill_forbids(self):
        lines = [line for line in agent.SKILL.read_text().splitlines() if "never run" in line.lower()]
        forbidden = {command.removeprefix("runthere ").replace(" user@host", "")
                     for line in lines for command in re.findall(r"`([^`]+)`", line)} - {"runthere"}
        self.assertGreater(len(forbidden), 12)
        for command in sorted(forbidden | {"worker pause", "worker resume", "worker stop"}):
            with self.subTest(command=command):
                self.assertIn(f"`{command}`", agent.SHORT)

    def test_short_says_how_to_get_results_and_what_75_means(self):
        for phrase in ("`-o PATH`", "`--host NAME`", "not finished, not failed", "`failed`"):
            self.assertIn(phrase, agent.SHORT)

    def test_short_works_with_json(self):
        result = self.cli("show", "--short", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["data"]["skill"], agent.SHORT)


if __name__ == "__main__":
    unittest.main()
