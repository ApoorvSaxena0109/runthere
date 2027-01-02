"""Getting results back: the worker's change list, /files and /fetch, and what gets written."""

import fcntl
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase, sha

from runthere import RunthereError, Unreachable, blobs, download, results


class JobCase(WorkerCase):
    """Run a shell script as a job over the project folder."""

    def put(self, relative: str, data: bytes, root: Path = None) -> Path:
        path = (root or self.project) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (1_600_000_000, 1_600_000_000))  # long before any job
        return path

    def job(self, script: str, worker=None, state: str = "succeeded"):
        worker = worker or self.worker()
        job = worker.submit(self.project, ["sh", "-c", script]).job
        done = self.wait(worker, job["id"])
        self.assertEqual(done["state"], state, worker.read_log(job["id"], 0)[0])
        return worker, done

    def get(self, worker, job, paths=(), changed=False, into=None, **options):
        options.setdefault("submitted", job["created"])
        return download.download(worker, job["id"], into or self.project, paths=list(paths),
                                 changed=changed, **options)

    def files(self, worker, job_id: str, **request):
        return self.post(worker, f"/v1/jobs/{job_id}/files", json.dumps(request).encode())

    def fetch(self, worker, job_id: str, entries) -> bytes:
        """Whatever the worker sends before it closes the connection."""
        connection, response = worker.fetch(job_id, entries)
        try:
            return response.read()
        finally:
            connection.close()


