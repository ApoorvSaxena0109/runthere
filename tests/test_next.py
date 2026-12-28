"""What an agent relies on: `--json`, `next` followed until there is none, and `--max-wait`."""

import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_check import CLOSED_TOKEN
from test_cli import environment
from test_results_cli import ResultCommandCase

from runthere import cli, report, results, security
from runthere.client import Worker

KEYS = {"ok", "command", "state", "exit_code", "job", "output_tail", "downloaded",
        "downloaded_total", "conflicts", "conflicts_total", "skipped", "skipped_total",
        "unchanged_total", "data", "error", "next"}


class JobListTests(unittest.TestCase):
    def test_old_unfinished_jobs_keep_their_project_and_position(self):
        states = ["running", "succeeded", "queued"] + ["failed"] * 20
        jobs = [{"id": str(i), "state": state} for i, state in enumerate(states)]
        out = report.Outcome("jobs")
        with mock.patch.object(cli.records, "projects", side_effect=lambda ids: dict.fromkeys(ids, "app")):
            out.data["jobs"] = cli.listed_jobs(jobs)
        data = out.envelope(0)["data"]
        self.assertEqual(data["jobs_total"], 23)
        self.assertEqual([job["id"] for job in data["jobs"]], ["0", "2", *map(str, range(5, 23))])
        self.assertTrue(all(job["project"] == "app" for job in data["jobs"]))

    def test_unfinished_jobs_across_workers_can_exceed_twenty(self):
        out = report.Outcome("jobs")
        active = [{"id": str(i), "state": "uploading"} for i in range(21)]
        out.data["jobs"] = active + [{"id": "last", "state": "succeeded"}]
        self.assertEqual(out.envelope(0)["data"]["jobs"], active)


class JsonCase(ResultCommandCase):
    def json(self, *args, **kwargs) -> dict:
        """One command: its stdout must be exactly one envelope."""
        result = self.cli(*args, **kwargs)
        try:
            reply = json.loads(result.stdout)
        except ValueError:
            self.fail(f"not one JSON object: {result.stdout!r} {result.stderr}")
        self.assertEqual(set(reply), KEYS, result.stdout)
        self.assertEqual(reply["exit_code"], result.returncode, result.stderr)
        self.assertEqual(reply["ok"], result.returncode == 0)
        return reply

    def follow(self, reply: dict, limit: int = 30) -> list:
        """Run `next` until there is none; every envelope on the way."""
        seen = [reply]
        while seen[-1]["next"]:
            self.assertLess(len(seen), limit, "next does not come to an end")
            words = shlex.split(seen[-1]["next"])
            self.assertEqual(words[0], "runthere")
            self.assertIn("--json", words)
            before_command = words[:words.index("--")] if "--" in words else words
            for never in ("-f", "--follow", "--new", "cancel", "rm"):
                self.assertNotIn(never, before_command)
            seen.append(self.json(*words[1:]))
        return seen

    def old(self, name: str, text: str = "x") -> Path:
        """A file whose hash is worth remembering."""
        path = self.project / name
        path.write_text(text)
        os.utime(path, (time.time() - 60, time.time() - 60))
        return path


