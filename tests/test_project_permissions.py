import unittest
from pathlib import Path
from unittest.mock import patch

from runthere import RunthereError, upload


class ProjectPermissions(unittest.TestCase):
    def test_unreadable_file_is_a_usage_error(self):
        error = PermissionError(13, "Permission denied", "unreadable.txt")
        with patch.object(upload.manifest, "scan", side_effect=error), \
                patch.object(upload.manifest, "StatCache"), \
                self.assertRaises(RunthereError) as caught:
            upload.Project(Path.cwd())
        self.assertEqual(caught.exception.kind, "usage")
        for text in ("unreadable.txt", "permissions", ".runthereignore"):
            self.assertIn(text, str(caught.exception))