class ChangeListTests(JobCase):
    def test_added_modified_and_deleted_files_are_listed(self):
        for name in ("edit", "same-size", "remove", "touch", "keep"):
            self.put(name, b"before\n")
        worker, job = self.job(
            "echo more >> edit; printf 'BEFORE\\n' > same-size; rm remove; touch touch; "
            "mkdir out; echo new > out/new"
        )
        status, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual(status, 200, reply)
        self.assertEqual(
            [(f["path"], f["status"], f["before"]) for f in reply["files"]],
            [("edit", "modified", sha(b"before\n")), ("out/new", "added", None),
             ("same-size", "modified", sha(b"before\n"))],
        )
        new = reply["files"][1]
        self.assertEqual((new["size"], new["sha256"]), (4, sha(b"new\n")))
        self.assertEqual((reply["deleted"], reply["unmatched"]), (["remove"], []))
        self.assertEqual(job["changes"],
                         {"added": 1, "modified": 2, "deleted": 1, "bytes": 12 + 7 + 4})

    def test_built_in_ignores_apply_but_not_the_projects_ignore_file(self):
        self.put(".runthereignore", b"*.log\n")
        worker, job = self.job(
            "mkdir __pycache__ node_modules; echo x > __pycache__/a.pyc; echo x > node_modules/a; "
            "echo x > .env; echo x > run.log"
        )
        _, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual([f["path"] for f in reply["files"]], ["run.log"])

    def test_a_virtual_environment_the_job_made_is_left_out_of_the_changes(self):
        self.put("env/keep", b"before\n")
        worker, job = self.job(
            "echo 'home = /usr' > env/pyvenv.cfg; mkdir -p env/lib; echo x > env/lib/a; "
            "mkdir tools; echo 'home = /usr' > tools/pyvenv.cfg; echo x > tools/b; "
            "echo 0.93 > metrics.txt"
        )
        _, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual([f["path"] for f in reply["files"]], ["metrics.txt"], reply)
        self.assertEqual(reply["deleted"], [], reply)

    def test_what_an_older_client_uploaded_and_is_now_left_out_is_not_called_deleted(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "work").mkdir()
            (directory / results.RECORD).write_text(json.dumps(
                [[path, 1, sha(b"x"), 0] for path in (".hg/store/data", "sub/.svn/entries", "gone")]))
            self.assertEqual(results.scan(directory)["deleted"], ["gone"])

    @unittest.skipIf(os.getuid() == 0, "root can read anything")
    def test_a_file_that_cannot_be_read_is_not_called_deleted(self):
        self.put("secret", b"x")
        worker, job = self.job("chmod 000 secret")
        _, reply = self.files(worker, job["id"], paths=["secret"])
        self.assertEqual((reply["files"], reply["deleted"]), ([], []), reply)
        os.chmod(self.work(job["id"]) / "secret", 0o600)

    def test_requested_files_and_folders(self):
        self.put("data/in", b"input\n")
        worker, job = self.job("echo out > data/out; mkdir data/empty")
        status, reply = self.files(worker, job["id"],
                                   paths=["data", "data/in", "data/empty", "nothing"])
        self.assertEqual(status, 200, reply)
        self.assertEqual([(f["path"], f["status"]) for f in reply["files"]],
                         [("data/in", "unchanged"), ("data/out", "added")])
        self.assertEqual(reply["unmatched"], ["nothing"])
        self.assertEqual(reply["deleted"], [])

    def test_planted_links_and_fifos_give_nothing_away(self):
        key = self.root / "server" / "key.pem"
        self.assertTrue(key.is_file())
        script = (f"ln -s '{key}' stolen; ln -s '{key.parent}' folder; mkfifo pipe; "
                  "mkdir out; ln -s ../stolen out/again; mkfifo out/pipe; "
                  "echo ok > real; echo ok > out/real")
        worker, job = self.job(script)
        _, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual([f["path"] for f in reply["files"]], ["out/real", "real"])

        planted = ["stolen", "folder", "folder/key.pem", "pipe", "out/again", "out/pipe"]
        status, reply = self.files(worker, job["id"], paths=planted + ["out"])
        self.assertEqual(status, 200, reply)
        self.assertEqual([f["path"] for f in reply["files"]], ["out/real"])
        self.assertEqual(reply["unmatched"], planted)
        for path in planted:
            self.assertEqual(self.fetch(worker, job["id"], [[path, 0]]), b"", path)

    def test_a_work_folder_replaced_by_a_link_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "private").write_text("private")
        worker, job = self.job(f"cd .. && mv work moved && ln -s '{outside}' work")
        self.assertIsNone(job["changes"])
        status, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual(status, 400, reply)
        status, reply = self.files(worker, job["id"], paths=["private"])
        self.assertEqual((status, reply["unmatched"]), (200, ["private"]), reply)
        self.assertNotIn(sha(b"private"), json.dumps(reply))
        self.assertEqual(self.fetch(worker, job["id"], [["private", 0]]), b"")

    def test_a_folder_swapped_for_a_link_during_the_walk_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "data").write_text("private")
        directory = self.root / "job"
        (directory / "work" / "out" / "sub").mkdir(parents=True)
        (directory / "work" / "out" / "sub" / "data").write_text("result")
        (directory / results.RECORD).write_text("[]")
        listing = results._entries

        def swapping(folder):
            found = listing(folder)
            if any(name == "sub" for name, _ in found):  # listed, not yet entered
                sub = directory / "work" / "out" / "sub"
                shutil.rmtree(sub)
                os.symlink(outside, sub)
            return found

        with mock.patch.object(results, "_entries", swapping):
            reply = results.describe(directory, {"paths": ["out"]})
        self.assertEqual(reply["files"], [])

    def test_a_missing_list_is_computed_again_or_is_an_error(self):
        self.put("in", b"x")
        worker, job = self.job("echo y > out")
        directory = self.server.jobs.directory(job["id"])
        (directory / results.CHANGES).unlink()
        _, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual([f["path"] for f in reply["files"]], ["out"])

        (directory / results.CHANGES).unlink()
        (directory / results.RECORD).unlink()
        status, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual(status, 400, reply)
        self.assertIn("change list", reply["error"])

    def test_the_scan_can_be_cancelled(self):
        worker, job = self.job("echo y > out")
        with self.assertRaises(results.Cancelled):
            results.scan(self.server.jobs.directory(job["id"]), cancelled=lambda: True)

    def test_a_name_that_cannot_be_sent_does_not_change_the_outcome(self):
        worker, job = self.job(
            f"'{sys.executable}' -c \"open(bytes([255]), 'w')\" || true; echo ok > good"
        )
        _, reply = self.files(worker, job["id"], changed=True)
        self.assertEqual([f["path"] for f in reply["files"]], ["good"])
        if os.path.lexists(os.fsencode(self.work(job["id"])) + b"/\xff"):
            self.assertEqual(job["changes"]["unlisted"], 1)

    def test_only_finished_jobs_of_this_token(self):
        worker = self.worker()
        running = worker.submit(self.project, ["sleep", "30"]).job
        for action, body in (("files", {"changed": True}), ("fetch", {"files": [["a", 0]]})):
            status, reply = self.post(worker, f"/v1/jobs/{running['id']}/{action}",
                                      json.dumps(body).encode())
            self.assertEqual(status, 409, reply)
            status, reply = self.post(self.worker(), f"/v1/jobs/{running['id']}/{action}",
                                      json.dumps(body).encode())
            self.assertEqual(status, 404, reply)
        worker.cancel(running["id"])
        self.wait(worker, running["id"])

    def test_hostile_requests(self):
        worker, job = self.job("true")
        for action, bodies in (
            ("files", [b"", b"[]", b"{}", b'{"paths": "a"}', b'{"paths": [1]}',
                       b'{"paths": ["../a"]}', b'{"paths": ["/a"]}', b'{"changed": 1}',
                       b"[" * 100_000]),
            ("fetch", [b"", b"{}", b'{"files": []}', b'{"files": [["a"]]}',
                       b'{"files": [["a", -1]]}', b'{"files": [["a", true]]}',
                       b'{"files": [["../a", 0]]}',
                       json.dumps({"files": [["a", 0]] * 1001}).encode()]),
        ):
            for body in bodies:
                status, reply = self.post(worker, f"/v1/jobs/{job['id']}/{action}", body)
                self.assertEqual(status, 400, (action, body[:40], reply))
            status, reply = self.post(worker, f"/v1/jobs/{job['id']}/{action}",
                                      b" " * ((4 << 20) + 1))
            self.assertEqual(status, 413, reply)

    def test_fetch_sends_one_frame_per_entry_from_the_offset(self):
        worker, job = self.job("printf abcdef > a; : > empty")
        data = self.fetch(worker, job["id"], [["a", 4], ["empty", 0], ["a", 0]])
        self.assertEqual(data, blobs.header(sha(b"abcdef"), 2, 4) + b"ef"
                         + blobs.header(sha(b""), 0, 0)
                         + blobs.header(sha(b"abcdef"), 6, 0) + b"abcdef")

    def test_a_downloaded_result_is_not_uploaded_again(self):
        worker, job = self.job("head -c 100000 /dev/urandom > result")
        self.assertEqual(self.get(worker, job, ["result"]).written, ["result"])
        sent = worker.submit(self.project, ["true"])
        self.assertEqual((sent.files, sent.sent_files, sent.sent_bytes), (1, 0, 0))
        self.wait(worker, sent.job["id"])


