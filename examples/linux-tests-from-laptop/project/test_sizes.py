import platform
import unittest

from sizes import human


class Sizes(unittest.TestCase):
    def test_boundary(self):
        self.assertEqual(human(1024), "1 KiB")

    def test_half(self):
        self.assertEqual(human(1536), "1.5 KiB")

    @unittest.skipUnless(platform.system() == "Linux", "needs /proc")
    def test_reads_proc(self):
        with open("/proc/self/status") as f:
            self.assertIn("VmRSS", f.read())
