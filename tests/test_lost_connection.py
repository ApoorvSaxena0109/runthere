"""A connection that goes quiet or comes back: noticed, and said. Loopback only."""

import contextlib
import io
import json
import socket
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import OutOfTime, cli, client, download


class KeepAliveTests(WorkerCase):
    def test_a_vanished_worker_is_noticed_without_waiting_for_a_read_to_time_out(self):
        connection = self.worker()._connect()
        self.addCleanup(connection.close)
        sock = connection.sock
        self.assertTrue(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))
        if hasattr(socket, "TCP_KEEPIDLE"):
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE), 30)


class NoticeTests(WorkerCase):
    def finished_job(self, worker):
        (self.project / "run.sh").write_text("head -c 2000 /dev/urandom > out")
        job = worker.submit(self.project, ["sh", "run.sh"]).job
        self.wait(worker, job["id"])
        return job["id"]

    def away(self, worker, times: int):
        """The worker does not answer the next `times` requests for file contents."""
        real, left = worker.fetch, [times]

        def fetch(*args):
            if left[0]:
                left[0] -= 1
                raise client.Unreachable("cannot reach it")
            return real(*args)

        return mock.patch.object(worker, "fetch", fetch)

    def test_a_download_waits_out_a_restart_and_says_so_once(self):
        worker, said = self.worker(), []
        worker.notice = said.append
        job_id = self.finished_job(worker)
        with self.away(worker, 5), mock.patch.object(download.time, "sleep"):
            report = download.download(worker, job_id, self.project, paths=["out"])
        self.assertEqual(report.written, ["out"])
        self.assertEqual(said, ["lost the connection to the worker; retrying",
                                "connected to the worker again"])

    def test_a_worker_that_stays_away_is_given_up_on(self):
        worker = self.worker()
        job_id = self.finished_job(worker)
        with self.away(worker, 100), mock.patch.object(download.time, "sleep"), \
                self.assertRaisesRegex(client.RunthereError, "cut off.*runthere pull"):
            download.download(worker, job_id, self.project, paths=["out"])


class StalledUploadTests(unittest.TestCase):
    def test_a_body_that_stops_moving_is_mentioned_and_so_is_its_return(self):
        said = []
        with mock.patch.object(client, "QUIET_SECONDS", 0.2), \
                client._Watched(io.BytesIO(b"abcdef"), said.append) as body:
            body.read(3)
            deadline = time.monotonic() + 10
            while not said and time.monotonic() < deadline:
                time.sleep(0.05)
            body.read(3)
            body.read(3)
        self.assertEqual(len(said), 2, said)
        self.assertIn("has not moved", said[0])
        self.assertIn("moving again", said[1])

    def test_nothing_is_said_while_the_worker_takes_its_time(self):
        said = []
        with mock.patch.object(client, "QUIET_SECONDS", 0.2), \
                client._Watched(io.BytesIO(b"abc"), said.append) as body:
            while body.read(3):
                pass
            time.sleep(0.6)
        self.assertEqual(said, [])


class InterruptTests(WorkerCase):
    def interrupt(self, cancel=None, options=()) -> tuple:
        """`runthere run`, with Ctrl+C pressed while it watches the job."""
        code = self.server.auth.create_code()
        token, _ = client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        errors, self.out = io.StringIO(), io.StringIO()
        patches = [mock.patch.dict("os.environ", {"RUNTHERE_TOKEN": token}),
                   mock.patch.object(cli, "follow", side_effect=KeyboardInterrupt)]
        if cancel:
            patches.append(mock.patch.object(client.Worker, "cancel", side_effect=cancel))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(self.out):
                status = cli.main(["run", *options, "--dir", str(self.project),
                                   "--", "sleep", "30"])
        return status, errors.getvalue()

    def test_ctrl_c_cancels_the_job(self):
        status, said = self.interrupt()
        self.assertEqual(status, 130)
        self.assertIn("runthere: cancelled job", said)

    def test_the_json_reply_gives_the_job_as_cancelled(self):
        real, calls = cli.await_job, []

        def interrupted(worker, job_id, job=None):
            calls.append(job_id)
            if len(calls) == 1:  # Ctrl+C while waiting for the job
                raise KeyboardInterrupt
            return real(worker, job_id, job)

        with mock.patch.object(cli, "await_job", interrupted):
            status, _ = self.interrupt(options=["--json"])
        reply = json.loads(self.out.getvalue().strip().splitlines()[-1])
        self.assertEqual(status, 130)
        self.assertEqual((reply["state"], reply["job"]["state"]), ("cancelled", "cancelled"))
        self.assertIsNotNone(reply["job"]["finished"])

    def test_the_json_reply_stays_cancelled_while_the_job_is_still_stopping(self):
        def waiting(worker, job_id, job=None):
            if "running" not in states:  # Ctrl+C while waiting for the job
                states.append("running")
                raise KeyboardInterrupt
            return {**job, "state": "running"}  # the time ran out before it had stopped

        states = []
        with mock.patch.object(cli, "await_job", waiting):
            status, _ = self.interrupt(options=["--json"])
        reply = json.loads(self.out.getvalue().strip().splitlines()[-1])
        self.assertEqual(status, 130)
        self.assertEqual((reply["state"], reply["job"]["state"]), ("cancelled", "running"))

    def test_ctrl_c_offline_says_that_the_job_was_not_cancelled(self):
        for failure in (client.Unreachable("cannot reach it"), KeyboardInterrupt):
            with self.subTest(failure=failure):
                status, said = self.interrupt(failure)
                self.assertEqual(status, 130)
                self.assertRegex(said, r"job [0-9a-f]{12} was NOT cancelled and may still be "
                                       r"running\. When connected, run: runthere cancel [0-9a-f]{12}")
                self.assertNotIn("runthere: cancelled job", said)