class ConflictTests(JobCase):
    """One test for each row of the rule that decides whether a file is written."""

    def check(self, report, written=(), conflicts=(), unchanged=0):
        self.assertEqual(
            (report.written, [path for path, _ in report.conflicts], report.unchanged),
            (list(written), list(conflicts), unchanged), report,
        )

    def test_local_identical(self):
        worker, job = self.job("echo result > out")
        (self.project / "out").write_text("result\n")
        self.check(self.get(worker, job, ["out"]), unchanged=1)
        self.check(self.get(worker, job, changed=True), unchanged=1)

    def test_local_absent(self):
        worker, job = self.job("mkdir -p deep/er; echo result > deep/er/out")
        self.check(self.get(worker, job, changed=True), written=["deep/er/out"])
        self.assertEqual((self.project / "deep" / "er" / "out").read_bytes(), b"result\n")

    def test_local_is_what_the_job_started_from(self):
        self.put("code", b"old\n")
        worker, job = self.job("echo new > code")
        self.check(self.get(worker, job, changed=True), written=["code"])
        self.assertEqual((self.project / "code").read_text(), "new\n")

    def test_local_is_what_was_last_written_there(self):
        worker, first = self.job("echo one > out")
        self.check(self.get(worker, first, changed=True), written=["out"])
        (self.project / ".runthereignore").write_text("out\n")  # so the job adds it anew
        worker, second = self.job("echo two > out", worker)
        self.check(self.get(worker, second, changed=True), written=["out"])
        self.assertEqual((self.project / "out").read_text(), "two\n")
        # Edited since: no longer what was written.
        (self.project / "out").write_text("mine\n")
        worker, third = self.job("echo three > out", worker)
        self.check(self.get(worker, third, changed=True), conflicts=["out"])
        self.assertEqual((self.project / "out").read_text(), "mine\n")

    def added(self):
        """A job that added `dir/out`, which is here already but was not uploaded."""
        self.put(".runthereignore", b"out\n")
        self.put("dir/out", b"older\n")
        return self.job("mkdir -p dir; echo result > dir/out")

    def test_named_added_and_older_than_the_job(self):
        worker, job = self.added()
        report = self.get(worker, job, ["dir/out"])
        self.check(report, written=["dir/out"])
        self.assertEqual(report.replaced, ["dir/out"])
        # It is now what a job made, not somebody's own file.
        worker, job = self.job("mkdir -p dir; echo again > dir/out", worker)
        report = self.get(worker, job, ["dir/out"])
        self.check(report, written=["dir/out"])
        self.assertEqual(report.replaced, [])

    def test_a_file_kept_home_as_a_secret_is_not_taken_for_an_old_result(self):
        self.put("sub/.env", b"REAL=1\n")
        worker, job = self.job("mkdir -p sub; echo EXAMPLE=1 > sub/.env")
        report = self.get(worker, job, ["sub/.env"])
        self.check(report, conflicts=["sub/.env"])
        self.assertIn("holds secrets", report.conflicts[0][1])
        self.assertEqual((self.project / "sub" / ".env").read_text(), "REAL=1\n")
        (self.project / "sub" / ".env").unlink()
        self.check(self.get(worker, job, ["sub/.env"]), written=["sub/.env"])
        worker, job = self.job("mkdir -p sub; echo EXAMPLE=2 > sub/.env", worker)
        self.check(self.get(worker, job, ["sub/.env"]), written=["sub/.env"])  # a download's own

    def test_named_added_but_changed_since_the_job_was_submitted(self):
        worker, job = self.added()
        os.utime(self.project / "dir" / "out")
        self.check(self.get(worker, job, ["dir/out"]), conflicts=["dir/out"])
        self.assertEqual((self.project / "dir" / "out").read_text(), "older\n")

    def test_an_unknown_submit_time_overwrites_nothing(self):
        worker, job = self.added()
        self.check(self.get(worker, job, ["dir/out"], submitted=None), conflicts=["dir/out"])

    def test_added_and_older_but_not_named(self):
        worker, job = self.added()
        self.check(self.get(worker, job, changed=True), conflicts=["dir/out"])
        self.check(self.get(worker, job, ["dir"]), conflicts=["dir/out"])

    def test_named_but_modified_and_edited_here(self):
        self.put("code", b"old\n")
        worker, job = self.job("echo new > code")
        self.put("code", b"mine\n")  # older than the job, but the job did not add it
        self.check(self.get(worker, job, ["code"]), conflicts=["code"])
        self.assertEqual((self.project / "code").read_text(), "mine\n")

    def test_a_file_the_job_did_not_change(self):
        self.put("data", b"original\n")
        worker, job = self.job("true")
        self.put("data", b"edited here\n")
        report = self.get(worker, job, ["data"])
        self.check(report, unchanged=1)
        self.assertEqual((self.project / "data").read_text(), "edited here\n")
        (self.project / "data").unlink()
        self.check(self.get(worker, job, ["data"]), written=["data"])

    def test_elsewhere_fetches_conflicted_files_without_touching_anything(self):
        worker, job = self.added()
        os.utime(self.project / "dir" / "out")
        other = self.root / "elsewhere"
        self.check(self.get(worker, job, ["dir/out"], into=other), written=["dir/out"])
        self.assertEqual((other / "dir" / "out").read_text(), "result\n")
        self.assertEqual((self.project / "dir" / "out").read_text(), "older\n")

    def test_a_file_changed_while_it_was_being_fetched(self):
        self.put("code", b"old\n")
        worker, job = self.job("echo new > code")
        fetch = worker.fetch

        def editing(*args):
            (self.project / "code").write_text("typed meanwhile\n")
            return fetch(*args)

        with mock.patch.object(worker, "fetch", editing):
            self.check(self.get(worker, job, changed=True), conflicts=["code"])
        self.assertEqual((self.project / "code").read_text(), "typed meanwhile\n")
        self.assertEqual(list(self.project.glob("*.runthere-part")), [])
        self.assertEqual(list(self.project.glob(".*.runthere-part")), [])

    def test_modes(self):
        self.put("tool", b"old\n").chmod(0o700)
        worker, job = self.job("echo new > tool; chmod 755 tool; echo x > run; chmod 6777 run")
        self.get(worker, job, changed=True)
        self.assertEqual((self.project / "tool").stat().st_mode & 0o7777, 0o700)  # kept
        self.assertEqual((self.project / "run").stat().st_mode & 0o7777, 0o755)

    def test_nothing_is_written_over_or_through_a_link(self):
        worker, job = self.job("echo r > leaf; mkdir sub out; echo r > sub/f; echo r > out/f")
        outside = self.root / "outside"
        outside.mkdir()
        (self.project / "real").mkdir()
        os.symlink(outside / "leaf", self.project / "leaf")
        os.symlink("real", self.project / "sub")  # inside the project
        os.symlink(outside, self.project / "out")  # outside it

        self.check(self.get(worker, job, changed=True), conflicts=["leaf", "out/f", "sub/f"])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list((self.project / "real").iterdir()), [])

        # A named path may go through a link that stays inside, but not out of it.
        report = self.get(worker, job, ["leaf", "out", "sub"])
        self.check(report, written=["sub/f"], conflicts=["leaf", "out/f"])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((self.project / "leaf").is_symlink())

    def test_something_else_is_in_the_way(self):
        worker, job = self.job("echo r > a; mkdir b; echo r > b/c")
        (self.project / "a").mkdir()
        (self.project / "b").write_text("a file")
        self.check(self.get(worker, job, changed=True), conflicts=["a", "b/c"])

    def test_deletions_are_listed_and_never_applied(self):
        self.put("doomed", b"x")
        worker, job = self.job("rm doomed")
        for report in (self.get(worker, job, changed=True), self.get(worker, job, ["doomed"])):
            self.assertEqual(report.deleted, ["doomed"])
        self.assertTrue((self.project / "doomed").exists())

    def test_a_path_that_matches_nothing(self):
        worker, job = self.job("echo r > out")
        report = self.get(worker, job, ["out", "nope/"])
        self.assertEqual((report.written, report.unmatched), (["out"], ["nope"]))
        with self.assertRaisesRegex(RunthereError, "nope"):
            worker.pull(job["id"], "nope", self.project)


