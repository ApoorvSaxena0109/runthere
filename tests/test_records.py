"""Client job records and upload lists are eventually pruned."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import records


class RecordExpiryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir(parents=True)

    def test_expiry_keeps_recently_used_workspace_and_drops_old_records(self):
        active = self.jobs / "box-active.json"
        active.write_text(json.dumps({"host": "box", "root": "/workspace",
                                      "submitted": time.time() - 45 * 86400}))
        active_sent = self.jobs / "box-active.sent.json"
        active_sent.write_text(json.dumps({"file": "digest"}))
        old = self.jobs / "box-old.json"
        old.write_text(json.dumps({"host": "box", "root": "/old",
                                   "submitted": time.time() - 120 * 86400}))
        old_sent = self.jobs / "box-old.sent.json"
        old_sent.write_text(json.dumps({"file": "digest"}))
        old_time = time.time() - 45 * 86400
        os.utime(active, (old_time, old_time))
        os.utime(active_sent, (old_time, old_time))
        stale_time = time.time() - 120 * 86400
        os.utime(old, (stale_time, stale_time))
        os.utime(old_sent, (stale_time, stale_time))

        self.assertEqual(records.find("active")["root"], "/workspace")
        self.assertEqual(records.uploaded("active"), {"file": "digest"})
        records._expire()

        self.assertTrue(active.exists())
        self.assertTrue(active_sent.exists())
        self.assertFalse(old.exists())
        self.assertFalse(old_sent.exists())

    def test_rename_moves_the_records_of_one_worker(self):
        for host, job in (("box", "one"), ("boxer", "two"), ("gpu", "three")):
            records.save(host, job, Path("/project"), 5.0, {"host": "box"})
        (self.jobs / "box-broken.json").write_text("{")
        records.rename("box", "my lab")
        self.assertEqual({job: records.find(job)["host"] for job in ("one", "two", "three")},
                         {"one": "my lab", "two": "boxer", "three": "gpu"})
        self.assertEqual(records.find("one"), {"host": "my lab", "root": str(Path("/project")),
                                               "submitted": 5.0})
        self.assertEqual(records.uploaded("one"), {"host": "box"})
        self.assertEqual((self.jobs / "box-broken.json").read_text(), "{")


if __name__ == "__main__":
    unittest.main()
