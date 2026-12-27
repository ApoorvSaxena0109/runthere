"""`run --workspace`, `run --tail` and the line about what was not uploaded."""

import contextlib
import io
import os
import shlex
import sys
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, cli, manifest, workspace


class Case(WorkerCase):
    def run_(self, script, **options):
        options.setdefault("keep_workspace", True)
        sent = self.client.submit(self.project, ["sh", "-c", script], **options)
        job = self.wait(self.client, sent.job["id"])
        return job, self.output(job["id"])

    def output(self, job_id):
        return (self.server.jobs.directory(job_id) / "output.log").read_text()

    def setUp(self):
        super().setUp()
        self.client = self.worker()

    def put(self, name, text):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class WorkspaceTests(Case):
    def test_what_a_job_made_is_there_for_the_next_at_the_same_path(self):
        self.put("src/a.txt", "one")
        self.put("old.txt", "old")
        first, said = self.run_("pwd; mkdir -p built; echo 1 >> built/count")
        self.assertEqual(first["state"], "succeeded", said)
        (self.project / "old.txt").unlink()
        self.put("src/a.txt", "two")
        second, again = self.run_("pwd; echo 2 >> built/count; cat built/count src/a.txt; ls")
        path = said.splitlines()[0]
        self.assertEqual(again.splitlines(), [path, "1", "2", "twobuilt", "src"])
        self.assertEqual(second["changes"]["added"], 1)  # built/count, and nothing uploaded
        self.assertEqual(second["changes"]["modified"], 0)
        # Its files moved on, and the earlier job says so instead of showing the later ones.
        with self.assertRaisesRegex(RunthereError, "took over this workspace"):
            self.client.files(first["id"], ["built/count"])

    def test_removed_empty_folders_go_but_job_folders_stay(self):
        (self.project / "gone" / "nested").mkdir(parents=True)
        for name in ("keep", "populated", "with-child"):
            (self.project / name).mkdir()
        first, said = self.run_("mkdir made with-child/made; echo built > populated/file")
        self.assertEqual(first["state"], "succeeded", said)
        for name in ("gone/nested", "gone", "populated", "with-child"):
            (self.project / name).rmdir()
        for _ in range(2):
            job, said = self.run_("ls; cat populated/file; test -d with-child/made", new=True)
            self.assertEqual(job["state"], "succeeded", said)
            self.assertEqual(said.splitlines(), ["keep", "made", "populated", "with-child", "built"])

    def test_a_folder_that_is_ignored_from_now_on_stays(self):
        for name in ("single", "cache/inside"):
            (self.project / name).mkdir(parents=True)
        self.run_("true")
        self.put(".runthereignore", "single/\ncache/\n")
        look = "test -d single && test -d cache/inside && echo kept"
        job, said = self.run_(look)
        self.assertEqual((job["state"], said), ("succeeded", "kept\n"))
        for name in ("single", "cache/inside", "cache"):
            (self.project / name).rmdir()
        (self.project / ".runthereignore").unlink()
        job, said = self.run_(look, new=True)
        self.assertEqual((job["state"], said), ("succeeded", "kept\n"))

    def test_removed_folders_do_not_follow_links_or_remove_replacement_files(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "nested").mkdir()
        (self.project / "gone" / "nested").mkdir(parents=True)
        (self.project / "replaced").mkdir()
        first, said = self.run_(
            f"rmdir gone/nested gone replaced; ln -s '{outside}' gone; echo built > replaced")
        self.assertEqual(first["state"], "succeeded", said)
        for name in ("gone/nested", "gone", "replaced"):
            (self.project / name).rmdir()
        job, said = self.run_("test -h gone && cat replaced")
        self.assertEqual((job["state"], said), ("succeeded", "built\n"))
        self.assertTrue((outside / "nested").is_dir())

    def test_a_workspace_without_folder_metadata_starts_tracking_on_next_upload(self):
        (self.project / "legacy").mkdir()
        self.run_("true")
        # A workspace saved by an older worker does not say which folders were uploaded.
        state_path = next(self.server.jobs.workspace_root.rglob(workspace.STATE))
        state = workspace.read_json(state_path, {})
        state.pop("dirs", None)
        workspace.write_json(state_path, state)
        (self.project / "legacy").rmdir()
        (self.project / "tracked").mkdir()
        self.run_("true", new=True)
        (self.project / "tracked").rmdir()
        job, said = self.run_("ls", new=True)
        self.assertEqual((job["state"], said), ("succeeded", "legacy\n"))

    def test_a_file_that_is_ignored_from_now_on_stays(self):
        self.put("model.ckpt", "start")
        self.put("cache/index", "start")
        self.put("gone.txt", "old")
        first, said = self.run_("echo trained > model.ckpt; echo built > cache/index")
        self.assertEqual(first["state"], "succeeded", said)
        self.put(".runthereignore", "model.ckpt\ncache/\n")
        (self.project / "gone.txt").unlink()
        look = "cat model.ckpt cache/index; test -e gone.txt || echo removed"
        second, said = self.run_(look)
        self.assertEqual(said, "trained\nbuilt\nremoved\n")
        # No longer one of the uploaded files: deleting the local copies changes nothing.
        (self.project / ".runthereignore").unlink()
        (self.project / "model.ckpt").unlink()
        (self.project / "cache" / "index").unlink()
        (self.project / "cache").rmdir()
        third, said = self.run_(look)
        self.assertEqual(said, "trained\nbuilt\nremoved\n")

    def test_a_kept_file_is_not_reported_as_made_by_the_job(self):
        """Or `--changed` would fetch it, or count it towards its limit, on every run."""
        self.put("data/set.bin", "uploaded")
        first, said = self.run_("true")
        self.assertEqual(first["state"], "succeeded", said)
        self.put(".runthereignore", "data/\n")
        for script in ("true", "true # again"):
            job, said = self.run_(script)
            found = job["changes"]
            self.assertEqual((found["added"], found["modified"], found["deleted"]), (0, 0, 0))
        changed, said = self.run_("echo more >> data/set.bin")
        self.assertEqual(changed["changes"]["modified"], 1, said)
        later, said = self.run_("cat data/set.bin")  # the job's from now on
        self.assertEqual(said, "uploadedmore\n")
        self.assertEqual(later["changes"]["added"], 1)

    def test_a_kept_file_that_is_uploaded_again_is_yours_as_before(self):
        self.put("settings", "mine")
        first, said = self.run_("true")
        self.assertEqual(first["state"], "succeeded", said)
        self.put(".runthereignore", "settings\n")
        self.run_("true")
        (self.project / ".runthereignore").unlink()
        changing, said = self.run_("echo theirs > settings")
        self.assertEqual(changing["state"], "succeeded", said)
        last, said = self.run_("cat settings")
        self.assertEqual(said, "mine")

    def test_a_folder_renamed_in_capitals_only_is_renamed_there(self):
        """On a case-insensitive disk the folder stays, held by what the job made in it."""
        self.put("Utils/Deep/a.txt", "one")
        first, said = self.run_("touch Utils/made Utils/Deep/made")
        self.assertEqual(first["state"], "succeeded", said)
        (self.project / "Utils" / "Deep").rename(self.project / "Utils" / "t")
        (self.project / "Utils" / "t").rename(self.project / "Utils" / "deep")
        (self.project / "Utils").rename(self.project / "t")
        (self.project / "t").rename(self.project / "utils")
        job, said = self.run_("cat utils/deep/a.txt; echo; ls; ls utils utils/deep")
        self.assertEqual(job["state"], "succeeded", said)
        same_name = (self.project / "UTILS").exists()  # this disk folds case
        lines = said.splitlines()
        self.assertEqual((lines[0], "utils" in lines), ("one", True), said)
        self.assertIn("deep", lines)
        self.assertEqual("Utils" in lines, not same_name, said)

    def recased(self, there: list, uploaded: set) -> list:
        """The files of a folder once `_recase` has seen `uploaded`, on a stand-in for a
        disk that ignores capitals: a name is found however it is spelled."""
        top = self.root / "recase"
        for path in there:
            (top / path).parent.mkdir(parents=True, exist_ok=True)
            (top / path).write_text("x")
        real = workspace._status

        def folding(name, folder):
            spelled = [other for other in os.listdir(folder) if other.casefold() == name.casefold()]
            return real(spelled[0] if spelled else name, folder)

        opened = os.open(top, os.O_RDONLY)
        try:
            with mock.patch.object(workspace, "_status", folding):
                workspace._recase(opened, uploaded)
        finally:
            os.close(opened)
        return sorted(path.relative_to(top).as_posix() for path in top.rglob("*") if path.is_file())

    def test_a_folder_that_the_last_upload_did_not_have_takes_the_new_capitals(self):
        self.assertEqual(
            self.recased(["Utils/Deep/__pycache__/a.pyc"], {"utils/deep/mod.py"}),
            ["utils/deep/__pycache__/a.pyc"])

    def test_a_file_that_a_job_renamed_in_capitals_takes_the_projects_again(self):
        self.assertEqual(self.recased(["NOTES.TXT", "Src/Main.PY", "kept"],
                                      {"Notes.txt", "src/main.py", "kept", "new"}),
                         ["Notes.txt", "kept", "src/main.py"])

    def test_only_changed_files_look_new(self):
        self.put("same", "s")
        self.put("edited", "e")
        os.utime(self.project / "same", (1_000_000, 1_000_000))
        self.run_("touch -t 200101010000 built")  # macOS's touch and stat are not GNU's
        self.put("edited", "f")
        os.utime(self.project / "edited", (900_000, 900_000))  # a client clock that is behind
        mtime = 'import os; print(int(os.stat("same").st_mtime))'
        _, said = self.run_("find . -newer built -type f | sort; "
                            f"{shlex.quote(sys.executable)} -c {shlex.quote(mtime)}")
        self.assertEqual(said.split(), ["./edited", "1000000"])

    def test_links_left_by_a_job_are_not_written_through(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "f").write_text("untouched")
        self.put("sub/f", "uploaded")
        self.put("g", "uploaded")
        self.run_(f"rm -r sub g; ln -s '{outside}' sub; ln -s '{outside}/f' g")
        job, said = self.run_("cat sub/f g; test -h sub || test -h g || echo plain")
        self.assertEqual(job["state"], "succeeded", said)
        self.assertEqual(said, "uploadeduploadedplain\n")
        self.assertEqual((outside / "f").read_text(), "untouched")

    def test_a_removed_file_is_not_deleted_through_a_link(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "f").write_text("untouched")
        self.put("sub/f", "uploaded")
        self.put("keep", "k")
        self.run_(f"rm -r sub; ln -s '{outside}' sub")
        (self.project / "sub" / "f").unlink()
        (self.project / "sub").rmdir()
        job, said = self.run_("true")
        self.assertEqual(job["state"], "succeeded", said)
        self.assertEqual((outside / "f").read_text(), "untouched")

    def test_a_folder_replaced_by_a_link_starts_afresh(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.put("f", "1")
        self.run_(f'here=$PWD; cd ..; mv "$here" "$here.gone"; ln -s \'{outside}\' "$here"')
        self.put("f", "2")
        job, said = self.run_("cat f")
        self.assertEqual((job["state"], said), ("succeeded", "2"))
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_job_without_the_flag_has_a_fresh_folder(self):
        self.put("f", "1")
        self.run_("touch made")
        _, said = self.run_("ls", keep_workspace=False, new=True)
        self.assertEqual(said, "f\n")
        _, said = self.run_("ls", new=True)
        self.assertEqual(said, "f\nmade\n")

    def test_one_job_at_a_time(self):
        self.put("f", "1")
        sent = self.client.submit(self.project, ["sleep", "20"], keep_workspace=True)
        with self.assertRaisesRegex(RunthereError, "using this project's workspace"):
            self.client.submit(self.project, ["true"], keep_workspace=True)
        same = self.client.submit(self.project, ["sleep", "20"], keep_workspace=True)
        self.assertEqual((same.job["id"], same.existing), (sent.job["id"], True))
        self.client.submit(self.project, ["true"])  # without it, the job waits its turn
        self.client.cancel(sent.job["id"])

    def test_it_outlives_the_retention_of_jobs_but_not_the_token(self):
        self.put("f", "1")
        job, _ = self.run_("touch made")
        plain, _ = self.run_("true", keep_workspace=False, new=True)
        jobs = self.server.jobs
        jobs.purge(0)
        self.assertEqual(list(jobs.jobs), [job["id"]])
        for token_id in list(self.server.auth.list_tokens()):
            self.server.auth.revoke(token_id)
        jobs.purge(0)
        self.assertEqual(jobs.jobs, {})
        self.assertEqual(list(jobs.workspace_root.iterdir()), [])


class RunTests(Case):
    def invoke(self, *argv):
        out, err = io.BytesIO(), io.StringIO()
        text = io.TextIOWrapper(out, write_through=True)
        with mock.patch.dict(os.environ, {"RUNTHERE_TOKEN": self.token}), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(err):
            code = cli.main(["run", "--dir", str(self.project), *argv])
        return code, out.getvalue().decode(), err.getvalue()

    def setUp(self):
        super().setUp()
        from runthere.client import pair

        self.token = pair("127.0.0.1", self.server.server_address[1],
                          self.server.auth.create_code(), "t")[0]

    def test_tail_shows_only_the_end(self):
        code, out, err = self.invoke("--tail", "2", "--", "sh", "-c", "seq 1 50; exit 3")
        said = [line for line in out.splitlines() if not line.startswith("[")]  # the worker's
        self.assertEqual((code, said), (3, ["49", "50"]), err)

    def test_one_line_names_what_was_not_uploaded(self):
        for name in (".env", "node_modules/x/y", "src/__pycache__/m.pyc", "kept"):
            self.put(name, "v")
        _, _, err = self.invoke("--", "true")
        lines = [line for line in err.splitlines() if "ignore rules" in line]
        self.assertEqual(lines, ["runthere: not uploaded (ignore rules): .env, node_modules/, "
                                 "src/__pycache__/"])
        self.assertIn("and 2 more", cli.left_out_text([str(n) for n in range(8)]))

    def test_negation_like_ignore_rules_warn_once_without_reincluding_files(self):
        self.put(".runthereignore", "!.env\n  !.env.example\n")
        self.put(".env.example", "do not upload")
        code, out, err = self.invoke("--", "sh", "-c", "test ! -e .env.example && echo kept-out")
        self.assertEqual(code, 0, err)
        self.assertIn("kept-out", out)
        self.assertIn("not uploaded (ignore rules): .env.example", err)
        self.assertEqual(err.count(".runthereignore: lines starting with ! do not override ignore rules"), 1)


class LeftOutNameTests(unittest.TestCase):
    def test_a_worker_gets_tags_of_ignored_paths_and_matches_them_by_folder(self):
        left_out = {manifest.tag("notes/private.txt"), manifest.tag("data/")}
        self.assertNotIn("private", "".join(left_out))
        for path in ("notes/private.txt", "data/big/rows.csv"):
            self.assertTrue(workspace._listed(path, left_out), path)
        for path in ("notes/other.txt", "data"):
            self.assertFalse(workspace._listed(path, left_out), path)


if __name__ == "__main__":
    unittest.main()