class FakeWorker:
    """A worker that says whatever a test wants it to."""

    def __init__(self, contents: dict, status: str = "added", **reply):
        self.contents = contents
        self.reply = {
            "files": [{"path": path, "size": len(data), "mode": 0o644, "sha256": sha(data),
                       "status": status, "before": None} for path, data in contents.items()],
            "deleted": [], "unmatched": [], **reply,
        }
        self.stream = None

    def files(self, job_id, request):
        return self.reply

    def fetch(self, job_id, entries):
        data = self.stream
        if data is None:
            data = b"".join(
                blobs.header(sha(self.contents[path]), len(self.contents[path]) - offset, offset)
                + self.contents[path][offset:] for path, offset in entries
            )
        return mock.Mock(), io.BytesIO(data)

    def retrying(self):
        pass


class ClientCase(unittest.TestCase):
    def setUp(self):
        import tempfile

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)
        self.into = self.root / "into"
        self.into.mkdir()

    def get(self, worker, paths=(), changed=False, **options):
        options.setdefault("submitted", 2_000_000_000)
        return download.download(worker, "0" * 12, self.into, paths=list(paths),
                                 changed=changed, **options)

    def written(self) -> list:
        return sorted(p.relative_to(self.into).as_posix() for p in self.into.rglob("*")
                      if p.is_file())


