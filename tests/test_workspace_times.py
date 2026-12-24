"""`run --workspace` when what a job made was downloaded and is uploaded again.

The build script does what `make` does with `app: main.c`, comparing the times in full,
so that the tests do not depend on which `make` the machine has.
"""

import json
import os
import sys
import unittest

from workercase import WorkerCase

from runthere import download, workspace

BUILD = """
import os, sys
if (not os.path.exists("app")
        or os.stat("main.c").st_mtime_ns > os.stat("app").st_mtime_ns):
    with open("main.c", "rb") as source:
        data = source.read()
    with open("app", "wb") as target:
        target.write(b"built from " + data)
    print("built")
else:
    print("up to date")
"""


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class WorkspaceTimeTests(WorkerCase):
    def setUp(self):
        super().setUp()
        self.client = self.worker()
        self.put("main.c", "v1")

    def put(self, name, text):
        (self.project / name).write_text(text)

    def read(self, name):
        return (self.project / name).read_text()

    def job(self, script=BUILD, fetch=()):
        """Run a script in the workspace, and `-o` for the files in `fetch`.
        Returns what the script printed."""
        sent = self.client.submit(self.project, [sys.executable, "-c", script],
                                  keep_workspace=True)
        job = self.wait(self.client, sent.job["id"])
        said = (self.server.jobs.directory(job["id"]) / "output.log").read_text()
        self.assertEqual(job["state"], "succeeded", said)
        if fetch:
            report = download.download(self.client, job["id"], self.project, fetch)
            self.assertTrue(report.complete, report)
        self.work_of_last = self.work(job["id"])
        return said.strip()

    def there(self, name):
        return (self.work_of_last / name).read_text()

    def test_each_edit_is_built_when_the_output_is_downloaded_every_time(self):
        for version in ("v1", "v2", "v3", "v4"):
            self.put("main.c", version)
            self.assertEqual(self.job(fetch=["app"]), "built", version)
            self.assertEqual(self.read("app"), f"built from {version}")

    def test_unchanged_source_is_up_to_date_after_a_download(self):
        self.job(fetch=["app"])
        self.assertEqual(self.job(fetch=["app"]), "up to date")
        self.assertEqual(self.job(), "up to date")

    def test_an_old_download_does_not_pass_for_a_build_of_later_edits(self):
        self.job(fetch=["app"])
        for version in ("v2", "v3", "v4"):  # without -o: the local app stays at v1
            self.put("main.c", version)
            self.assertEqual(self.job(), "built", version)
            self.assertEqual(self.there("app"), f"built from {version}")

    def test_a_newer_build_is_kept_over_an_old_download(self):
        self.job(fetch=["app"])
        self.put("main.c", "v2")
        self.assertEqual(self.job(), "built")
        self.assertEqual(self.job(fetch=["app"]), "up to date")
        self.assertEqual(self.read("app"), "built from v2")

    def test_a_downloaded_generated_source_does_not_hide_an_old_build(self):
        build = BUILD.replace("main.c", "gen.c")
        self.job("open('gen.c', 'w').write('one')", fetch=["gen.c"])
        self.assertEqual(self.job("open('gen.c', 'w').write('two')\n" + build), "built")
        # The source in the workspace is the one `app` was built from.
        self.assertEqual(self.job(build, fetch=["gen.c"]), "up to date")
        self.assertEqual(self.there("gen.c"), "two")
        self.assertEqual(self.there("app"), "built from two")
        self.assertEqual(self.read("gen.c"), "two")

    def test_an_edit_made_while_a_job_changed_the_file_stays_the_users_own(self):
        build = BUILD.replace("main.c", "gen.c")
        self.job("open('gen.c', 'w').write('one')", fetch=["gen.c"])
        self.job(build)
        self.job("open('gen.c', 'w').write('two')\n" + build)
        self.put("gen.c", "mine")
        self.assertEqual(self.job(build), "built")
        self.job("open('gen.c', 'w').write('three')\n" + build)
        self.assertEqual(self.job(build), "built")
        self.assertEqual(self.there("app"), "built from mine")

    def test_a_downloaded_output_that_a_job_replaced_by_a_folder_is_put_back(self):
        self.job(fetch=["app"])
        self.job("import os; os.remove('app'); os.mkdir('app')")
        self.job("pass")
        self.assertEqual(self.there("app"), "built from v1")

    def test_an_old_download_does_not_pass_after_a_job_deleted_the_output(self):
        self.job(fetch=["app"])
        self.put("main.c", "v2")
        self.job()
        self.job("import os; os.remove('app')")
        self.assertEqual(self.job(), "built")
        self.assertEqual(self.there("app"), "built from v2")

    def test_an_edit_is_built_over_an_output_that_was_there_from_the_start(self):
        self.put("app", "built on the laptop")
        os.utime(self.project / "app", (1_000_000, 1_000_000))
        self.assertEqual(self.job(), "built")
        self.put("main.c", "v2")
        self.assertEqual(self.job(), "built")
        self.assertEqual(self.there("app"), "built from v2")

    def test_an_edit_counts_although_a_job_had_rewritten_the_file(self):
        self.put("app", "built on the laptop")
        os.utime(self.project / "app", (1_000_000, 1_000_000))
        self.job(BUILD + "open('main.c', 'a').write(' formatted')\n")
        self.put("main.c", "v2")
        self.assertEqual(self.job(), "built")
        self.assertEqual(self.there("app"), "built from v2")

    def test_a_source_that_a_job_rewrote_goes_back_and_is_built_from(self):
        self.job("open('main.c', 'w').write('rewritten')\n" + BUILD)
        self.assertEqual(self.job(), "built")
        self.assertEqual(self.there("app"), "built from v1")

    def test_a_rewritten_source_that_was_downloaded_needs_no_new_build(self):
        self.job("open('main.c', 'w').write('formatted')\n" + BUILD)
        self.put("main.c", "formatted")  # as `--changed` would leave it
        self.assertEqual(self.job(), "up to date")

    def test_an_older_copy_a_job_put_in_place_counts_as_a_change(self):
        self.job()
        # The job swaps in a file with an old time, as `cp -p` and `tar x` do.
        self.job("import os; open('main.c', 'w').write('other'); os.utime('main.c', (1, 1))")
        self.put("main.c", "other")
        self.assertEqual(self.job(), "built")

    def test_a_generated_file_that_was_edited_stays_the_users_own(self):
        script = ("import os\n"
                  "if not os.path.exists('main.c.gen'): open('main.c.gen', 'w').write('made')\n")
        self.job(script, fetch=["main.c.gen"])
        self.job(script)
        self.put("main.c.gen", "edited")
        build = BUILD.replace("main.c", "main.c.gen")
        self.assertEqual(self.job(build), "built")
        # A job writes its own version over the edit and builds from that.
        self.job("open('main.c.gen', 'w').write('regenerated')\n" + build)
        self.assertEqual(self.job(build), "built")
        self.assertEqual(self.there("app"), "built from edited")

    def test_state_from_an_earlier_release_is_read(self):
        self.job(fetch=["app"])
        state_file = next((self.root / "server" / "workspaces").rglob(workspace.STATE))
        state = json.loads(state_file.read_text())
        del state["made"]
        state_file.write_text(json.dumps(state))
        self.put("main.c", "v2")
        self.assertEqual(self.job(fetch=["app"]), "built")
        self.assertEqual(self.read("app"), "built from v2")


if __name__ == "__main__":
    unittest.main()
