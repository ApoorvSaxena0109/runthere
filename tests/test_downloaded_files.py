"""Which downloaded files are written, and with what permissions."""

import os
import unittest

from test_results import ClientCase, FakeWorker


@unittest.skipIf(os.name == "nt", "POSIX permissions")
class ModeTests(ClientCase):
    def test_a_new_file_respects_the_umask_and_an_old_one_keeps_its_mode(self):
        (self.into / "old").write_bytes(b"x")
        os.chmod(self.into / "old", 0o640)
        worker = FakeWorker({"new": b"data", "old": b"x"})
        for entry in worker.reply["files"]:
            entry["mode"] = 0o755
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        self.get(worker, paths=["new", "old"])
        self.assertEqual(os.stat(self.into / "new").st_mode & 0o7777, 0o700)
        self.assertEqual(os.stat(self.into / "old").st_mode & 0o7777, 0o640)
        self.assertEqual(os.umask(0o077), 0o077)  # left as it was


class AgentFileTests(ClientCase):
    def test_agent_instructions_and_settings_are_written_only_when_named(self):
        names = ["AGENT.md", "QWEN.md", "opencode.json", "sub/opencode.jsonc"]
        worker = FakeWorker({name: b"do this" for name in names})
        report = self.get(worker, changed=True)
        self.assertEqual(self.written(), [])
        self.assertEqual([path for path, _ in report.skipped], names)
        self.get(FakeWorker({"QWEN.md": b"do this"}), paths=["QWEN.md"])
        self.assertEqual(self.written(), ["QWEN.md"])


if __name__ == "__main__":
    unittest.main()