class HostileWorkerTests(ClientCase):
    def refused(self, worker, **request):
        request = request or {"changed": True}
        with self.assertRaises(RunthereError):
            self.get(worker, **request)
        self.assertEqual(self.written(), [])
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name != "home"), ["into"])

    def test_just_over_the_size_limit_does_not_read_as_at_it(self):
        plan = mock.Mock(path="big", size=download.MAX_CHANGED_BYTES + 1)
        self.assertIn("(201 MB), more than", download._too_large([plan]))

    def test_a_rename_in_capitals_only_is_said_on_a_disk_that_ignores_them(self):
        (self.into / "Notes.txt").write_bytes(b"same")
        if not (self.into / "NOTES.TXT").exists():  # a disk that keeps the two apart
            os.link(self.into / "Notes.txt", self.into / "NOTES.TXT")
        report = self.get(FakeWorker({"NOTES.TXT": b"same"}, deleted=["Notes.txt"]),
                          changed=True)
        self.assertEqual((report.recased, report.deleted), (["Notes.txt to NOTES.TXT"], []))

    def test_an_empty_file_of_a_lost_job_does_not_replace_one_with_content(self):
        (self.into / "data.txt").write_bytes(b"good")
        worker = FakeWorker({"data.txt": b"", "new.txt": b""})
        report = self.get(worker, paths=["data.txt", "new.txt"], lost=True,
                          uploaded={"data.txt": sha(b"good")})
        self.assertEqual(report.written, ["new.txt"])
        self.assertEqual([path for path, _ in report.conflicts], ["data.txt"])
        self.assertEqual((self.into / "data.txt").read_bytes(), b"good")

    def test_a_file_that_was_deleted_is_still_listed(self):
        (self.into / "Notes.txt").write_bytes(b"old")
        report = self.get(FakeWorker({"other": b"x"}, deleted=["Notes.txt"]), changed=True)
        self.assertEqual((report.recased, report.deleted), ([], ["Notes.txt"]))

    def test_paths_that_leave_the_destination(self):
        for path in ("../escape", "/absolute", "a/../../escape", "a//b", ""):
            self.refused(FakeWorker({path: b"x"}))

    def test_only_the_requested_paths_are_accepted(self):
        for path in ("planted", "results/wanted-not", "results"):
            self.refused(FakeWorker({path: b"x"}), paths=["results/wanted"])
        self.refused(FakeWorker({}, unmatched=["something else"]), paths=["a"])
        self.refused(FakeWorker({}, deleted=["something else"]), paths=["a"])

    def test_malformed_replies(self):
        good = FakeWorker({"a": b"x"}).reply["files"][0]
        for reply in (
            {"files": "a"}, {"files": [1]}, {"files": [good, good]},
            {"files": [{**good, "size": -1}]}, {"files": [{**good, "sha256": "nothex"}]},
            {"files": [{**good, "mode": "7"}]}, {"files": [{**good, "status": "gone"}]},
            {"files": [{**good, "before": 5}]}, {"deleted": [1]}, {"deleted": None},
        ):
            worker = FakeWorker({"a": b"x"})
            worker.reply.update(reply)
            self.refused(worker)
        with self.assertRaisesRegex(RunthereError, "job ID"):
            download.download(FakeWorker({}), "../../x", self.into, changed=True)

    def test_wrong_frames(self):
        frame = blobs.header(sha(b"data"), 4, 0) + b"data"
        for stream in (
            blobs.header(sha(b"other"), 4, 0) + b"data",
            blobs.header(sha(b"data"), 3, 0) + b"dat",
            blobs.header(sha(b"data"), 3, 1) + b"ata",
            frame + frame,
            frame + b"more",
            b"not a header\n",
            b"x" * 1000,
        ):
            worker = FakeWorker({"a": b"data"})
            worker.stream = stream
            with self.assertRaises(RunthereError):
                self.get(worker, changed=True)
            shutil.rmtree(self.into)
            self.into.mkdir()

    def test_a_missing_frame_and_wrong_content_leave_nothing(self):
        for stream in (b"", blobs.header(sha(b"data"), 4, 0) + b"da",
                       blobs.header(sha(b"data"), 4, 0) + b"evil"):
            worker = FakeWorker({"a": b"data"})
            worker.stream = stream
            with mock.patch.object(download.time, "sleep"):
                self.refused(worker)

    def test_names_cannot_carry_terminal_escapes(self):
        worker = FakeWorker({}, deleted=["a\x1b[2Jb"])
        self.assertNotIn("\x1b", "".join(self.get(worker, changed=True).deleted))

    def test_unicode_names(self):
        report = self.get(FakeWorker({"données ü.txt": b"ok"}), changed=True)
        self.assertEqual(report.written, ["données ü.txt"])
        self.assertEqual((self.into / "données ü.txt").read_bytes(), b"ok")

    def test_a_very_long_name(self):
        name = "é" * 127  # 254 bytes
        self.assertLessEqual(len(download.partial_name(name, "0" * 64).encode()), 255)
        self.assertEqual(self.get(FakeWorker({name: b"ok"}), changed=True).written, [name])


