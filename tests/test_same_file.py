"""Two results that differ only in capitals, on a disk that keeps them as one file."""

import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import blobs, download

FILES = {"Report.txt": b"one", "report.txt": b"two"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Worker:
    """What `download` asks of a worker, for a finished job that wrote `FILES`."""

    def files(self, job_id, request):
        entries = [{"path": path, "size": len(data), "mode": 0o644, "sha256": sha(data),
                    "status": "added", "before": None} for path, data in FILES.items()]
        return {"files": entries, "deleted": [], "unmatched": []}

    def fetch(self, job_id, entries):
        stream = b"".join(blobs.header(sha(FILES[path]), len(FILES[path]), 0) + FILES[path]
                          for path, _ in entries)
        return mock.Mock(), io.BytesIO(stream)  # the connection and the response


class SameFileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)
        self.here = self.root / "project"
        self.here.mkdir()

    def one_file_for_both(self):
        """A disk that ignores case, on any machine: both names lead to `report.txt`."""
        place = download._place

        def lower(wanted, destination):
            refusal = place(wanted, destination)
            wanted.target = wanted.target.parent / wanted.target.name.lower()
            return refusal

        patch = mock.patch.object(download, "_place", lower)
        patch.start()
        self.addCleanup(patch.stop)

    def pull(self):
        return download.download(Worker(), "0" * 12, self.here, ["Report.txt", "report.txt"])

    def test_the_second_is_not_said_to_have_been_changed_here(self):
        self.one_file_for_both()
        first = self.pull()
        self.assertEqual(first.written, ["Report.txt"])
        self.assertEqual(first.conflicts,
                         [("report.txt", "on this disk it is the same file as Report.txt")])
        again = self.pull()
        self.assertEqual(again.written, [])
        self.assertEqual(again.conflicts, first.conflicts)

    def test_the_first_is_named_too_when_the_disk_holds_the_second(self):
        self.one_file_for_both()
        (self.here / "report.txt").write_bytes(b"two")
        self.assertEqual(self.pull().conflicts,
                         [("Report.txt", "on this disk it is the same file as report.txt")])

    def test_two_files_of_their_own_are_reported_as_changed(self):
        (self.here / "probe").write_bytes(b"")
        if (self.here / "PROBE").exists():
            self.skipTest("this disk ignores case")
        for name in FILES:
            (self.here / name).write_bytes(b"mine")
        self.assertEqual(self.pull().conflicts,
                         [("Report.txt", "changed here too"), ("report.txt", "changed here too")])


if __name__ == "__main__":
    unittest.main()