class NextTests(JsonCase):
    def test_a_failed_job_that_wrote_nothing_is_not_sent_to_an_empty_list(self):
        reply = self.json("run", "--json", "-o", "report.txt", "--", "sh", "-c",
                          "echo no such module; exit 1")
        self.assertEqual((reply["state"], reply["exit_code"], reply["next"]), ("failed", 1, None))
        self.assertIn("did not succeed", reply["error"]["message"])
        self.assertIn("no such module", reply["output_tail"])

    def test_a_slow_job(self):
        first = self.json("run", "--json", "--max-wait", "2", "-o", "out", "--",
                          "sh", "-c", "echo started; sleep 5; echo done > out")
        job = first["job"]["id"]
        self.assertEqual((first["exit_code"], first["state"]), (75, "running"))
        self.assertEqual(first["output_tail"], "started\n")
        self.assertEqual(shlex.split(first["next"]), [
            "runthere", "wait", job, "--json", "--max-wait", "2", "-o", "out",
            "--into", str(self.project)])
        seen = self.follow(first)
        last = seen[-1]
        self.assertGreater(len(seen), 1)
        self.assertEqual((last["command"], last["state"], last["exit_code"]),
                         ("wait", "succeeded", 0))
        self.assertEqual(last["downloaded"], ["out"])
        self.assertEqual((self.project / "out").read_text(), "done\n")

    def test_a_wait_keeps_the_tail_that_was_asked_for(self):
        for tail, shown in (("2", "3\n4\n"), ("0", "")):
            with self.subTest(tail=tail):
                first = self.json("run", "--json", "--new", "--max-wait", "2", "--tail", tail,
                                  "--", "sh", "-c", "seq 1 4; sleep 5")
                job = first["job"]["id"]
                self.assertEqual(first["exit_code"], 75)
                self.assertEqual(shlex.split(first["next"]), [
                    "runthere", "wait", job, "--json", "--max-wait", "2", "--tail", tail])
                again = self.json(*shlex.split(first["next"])[1:])  # still running, or done
                if again["next"]:
                    self.assertIn(f"--tail {tail}", again["next"])
                self.assertEqual(self.follow(again)[-1]["output_tail"], shown)

    def test_the_resume_commands_for_a_person_keep_the_tail(self):
        first = self.cli("run", "--max-wait", "2", "--tail", "7", "--", "sleep", "8")
        self.assertEqual(first.returncode, 75, first.stderr)
        said = [line for line in first.stderr.splitlines() if "runthere wait " in line]
        self.assertEqual(len(said), 2, first.stderr)  # if interrupted, and check again
        for line in said:
            self.assertIn("--tail 7", line)
        job = said[-1].split("runthere wait ")[1].split()[0]
        again = self.cli("wait", job, "--max-wait", "1", "--tail", "0")
        self.assertEqual(again.returncode, 75, again.stderr)
        self.assertIn("--max-wait 1 --tail 0", again.stderr)

    def test_a_pull_of_an_unfinished_job_is_sent_to_wait(self):
        running = self.detached("sleep 4; mkdir -p out; echo done > out/a")
        queued = self.detached("echo two > two")
        into = self.root / "into"
        into.mkdir()
        for job, state in ((running, "running"), (queued, "queued")):
            with self.subTest(state=state):
                reply = self.json("pull", job, "two", "--changed", "--into", str(into),
                                  "--host", "box", "--json")
                self.assertEqual((reply["exit_code"], reply["state"], reply["error"]["type"]),
                                 (125, state, "busy"))
                self.assertEqual(shlex.split(reply["next"]), [
                    "runthere", "wait", job, "--json", "--host", "box", "--max-wait", "90",
                    "-o", "two", "--changed", "--into", str(into)])
        limited = self.json("pull", running, "out", "--json", "--max-wait", "30")
        self.assertEqual(shlex.split(limited["next"]), [
            "runthere", "wait", running, "--json", "--max-wait", "30", "-o", "out",
            "--into", str(self.project)])
        last = self.follow(limited)[-1]
        self.assertEqual((last["exit_code"], last["downloaded"]), (0, ["out/a"]))

    def detached(self, script: str) -> str:
        """The ID of a job that was submitted and not waited for."""
        return self.ok("run", "--detach", "--", "sh", "-c", script).strip()

    def test_a_failing_job(self):
        first = self.json("run", "--json", "--", "sh", "-c", "seq 1 500; exit 3")
        job = first["job"]["id"]
        self.assertEqual((first["exit_code"], first["state"], first["job"]["exit_code"]),
                         (3, "failed", 3))
        self.assertIsNone(first["error"])
        self.assertEqual(len(first["output_tail"].splitlines()), 100)
        self.assertEqual(first["next"], f"runthere logs {job} --json --tail 200")
        seen = self.follow(first)
        self.assertEqual(len(seen), 2)
        self.assertEqual((seen[-1]["command"], seen[-1]["state"], seen[-1]["exit_code"]),
                         ("logs", "failed", 0))
        self.assertEqual(seen[-1]["output_tail"].splitlines()[0], "301")

    def test_a_conflict(self):
        (self.project / ".runthereignore").write_text("out\n")
        (self.project / "out").write_text("mine\n")
        first = self.json("run", "--json", "--changed", "--", "sh", "-c", "echo theirs > out")
        job = first["job"]["id"]
        self.assertEqual((first["exit_code"], first["state"], first["error"]["type"]),
                         (125, "succeeded", "conflict"))
        self.assertEqual(first["conflicts"], [{"path": "out", "reason": "changed here too"}])
        self.assertEqual(first["next"], f"runthere jobs {job} --json")
        seen = self.follow(first)
        self.assertEqual(len(seen), 2)
        self.assertEqual([f["path"] for f in seen[-1]["data"]["files"]], ["out"])
        self.assertEqual((self.project / "out").read_text(), "mine\n")

    def test_an_unreachable_worker(self):
        hosts = self.root / "home" / "hosts.json"
        config = json.loads(hosts.read_text())
        config["hosts"]["box"] = {"token": CLOSED_TOKEN}
        hosts.write_text(json.dumps(config))
        first = self.json("run", "--json", "--", "true")
        self.assertEqual((first["exit_code"], first["state"], first["error"]["type"]),
                         (125, "not_submitted", "unreachable"))
        self.assertEqual(first["next"], "runthere check --json")
        seen = self.follow(first)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[-1]["error"]["type"], "unreachable")

    def test_a_worker_that_never_answers_does_not_exceed_max_wait(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        token = security.encode_token("127.0.0.1", listener.getsockname()[1], "00" * 32, "s")
        started = time.monotonic()
        reply = self.json("run", "--json", "--max-wait", "2", "--", "true",
                          env={"RUNTHERE_TOKEN": token})
        self.assertLess(time.monotonic() - started, 12)
        self.assertEqual(reply["error"]["type"], "unreachable")


class BudgetTests(JsonCase):
    """`--max-wait` covers the upload and the download too."""

    def slow_receive(self, store_first: bool):
        """The first upload request gets no answer in time."""
        real, release, calls = self.server.blobs.receive, threading.Event(), []

        def receive(token_id, body, limit, live=lambda: True):
            calls.append(1)
            reply = real(token_id, body, limit, live) if store_first or len(calls) > 1 else None
            if len(calls) == 1:
                release.wait(12)
            return reply or {"stored": [], "failed": []}

        patch = mock.patch.object(self.server.blobs, "receive", receive)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(release.set)

    def test_an_upload_that_got_further_is_run_again(self):
        self.old("data")
        self.slow_receive(store_first=True)
        first = self.json("run", "--json", "--max-wait", "1", "--", "cat", "data")
        self.assertEqual((first["exit_code"], first["state"], first["error"]), (75, "uploading", None))
        self.assertIsNone(first["job"])
        self.assertEqual(shlex.split(first["next"]), [
            "runthere", "run", "--json", "--max-wait", "1", "--dir", str(self.project),
            "--", "cat", "data"])
        last = self.follow(first)[-1]
        self.assertEqual((last["state"], last["exit_code"], last["output_tail"]),
                         ("succeeded", 0, "x\n"))

    def test_an_upload_that_gets_nowhere_ends(self):
        path = self.project / "data"
        path.write_text("x")
        os.utime(path, (time.time() + 1000,) * 2)  # never remembered, so no progress there
        self.slow_receive(store_first=False)
        first = self.json("run", "--json", "--max-wait", "1", "--", "cat", "data")
        self.assertEqual((first["exit_code"], first["error"]["type"]), (125, "transfer"))
        self.assertEqual(first["next"], "runthere check --json")
        self.assertEqual(len(self.follow(first)), 2)

    def slow_send(self, stalls: str) -> threading.Event:
        """The download of one file stalls until the event is set."""
        real, release = results.send, threading.Event()

        def send(directory, path, offset, write, copy_of):
            if path == stalls:
                release.wait(30)
            real(directory, path, offset, write, copy_of)

        patch = mock.patch.object(results, "send", send)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(release.set)
        return release

    def test_a_download_cut_short_is_finished_by_wait(self):
        release = self.slow_send("b")
        first = self.json("run", "--json", "--max-wait", "2", "-o", "a", "-o", "b", "--",
                          "sh", "-c", "echo 1 > a; echo 2 > b")
        job = first["job"]["id"]
        self.assertEqual((first["exit_code"], first["state"]), (75, "succeeded"))
        self.assertEqual(first["downloaded"], ["a"])
        self.assertEqual(shlex.split(first["next"]), [
            "runthere", "wait", job, "--json", "--max-wait", "2", "-o", "a", "-o", "b",
            "--into", str(self.project)])
        release.set()
        last = self.follow(first)[-1]
        self.assertEqual((last["exit_code"], last["downloaded"], last["unchanged_total"]),
                         (0, ["b"], 1))

    def test_a_download_that_gets_nowhere_ends(self):
        _, job = self.run_job("echo 1 > a")
        self.slow_send("a")
        first = self.json("wait", job, "--json", "--max-wait", "2", "-o", "a")
        self.assertEqual((first["exit_code"], first["error"]["type"]), (125, "transfer"))
        self.assertEqual(first["next"], "runthere check --json")
        self.assertEqual(len(self.follow(first)), 2)


    def test_a_pull_cut_short_is_finished_by_pull(self):
        _, job = self.run_job("echo 1 > a; echo 2 > b")
        release = self.slow_send("b")
        first = self.json("pull", job, "a", "b", "--json", "--max-wait", "2")
        self.assertEqual((first["exit_code"], first["state"], first["error"]),
                         (75, "succeeded", None))
        self.assertEqual(first["downloaded"], ["a"])
        self.assertEqual(shlex.split(first["next"]), [
            "runthere", "pull", job, "a", "b", "--json", "--max-wait", "2",
            "--into", str(self.project)])
        release.set()
        last = self.follow(first)[-1]
        self.assertEqual((last["exit_code"], last["downloaded"], last["unchanged_total"]),
                         (0, ["b"], 1))

    def test_a_pull_that_gets_nowhere_ends(self):
        _, job = self.run_job("echo 1 > a")
        self.slow_send("a")
        first = self.json("pull", job, "a", "--json", "--max-wait", "2")
        self.assertEqual((first["exit_code"], first["error"]["type"], first["downloaded"]),
                         (125, "transfer", []))
        self.assertEqual(first["next"], "runthere check --json")
        self.assertEqual(len(self.follow(first)), 2)

    def test_a_person_is_told_how_to_pull_the_rest(self):
        _, job = self.run_job("echo 1 > a; echo 2 > b")
        self.slow_send("b")
        result = self.cli("pull", job, "a", "b", "--max-wait", "2")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn(f"runthere pull {job} a b --max-wait 2 --into", result.stderr)
        self.assertEqual((self.project / "a").read_text(), "1\n")


class EnvelopeTests(JsonCase):
    def test_wait_into_requires_a_download(self):
        _, job = self.run_job("echo result > res.txt")
        args = ("wait", job, "--into", "out")
        plain = self.cli(*args)
        reply = self.json(*args, "--json")
        self.assertEqual(plain.returncode, 125)
        self.assertEqual(reply["exit_code"], plain.returncode)
        self.assertEqual(reply["error"]["type"], "usage")
        for message in (plain.stderr, reply["error"]["message"]):
            self.assertIn("-o", message)
            self.assertIn("--changed", message)
        self.assertFalse((self.project / "out").exists())

    def test_every_command(self):
        self.old("data")
        done = self.json("run", "--json", "--changed", "--", "sh", "-c", "echo r > out")
        job = done["job"]["id"]
        self.assertEqual((done["command"], done["state"], done["downloaded"], done["next"]),
                         ("run", "succeeded", ["out"], None))
        self.assertEqual(done["job"]["changes"]["added"], 1)
        self.assertEqual(done["job"]["command"], ["sh", "-c", "echo r > out"])

        checked = self.json("check", "--json")
        self.assertEqual((checked["command"], checked["state"], checked["next"]),
                         ("check", None, None))
        self.assertEqual(self.json("status", "--json")["command"], "check")

        waited = self.json("wait", job, "--json")
        self.assertEqual((waited["state"], waited["exit_code"], waited["next"]),
                         ("succeeded", 0, None))

        listed = self.json("jobs", "--json")
        self.assertEqual([j["id"] for j in listed["data"]["jobs"]], [job])
        self.assertEqual(listed["data"]["jobs_total"], 1)

        shown = self.json("jobs", job, "--json")
        self.assertEqual((shown["job"]["id"], shown["state"]), (job, "succeeded"))
        self.assertEqual([f["path"] for f in shown["data"]["files"]], ["out"])
        self.assertEqual(shown["data"]["files_total"], 1)

        log = self.json("logs", job, "--json")
        self.assertEqual((log["command"], log["output_tail"], log["next"]), ("logs", "", None))

        pulled = self.json("pull", job, "out", "--json", "--into", "copy")
        self.assertEqual((pulled["command"], pulled["downloaded"]), ("pull", ["out"]))

        cancelled = self.json("cancel", job, "--json")
        self.assertEqual((cancelled["command"], cancelled["state"]), ("cancel", "succeeded"))

        removed = self.json("rm", job, "--json")
        self.assertEqual(removed["data"], {"removed": job})

        shown = self.json("agent", "show", "--json")
        self.assertEqual((shown["command"], shown["data"]["skill"][:4]), ("agent", "---\n"))
        installed = self.json("agent", "install", "--json", "--dir", "skills")
        self.assertEqual(installed["data"]["installed_total"], 1)
        self.assertEqual(self.json("agent", "--json")["error"]["type"], "usage")

        hosts = self.json("hosts", "--json")
        self.assertEqual([(h["name"], h["default"]) for h in hosts["data"]["hosts"]],
                         [("box", True)])
        self.assertNotIn("rt_", json.dumps(hosts))

    def test_detach(self):
        reply = self.json("run", "-d", "--json", "--", "sleep", "30")
        self.assertEqual((reply["exit_code"], reply["next"]), (0, None))
        self.assertIn(reply["state"], ("queued", "running"))
        self.ok("cancel", reply["job"]["id"])

    def test_resume_command_is_printed_as_soon_as_the_job_exists(self):
        result, job = self.run_job("true")
        self.assertIn(f"runthere wait {job}\n", result.stderr)

    def test_argument_errors(self):
        for args, name in ((["run", "--json", "--nonsense", "--", "true"], "run"),
                           (["wait", "--json"], "wait"),
                           (["status", "--json", "extra"], "check"),
                           (["logs", "0" * 12, "-f", "--json"], "logs"),
                           (["--json"], None)):
            reply = self.json(*args)
            self.assertEqual((reply["exit_code"], reply["error"]["type"], reply["next"],
                              reply["command"]), (2, "usage", None, name), args)
        plain = self.cli("wait")
        self.assertEqual((plain.returncode, plain.stdout), (2, ""))
        self.assertIn("usage:", plain.stderr)
        # --json after `--` belongs to the job.
        self.assertEqual(self.cli("run", "--", "echo", "--json").stdout, "--json\n")

    def test_error_types(self):
        def kind(*args, **kwargs):
            reply = self.json(*args, **kwargs)
            return reply["error"]["type"], reply["exit_code"], reply["next"]

        self.assertEqual(kind("run", "--json"), ("usage", 125, None))
        self.assertEqual(kind("run", "--json", "-o", ".git/x", "--", "true"), ("usage", 125, None))
        self.assertEqual(kind("jobs", "nonsense", "--json"), ("usage", 125, None))
        self.assertEqual(kind("wait", "0" * 12, "--json"), ("not_found", 125, None))
        self.assertEqual(kind("check", "--json", "--host", "nobody"), ("usage", 125, None))
        self.assertEqual(kind("run", "--json", "--", "true",
                              env={"RUNTHERE_HOME": str(self.root / "unpaired")}),
                         ("auth", 125, None))

        wrong = security.encode_token("127.0.0.1", self.server.server_address[1], "00" * 32, "s")
        self.assertEqual(kind("jobs", "--json", env={"RUNTHERE_TOKEN": wrong}),
                         ("certificate", 125, "runthere check --json"))

        running = self.json("run", "-d", "--json", "--", "sleep", "30")["job"]["id"]
        self.assertEqual(kind("run", "--json", "--no-queue", "--", "true"), ("busy", 125, None))
        self.assertEqual(kind("rm", running, "--json"), ("busy", 125, None))
        self.ok("cancel", running)

        (self.project / "big").write_bytes(os.urandom(9 << 20))
        self.assertEqual(kind("run", "--json", "--", "true"), ("too_large", 125, None))
        (self.project / "big").unlink()

        for token_id in self.server.auth.list_tokens():
            self.server.auth.revoke(token_id)
        refused = self.json("run", "--json", "--", "true")
        self.assertEqual(refused["error"]["type"], "auth")
        last = self.follow(refused)[-1]
        self.assertEqual(last["error"]["type"], "auth")

    def test_too_many_changes_and_capped_lists(self):
        first = self.json("run", "--json", "--changed", "--",
                          "sh", "-c", "i=0; while [ $i -lt 1001 ]; do : > f$i; i=$((i+1)); done")
        job = first["job"]["id"]
        self.assertEqual((first["exit_code"], first["error"]["type"], first["next"]),
                         (125, "too_large", f"runthere jobs {job} --json"))
        shown = self.follow(first)[-1]
        self.assertEqual((len(shown["data"]["files"]), shown["data"]["files_total"]), (50, 1001))
        all_of_them = self.json("pull", job, "--json", "--into", "got",
                                *[f"f{n}" for n in range(60)])
        self.assertEqual((len(all_of_them["downloaded"]), all_of_them["downloaded_total"]),
                         (50, 60))

    def test_the_newest_twenty_jobs(self):
        token = json.loads((self.root / "home" / "hosts.json").read_text())["hosts"]["box"]["token"]
        worker = Worker(token)
        ids = []
        for n in range(22):
            ids.append(worker.submit(self.project, ["true" if n else "false", str(n)]).job["id"])
            self.wait(worker, ids[-1])
        reply = self.json("jobs", "--json")["data"]
        self.assertEqual(reply["jobs_total"], 22)
        self.assertEqual([job["id"] for job in reply["jobs"]], ids[-20:])
        failed = self.json("jobs", "--state", "failed", "--json")["data"]
        self.assertEqual([job["id"] for job in failed["jobs"]], ids[:1])
        newest = self.json("jobs", "-n", "21", "--json")["data"]
        self.assertEqual(newest["jobs_total"], 22)
        self.assertEqual([job["id"] for job in newest["jobs"]], ids[-21:])
        self.assertEqual(self.json("jobs", "--here", "--json")["data"]["jobs"], [])

    def test_the_tail_is_cleaned_and_bounded(self):
        script = (r"printf 'one\rtwo\n\033[31mred\033[0m\r\n\377\n'; "
                  "i=0; while [ $i -lt 30 ]; do echo line$i; i=$((i+1)); done")
        done = self.json("run", "--json", "--", "sh", "-c", script)
        lines = done["output_tail"].splitlines()
        self.assertEqual(lines[:3], ["two", "red", "\ufffd"])
        job = done["job"]["id"]
        self.assertEqual(self.json("wait", job, "--json", "--tail", "2")["output_tail"],
                         "line28\nline29\n")
        running = self.json("run", "--json", "--max-wait", "2", "--", "sh", "-c",
                            "seq 1 50; sleep 30")
        self.assertEqual(running["output_tail"].splitlines(), [str(n) for n in range(41, 51)])
        self.ok("cancel", running["job"]["id"])
        long = self.json("run", "--json", "--", "sh", "-c",
                         "head -c 100000 /dev/zero | tr '\\0' x; exit 1")
        self.assertEqual(len(long["output_tail"].encode()), 16 << 10)
        self.assertIn("logs", long["next"])

    def test_interrupted(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "runthere", "run", "--json", "--", "sleep", "30"],
            cwd=self.project, env=environment(self.root / "home"), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        for line in process.stderr:
            if " on " in line:
                break
        time.sleep(1)
        process.send_signal(signal.SIGINT)
        out, _ = process.communicate(timeout=30)
        reply = json.loads(out)
        self.assertEqual((reply["exit_code"], reply["state"], reply["next"]),
                         (130, "cancelled", None))


class ShortFormTests(ResultCommandCase):
    def test_a_command_right_after_the_dashes(self):
        for args in (["--"], ["--max-wait", "60", "--"], ["--host", "box", "--"],
                     ["--env=A=1", "--"]):
            self.assertEqual(self.ok(*args, "echo", "hello"), "hello\n", args)
        result = self.cli("-o", "out", "--", "sh", "-c", "echo r > out")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.project / "out").read_text(), "r\n")
        # Everything else parses as before.
        self.assertEqual(self.cli("--version").returncode, 0)
        self.assertEqual(self.cli("--max-wait", "60", "echo").returncode, 2)
        self.assertEqual(self.cli("jobs", "--", "nonsense").returncode, 125)