class ProtectedPathTests(ClientCase):
    PROTECTED = [
        ".git/config", "a/.GIT/hooks/pre-commit", "b/.Hg/x", ".svn/x",
        ".github/workflows/ci.yml", "src/.env", "CLAUDE.md", "docs/claude.MD",
        "x/CLAUDE.local.md", "Agents.md", "AGENTS.override.md", "gemini.md",
        "certs/server.PEM", "k/deploy.Key", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519.pub", "home/ID_ED25519.pub",
        "bundle.p12", "bundle.pfx", "deploy.ppk",
    ]

    def worker(self, *paths):
        return FakeWorker({path: path.encode() for path in paths})

    def test_changed_writes_none_of_them(self):
        report = self.get(self.worker("fine", *self.PROTECTED), changed=True)
        self.assertEqual((report.written, report.conflicts), (["fine"], []))
        self.assertEqual(sorted(path for path, _ in report.skipped), sorted(self.PROTECTED))
        self.assertEqual(self.written(), ["fine"])

    def test_a_folder_does_not_carry_them_along(self):
        inside = [f"out/{path}" for path in self.PROTECTED]
        report = self.get(self.worker("out/fine", *inside), ["out"])
        self.assertEqual(report.written, ["out/fine"])
        self.assertEqual(len(report.skipped), len(inside))

    def test_naming_one_writes_it_but_never_version_control(self):
        named = [p for p in self.PROTECTED
                 if not any(part.casefold() in (".git", ".hg", ".svn") for part in p.split("/"))]
        for path in named:
            self.assertEqual(self.get(self.worker(path), [path]).written, [path], path)
        for path in set(self.PROTECTED) - set(named):
            report = self.get(self.worker(path), [path])
            self.assertEqual((report.written, [p for p, _ in report.skipped]), ([], [path]))

    def test_naming_a_folder_inside_a_protected_area(self):
        worker = self.worker(".claude/skills/x/SKILL.md", ".claude/skills/x/CLAUDE.md",
                             ".claude/skills/x/.hidden", ".claude/skills/x/.git/config")
        report = self.get(worker, [".claude/skills"])
        self.assertEqual(report.written, [".claude/skills/x/SKILL.md"])
        self.assertEqual(len(report.skipped), 3)

    def test_a_link_into_a_protected_folder(self):
        for folder in (".git", ".Claude"):
            shutil.rmtree(self.into)
            (self.into / folder).mkdir(parents=True)
            os.symlink(folder, self.into / "docs")
            for request in ({"changed": True}, {"paths": ["docs"]}, {"paths": ["docs/x"]}):
                report = self.get(self.worker("docs/x"), **request)
                self.assertEqual(report.written, [], (folder, request))
            self.assertEqual(list((self.into / folder).iterdir()), [])


