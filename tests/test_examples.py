"""The scripts in examples/ run to the end on loopback and do what they say.

The container example starts containers, so it runs only when asked for:
RUNTHERE_DOCKER_TESTS=1, with Node.js and the node:20-alpine image on this computer.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import runthere

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PACKAGE_PARENT = str(Path(runthere.__file__).resolve().parents[1])


@unittest.skipIf(sys.platform == "win32", "the examples start workers, which need Linux or macOS")
class ExampleTests(unittest.TestCase):
    seconds = 240  # an example that takes longer is stopped

    def run_example(self, name: str) -> str:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        (root / "tmp").mkdir()
        env = {**os.environ, "HOME": str(root), "TMPDIR": str(root / "tmp"),
               "RUNTHERE_HOME": str(root / ".runthere"), "RUNTHERE_SRC": PACKAGE_PARENT,
               "PYTHON": sys.executable}
        # The long job's client is hung up, which a suite run under nohup would pass on.
        process = subprocess.Popen(
            ["sh", str(EXAMPLES / name / "run.sh")], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),
        )
        try:
            output = process.communicate(timeout=self.seconds)[0]
        except subprocess.TimeoutExpired:
            # The client's and the workers' logs, read before the script's clean-up removes them.
            logs = "".join(f"\n--- {log.name} ---\n{log.read_text(errors='replace')}"
                           for log in sorted((root / "tmp").glob("*/*.log")))
            self.fail(f"{name} was still running after {self.seconds} s\n{self.stop(process)}{logs}")
        finally:
            if process.poll() is None:
                self.stop(process)
        self.assertEqual(process.returncode, 0, output)
        if sys.platform.startswith("linux"):  # elsewhere other tools may use TMPDIR
            self.assertEqual(list((root / "tmp").iterdir()), [], output)
        return output

    @staticmethod
    def stop(process) -> str:
        """End the script and the workers it started. Returns what it had printed."""
        os.killpg(process.pid, signal.SIGTERM)
        try:
            return process.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            return process.communicate(timeout=30)[0]

    def test_a_hung_example_shows_what_it_printed(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        script = Path(temporary.name, "hung", "run.sh")
        script.parent.mkdir()
        script.write_text('T=$(mktemp -d "$TMPDIR/hung.XXXXXX")\necho from the client >"$T/client.log"\n'
                          'echo from the worker >"$T/box.log"\ntrap \'rm -rf "$T"; exit 1\' TERM\n'
                          'echo from the script\nsleep 30\n')
        with mock.patch.dict(globals(), EXAMPLES=Path(temporary.name)), \
                mock.patch.object(self, "seconds", 5), \
                self.assertRaises(self.failureException) as caught:
            self.run_example("hung")
        for part in ("from the script", "from the client", "from the worker"):
            self.assertIn(part, str(caught.exception))

    def assert_in_order(self, output: str, *parts: str):
        place = 0
        for part in parts:
            found = output.find(part, place)
            self.assertGreaterEqual(found, 0, f"{part!r} not found in order in:\n{output}")
            place = found + len(part)

    def test_linux_tests_from_laptop(self):
        output = self.run_example("linux-tests-from-laptop")
        self.assert_in_order(output, '"state": "failed", "exit_code": 1', "[exit 1]",
                             "(sizes.py fixed on the client)", "1 of 2 files", "succeeded",
                             "[exit 0]")

    @unittest.skipUnless(shutil.which("make"), "needs make")
    def test_incremental_build(self):
        output = self.run_example("incremental-build")
        self.assertEqual(output.count("cp heading.txt heading.out"), 1)
        self.assert_in_order(output, "cp heading.txt heading.out", "cp body.txt body.out",
                             "[exit 0]", "(body.txt updated on the client)", "cp body.txt body.out",
                             "[exit 0]", "$ cat result.txt", "Shopping list", "Pears", "[exit 0]")

    def test_long_job(self):
        output = self.run_example("long-job")
        self.assert_in_order(output, "step 3/12", "[client gone, exit 129]", "running",
                             "step 12/12", "succeeded", '{"step": 7, "score": 0}',
                             "leaving on purpose", "is still running", "[exit 75]",
                             "step 12/12", "succeeded", "[exit 0]")

    def test_long_analysis(self):
        output = self.run_example("long-analysis")
        self.assert_in_order(output, "$ runthere run --workspace --detach",
                             "uploaded project/: 2 of 2 files", "submitted job",
                             "succeeded", '"rows": 4',
                             "run --workspace --detach", "data/ left out", "succeeded",
                             '"rows": 4')

    def test_container_for_agent_code(self):
        if os.environ.get("RUNTHERE_DOCKER_TESTS") != "1":
            self.skipTest("starts containers: set RUNTHERE_DOCKER_TESTS=1")
        self.assertTrue(shutil.which("docker") and shutil.which("node"), "needs docker and node")
        output = self.run_example("container-for-agent-code")
        self.assert_in_order(output, "found a file outside the project and deleted it",
                             "has a network", "the file is GONE",
                             "the file outside the project is not visible from here",
                             "has no network besides loopback", "the file is still there")

    def test_several_workers(self):
        output = self.run_example("several-workers")
        self.assert_in_order(output, "(worker 'alpha' started", "(worker 'beta' started",
                             "$ runthere hosts", "alpha", "beta",
                             "$ runthere check",
                             "$ runthere run --host alpha", "succeeded", "[exit 0]",
                             "$ runthere run --host beta", "succeeded", "[exit 0]")

    def test_uv_project(self):
        if not shutil.which("uv"):
            self.skipTest("needs uv on PATH")
        output = self.run_example("uv-project")
        self.assert_in_order(output, "result: 55", "succeeded", "[exit 0]",
                             "result: 55", "succeeded", "[exit 0]")

    def test_every_example_is_covered_and_linked(self):
        names = sorted(path.parent.name for path in EXAMPLES.glob("*/run.sh"))
        self.assertEqual(names, ["container-for-agent-code", "incremental-build", "linux-tests-from-laptop",
                                 "long-analysis", "long-job", "python-venv-cache", "several-workers",
                                 "uv-project"])
        index = (EXAMPLES / "README.md").read_text(encoding="utf-8")
        for name in names:
            self.assertIn(f"]({name}/)", index)
            self.assertTrue((EXAMPLES / name / "README.md").is_file())
        for document in EXAMPLES.rglob("*.md"):
            for link in re.findall(r"\]\(([^)\s#]+)", document.read_text(encoding="utf-8")):
                if "://" not in link:
                    self.assertTrue((document.parent / link).exists(), f"{document}: {link}")

    def test_python_venv_cache(self):
        python = shutil.which("python3")
        if python is None or subprocess.run(
                [python, "-m", "ensurepip", "--version"], capture_output=True, check=False).returncode:
            self.skipTest("python3 needs ensurepip (python3-venv on Debian or Ubuntu)")
        output = self.run_example("python-venv-cache")
        self.assert_in_order(output, "Created the cached virtual environment", "answer: 42", "[exit 0]",
                             "Reusing the cached virtual environment", "answer: 42", "[exit 0]")


if __name__ == "__main__":
    unittest.main()