class FollowAcrossARestartTests(unittest.TestCase):
    NOTE = b"runthere: the worker stopped or restarted before this job finished; it had started\n"

    def followed(self, after: bytes, tail: bool = False, lost: tuple = (2,)) -> str:
        """What `follow` prints: ticks, a lost connection, then `after` as the log. With
        `tail`, the ticks are shown as `logs -f --tail` does, before following. `lost`
        says which requests get no answer."""
        ticks = b"".join(b"tick %d\n" % n for n in range(1, 9))

        class Worker:
            deadline, dropped, calls = None, False, 0

            def remaining(self):
                return None

            def out_of_time(self):
                return False

            def retrying(self):
                pass

            def read_log(self, job_id, offset, wait=None):
                self.calls += 1
                if self.calls in lost:
                    raise client.Unreachable("cannot reach it")
                log, state = (ticks, "running") if self.calls == 1 else (after, "lost")
                offset = max(0, len(log) + offset) if offset < 0 else offset
                data = log[offset:offset + cli.LOG_CHUNK]  # as much as one reply holds
                return data, offset + len(data), state, None

        written = io.BytesIO()
        stdout = mock.Mock(buffer=written)
        said = io.StringIO()
        with mock.patch.object(cli.sys, "stdout", stdout), \
                mock.patch.object(cli.time, "sleep"), contextlib.redirect_stderr(said):
            worker = Worker()
            start, seen = cli.print_tail(worker, "0" * 12, 20) if tail else (0, b"")
            state, _ = cli.follow(worker, "0" * 12, "again", start, seen)
        self.assertEqual(state, "lost")
        self.said = said.getvalue()
        return written.getvalue().decode()

    def test_output_that_is_all_there_carries_on(self):
        ticks = "".join(f"tick {n}\n" for n in range(1, 9))
        text = self.followed(ticks.encode() + self.NOTE)
        self.assertEqual(text, ticks + self.NOTE.decode())
        self.assertNotIn("lost some", self.said)

    def test_more_than_one_reply_of_unread_output_all_arrives(self):
        rest = b"".join(b"line %d\n" % n for n in range(40000))  # several replies' worth
        ticks = "".join(f"tick {n}\n" for n in range(1, 9))
        for tail in (False, True):  # as `run` follows, and as `logs -f --tail` does
            with self.subTest(tail=tail):
                text = self.followed(ticks.encode() + rest, tail=tail)
                self.assertEqual(len(text), len(ticks) + len(rest))
                self.assertEqual(text, ticks + rest.decode())

    def test_output_cut_short_by_a_power_cut_is_not_read_from_the_middle(self):
        for after in (self.NOTE, b"tick 1\n" + self.NOTE):
            with self.subTest(after=after):
                text = self.followed(after)
                self.assertTrue(text.endswith(after.decode()), text)
                self.assertIn("lost some of this job's output", self.said)


    def test_a_connection_lost_again_while_reading_the_new_end_is_retried(self):
        text = self.followed(self.NOTE, lost=(2, 4))  # the fourth reads the new end
        self.assertTrue(text.endswith(self.NOTE.decode()), text)
        self.assertEqual(self.said.count("lost some of this job's output"), 1, self.said)

    def test_nor_after_logs_has_shown_the_end_of_it(self):
        for after in (self.NOTE, b"tick 1\n" + self.NOTE):
            with self.subTest(after=after):
                text = self.followed(after, tail=True)
                self.assertTrue(text.endswith(after.decode()), text)
                self.assertIn("lost some of this job's output", self.said)


class SilentWorkerReplyTests(WorkerCase):
    """What `--json` says of a job once its worker has stopped answering."""

    server_options = {"slots": 4}  # the jobs of the earlier cases still run

    def reply(self, *options: str, failure=client.Unreachable) -> tuple:
        """`run` of a job whose worker goes silent after it has said `running` once."""
        code = self.server.auth.create_code()
        token, _ = client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        real, heard, rest = client.Worker.job, [], time.sleep

        def job(worker, job_id):
            if heard:
                raise failure("cannot reach it")
            found = real(worker, job_id)
            if found["state"] == "running":
                heard.append(found)
            return found

        out = io.StringIO()
        with mock.patch.dict("os.environ", {"RUNTHERE_TOKEN": token}), \
                mock.patch.object(client.Worker, "job", job), \
                mock.patch.object(cli.time, "sleep", lambda seconds: rest(min(seconds, 0.5))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main(["run", "--json", "--dir", str(self.project), *options,
                               "--", "sleep", "30"])
        # the worker in this process writes its own events there too
        return status, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_it_keeps_the_last_state_the_worker_gave(self):
        status, reply = self.reply()
        self.assertEqual(status, 125)
        self.assertEqual((reply["state"], reply["job"]["state"]), ("running", "running"))
        self.assertIsNotNone(reply["job"]["started"])
        self.assertEqual(reply["error"]["type"], "unreachable")

    def test_running_out_of_time_while_it_is_silent_says_so(self):
        for failure in (client.Unreachable, lambda text: OutOfTime()):
            with self.subTest(failure=failure):
                status, reply = self.reply("--max-wait", "2", "--new", failure=failure)
                self.assertEqual(status, 75, reply)
                self.assertIsNotNone(reply["error"], reply)
                self.assertEqual(reply["error"]["type"], "unreachable")
                self.assertIn("runthere wait", reply["error"]["message"])
                self.assertIn(" wait ", reply["next"])  # not `check`, which loses the job


if __name__ == "__main__":
    unittest.main()