class LimitTests(ClientCase):
    def test_too_many_or_too_large_downloads_nothing(self):
        contents = {"a/1": b"x" * 10, "a/2": b"x" * 10, "b/3": b"x" * 10, "top": b"x"}
        for limit in ({"MAX_CHANGED_FILES": 3}, {"MAX_CHANGED_BYTES": 30}):
            with mock.patch.multiple(download, **limit):
                report = self.get(FakeWorker(contents), changed=True)
            self.assertEqual((report.written, self.written()), ([], []))
            self.assertIn("a: 2 file(s)", report.too_large)
            self.assertIn("b: 1 file(s)", report.too_large)
            self.assertIn("-o", report.too_large)
        # What is named is fetched all the same.
        with mock.patch.object(download, "MAX_CHANGED_FILES", 0):
            self.assertEqual(self.get(FakeWorker({"a/1": b"x"}), ["a"]).written, ["a/1"])

    def test_at_the_limit(self):
        with mock.patch.multiple(download, MAX_CHANGED_FILES=2, MAX_CHANGED_BYTES=2):
            report = self.get(FakeWorker({"a": b"x", "b": b"y"}), changed=True)
        self.assertEqual((report.written, report.too_large), (["a", "b"], None))

    def test_changed_refuses_a_home_or_root_destination(self):
        home = self.root / "into"
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            for into in (home, Path(home.anchor)):
                with self.assertRaisesRegex(RunthereError, "home or root"):
                    download.download(FakeWorker({"a": b"x"}), "0" * 12, into, changed=True)
        self.assertEqual(self.written(), [])

    def test_a_job_that_did_not_succeed_has_its_changes_listed_only(self):
        report = self.get(FakeWorker({"a": b"x"}), changed=True, succeeded=False)
        self.assertEqual((report.written, report.listed, self.written()), ([], ["a"], []))
        report = self.get(FakeWorker({"a": b"x"}), ["a"], changed=True, succeeded=False)
        self.assertEqual((report.written, report.listed), (["a"], []))


class Cut(io.RawIOBase):
    """A response that breaks off after `limit` bytes."""

    def __init__(self, response, limit):
        self.response, self.left = response, limit

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.left:
            raise ConnectionResetError("cut")
        data = self.response.read(min(len(buffer), self.left))
        buffer[:len(data)] = data
        self.left -= len(data)
        return len(data)