class AgentTests(JsonCase):
    def test_run_says_which_folder_was_sent(self):
        self.old("data")
        reply = self.json("run", "--json", "--", "true")
        self.assertEqual(reply["data"]["project"], {
            "dir": str(self.project), "files": 1,
            "left_out": [], "left_out_total": 0, "skipped": [], "skipped_total": 0,
        })

    def test_one_quoted_line_is_told_about_sh(self):
        reply = self.json("run", "--json", "--", "echo a && echo b")
        self.assertEqual(reply["exit_code"], 127)
        self.assertIn("use: -- sh -c", reply["output_tail"])

    def test_cancel_replies_once_the_job_has_stopped(self):
        job = self.json("run", "-d", "--json", "--", "sleep", "30")["job"]["id"]
        self.assertEqual(self.json("cancel", job, "--json")["state"], "cancelled")

    def test_an_owner_cancel_is_told_apart(self):
        job = self.json("run", "-d", "--json", "--", "sleep", "30")["job"]["id"]
        self.server.jobs.cancel(self.server.jobs.jobs[job], by_owner=True)
        reply = self.json("wait", job, "--json")
        self.assertEqual(reply["state"], "cancelled")
        self.assertIn("cancelled by the worker's owner", reply["output_tail"])

    def test_an_unreachable_default_points_at_all_workers(self):
        hosts = self.root / "home" / "hosts.json"
        config = json.loads(hosts.read_text())
        config["hosts"]["spare"] = config["hosts"]["box"]
        config["hosts"]["box"] = {"token": CLOSED_TOKEN}
        hosts.write_text(json.dumps(config))
        first = self.json("run", "--json", "--", "true")
        self.assertEqual((first["error"]["type"], first["next"]),
                         ("unreachable", "runthere check --json"))

    def test_a_program_without_run_is_pointed_at_run(self):
        result = self.cli("make", "test")
        self.assertEqual(result.returncode, 2)
        self.assertIn("runthere run -- PROGRAM", result.stderr)


if __name__ == "__main__":
    unittest.main()
