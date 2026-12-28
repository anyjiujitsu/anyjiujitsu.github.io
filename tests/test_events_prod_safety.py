"""PROD-specific cutover guards; no external calls or file mutations."""
import contextlib
import io
import os
import sys
import unittest
from unittest.mock import patch
from events_intake import inspect_inbox as reader, publish_inbox, retire_inbox

class ProdCutover(unittest.TestCase):
    def test_empty_new_ledger_is_prod(self):
        self.assertEqual(publish_inbox.empty_ledger(), {"schema":1,"environment":"prod","entries":{}})

    def test_prod_publish_requires_enablement_and_retention(self):
        for flag, options in [("", ["--retention"]), ("false", ["--retention"]), ("true", [])]:
            with self.subTest(flag=flag, options=options), patch.dict(os.environ, {
                "GITHUB_REPOSITORY":reader.REPO, "GITHUB_REF":"refs/heads/main",
                "GITHUB_EVENT_NAME":"workflow_dispatch","PROD_PUBLISH_ENABLED":flag}, clear=True), \
                patch.object(sys, "argv", ["publisher", "--mode", "publish", "--output", "/tmp/prod-not-written.json", *options]), \
                patch.object(reader, "r2_client", side_effect=AssertionError("Must not access storage")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                publish_inbox.main()
            self.assertEqual(error.exception.code, 2)

    def test_prod_archive_requires_enablement(self):
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY":reader.REPO,"GITHUB_REF":"refs/heads/main",
            "GITHUB_EVENT_NAME":"workflow_dispatch","PROD_PUBLISH_ENABLED":"false"}, clear=True), \
            patch.object(sys,"argv",["retire","--manifest","/nonexistent","--report","/nonexistent"]), \
            contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            retire_inbox.main()
        self.assertEqual(error.exception.code,2)

    def test_wrong_repository_rejected(self):
        with patch.dict(os.environ,{
            "GITHUB_REPOSITORY":"anyjiujitsu/anyjiujitsudev.github.io","GITHUB_REF":"refs/heads/main",
            "GITHUB_EVENT_NAME":"workflow_dispatch","PROD_PUBLISH_ENABLED":"true"}, clear=True), \
            patch.object(sys,"argv",["publisher","--mode","publish","--retention","--output","/tmp/prod-not-written.json"]), \
            contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            publish_inbox.main()
        self.assertEqual(error.exception.code,2)

if __name__=="__main__":
    unittest.main()