class ResumeTests(JobCase):
    SIZE = 3 << 20

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(download, "PARTIAL_MIN", 1 << 20),
                      mock.patch.object(download.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def big_job(self):
        worker, job = self.job(f"head -c {self.SIZE} /dev/urandom > big; echo s > small")
        data = (self.work(job["id"]) / "big").read_bytes()
        return worker, job, data

    def cutting(self, worker, *limits):
        """Break the next responses after so many bytes; note what each request asked."""
        fetch, limits, asked = worker.fetch, list(limits), []

        def cut(job_id, entries):
            asked.append(entries)
            connection, response = fetch(job_id, entries)
            if limits:
                response = io.BufferedReader(Cut(response, limits.pop(0)))
            return connection, response

        return mock.patch.object(worker, "fetch", cut), asked

    def parts(self):
        return sorted(p.name for p in self.project.glob(".*.runthere-part"))

    def test_a_broken_connection_resumes(self):
        worker, job, data = self.big_job()
        patch, asked = self.cutting(worker, 2 << 20)
        with patch:
            report = self.get(worker, job, ["big", "small"])
        self.assertEqual(report.written, ["big", "small"])
        self.assertEqual((self.project / "big").read_bytes(), data)
        self.assertEqual(asked[0], [["big", 0], ["small", 0]])
        self.assertGreater(asked[1][0][1], 1 << 20)
        self.assertEqual(self.parts(), [])

    def test_a_later_command_resumes(self):
        worker, job, data = self.big_job()
        patch, asked = self.cutting(worker, 2 << 20, 0, 0, 0, 0, 0)
        with patch, self.assertRaisesRegex(RunthereError, "cut off"):
            self.get(worker, job, ["big"])
        self.assertFalse((self.project / "big").exists())
        partial = self.project / download.partial_name("big", sha(data))
        self.assertEqual(self.parts(), [partial.name])
        kept = partial.stat().st_size
        self.assertGreater(kept, 1 << 20)
        patch, asked = self.cutting(worker)
        with patch:
            self.assertEqual(self.get(worker, job, ["big"]).written, ["big"])
        self.assertEqual(asked, [[["big", kept]]])
        self.assertEqual((self.project / "big").read_bytes(), data)
        self.assertEqual(self.parts(), [])

    def test_a_successful_download_removes_old_partials_of_the_same_file(self):
        worker, job, data = self.big_job()
        stale = self.project / download.partial_name("big", sha(b"old contents"))
        unrelated = self.project / download.partial_name("other", sha(b"old contents"))
        stale.write_bytes(b"old partial")
        unrelated.write_bytes(b"unrelated partial")

        report = self.get(worker, job, ["big"])

        self.assertEqual(report.written, ["big"])
        self.assertEqual((self.project / "big").read_bytes(), data)
        self.assertFalse(stale.exists())
        self.assertEqual(unrelated.read_bytes(), b"unrelated partial")

    def test_a_successful_download_does_not_remove_a_locked_old_partial(self):
        worker, job, data = self.big_job()
        stale = self.project / download.partial_name("big", sha(b"old contents"))
        stale.write_bytes(b"old partial")
        with open(stale, "r+b") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            report = self.get(worker, job, ["big"])
            self.assertTrue(stale.exists())
        self.assertEqual(report.written, ["big"])
        self.assertEqual((self.project / "big").read_bytes(), data)

    def test_a_small_file_leaves_no_partial_file(self):
        worker, job = self.job("head -c 500000 /dev/urandom > mid")
        patch, _ = self.cutting(worker, *[200_000] * 8)
        with patch, self.assertRaisesRegex(RunthereError, "cut off"):
            self.get(worker, job, ["mid"])
        self.assertEqual((self.parts(), (self.project / "mid").exists()), ([], False))

    def test_a_damaged_partial_file_is_started_over_once(self):
        worker, job, data = self.big_job()
        partial = self.project / download.partial_name("big", sha(data))
        partial.write_bytes(bytes(2 << 20))
        patch, asked = self.cutting(worker)
        with patch:
            self.assertEqual(self.get(worker, job, ["big"]).written, ["big"])
        self.assertEqual(asked, [[["big", 2 << 20]], [["big", 0]]])
        self.assertEqual((self.project / "big").read_bytes(), data)

    def test_a_link_in_the_place_of_the_partial_file_is_not_followed(self):
        worker, job, data = self.big_job()
        outside = self.root / "outside"
        outside.write_text("untouched")
        os.symlink(outside, self.project / download.partial_name("big", sha(data)))
        report = self.get(worker, job, ["big"])
        self.assertEqual(([p for p, _ in report.conflicts], outside.read_text()),
                         (["big"], "untouched"))

    def test_two_downloads_do_not_share_a_partial_file(self):
        worker, job, data = self.big_job()
        with open(self.project / download.partial_name("big", sha(data)), "wb") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            report = self.get(worker, job, ["big", "small"])
        self.assertEqual((report.written, [p for p, _ in report.conflicts]), (["small"], ["big"]))


class UnreachableFetchTests(ClientCase):
    def test_a_worker_that_goes_away(self):
        worker = FakeWorker({"a": b"data"})
        worker.fetch = mock.Mock(side_effect=Unreachable("gone"))
        with mock.patch.object(download.time, "sleep"), self.assertRaises(RunthereError):
            self.get(worker, changed=True)
        self.assertEqual(self.written(), [])


if __name__ == "__main__":
    unittest.main()
