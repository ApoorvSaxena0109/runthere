import unittest

from runthere import report


class UploadReportTests(unittest.TestCase):
    def test_nested_upload_lists_are_capped_independently(self):
        ignored = [f"skip{i}/" for i in range(report.LIST_CAP + 3)]
        links = [f"link{i}" for i in range(report.LIST_CAP + 1)]
        out = report.Outcome("run")
        out.data["project"] = report.upload_facts("project", 1, ignored, links)
        reply = out.envelope(0)
        project = reply["data"]["project"]
        for key, entries in (("left_out", ignored), ("skipped", links)):
            self.assertEqual(project[key], entries[:report.LIST_CAP])
            self.assertEqual(project[key + "_total"], len(entries))
        self.assertEqual(reply["skipped"], [])
