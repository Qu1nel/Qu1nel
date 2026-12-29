"""Network-free regression tests for transient failures in the profile cards."""

from contextlib import redirect_stdout
from datetime import date
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

import activity_sources as sources
import update_activity


def http_error(code, headers=None):
    return HTTPError("https://example.invalid/", code, "test", headers or {}, None)


class NetworkTests(unittest.TestCase):
    @patch.object(sources.time, "sleep")
    @patch.object(sources, "urlopen")
    def test_transient_error_retries(self, urlopen, sleep):
        response = MagicMock(status=200)
        response.read.return_value = b"ok"
        response.__enter__.return_value = response
        urlopen.side_effect = [http_error(503), URLError("offline"), response]
        self.assertEqual(sources.request("https://example.invalid/"), "ok")
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [3, 10])

    @patch.object(sources.time, "sleep")
    @patch.object(sources, "urlopen")
    def test_rate_limit_does_not_spin(self, urlopen, sleep):
        error = http_error(403, {"X-RateLimit-Remaining": "0"})
        urlopen.side_effect = error
        with self.assertRaises(HTTPError):
            sources.request("https://example.invalid/")
        urlopen.assert_called_once()
        sleep.assert_not_called()
        self.assertEqual(sources.error_detail(error), "HTTP 403, X-RateLimit-Remaining=0")

    def test_retry_after(self):
        self.assertEqual(sources.retry_delay(http_error(429, {"Retry-After": "15"}), 3), 15)
        self.assertIsNone(sources.retry_delay(http_error(429, {"Retry-After": "120"}), 3))
        self.assertIsNone(sources.retry_delay(http_error(404), 3))

    @patch.object(sources.time, "sleep")
    @patch.object(sources, "urlopen")
    def test_wakatime_pending_then_ready(self, urlopen, sleep):
        pending = MagicMock(status=202)
        pending.__enter__.return_value = pending
        stale = MagicMock(status=200)
        stale.__enter__.return_value = stale
        stale.read.return_value = json.dumps({"data": {"range": "all_time", "is_up_to_date": False}}).encode()
        ready = MagicMock(status=200)
        ready.__enter__.return_value = ready
        ready.read.return_value = json.dumps({"data": {
            "range": "all_time", "is_up_to_date": True, "human_readable_range": "since May",
            "languages": [{"name": "Python", "hours": 1, "minutes": 5}],
        }}).encode()
        urlopen.side_effect = [pending, stale, ready]
        self.assertEqual(sources.wakatime(), ("since May", [("Python", 65)]))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5, 15])

    @patch.object(sources.time, "sleep")
    @patch.object(sources, "request", side_effect=sources.WakaTimePending())
    def test_wakatime_still_pending_is_not_published(self, request, sleep):
        with self.assertRaises(sources.WakaTimePending):
            sources.wakatime()
        self.assertEqual(request.call_count, 4)
        self.assertEqual(sleep.call_count, 3)

    @patch.object(sources, "euler_git_paths")
    @patch.object(sources, "request")
    def test_euler_rest_or_git_same_result(self, request, git_paths):
        paths = {
            "Solutions/Problem001/README.md", "Solutions/Problem001/python/solution_1.py",
            "Solutions/Problem001/go/solution_1.go", "Solutions/Problem002/solution_2.py",
            "Solutions/Problem003/README.md", "Solutions/Problem003/solution_3.py",
        }
        request.return_value = json.dumps({"truncated": False, "tree": [
            {"path": path, "type": "blob"} for path in paths
        ]})
        self.assertEqual(sources.euler(), [1, 3])
        git_paths.assert_not_called()
        request.side_effect = http_error(403)
        git_paths.return_value = paths
        self.assertEqual(sources.euler(), [1, 3])
        git_paths.assert_called_once()


class RefreshTests(unittest.TestCase):
    def test_failure_retains_both_themes_and_other_sources_refresh(self):
        checked = date(2026, 12, 29)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for theme in update_activity.PALETTES:
                (output / f"euler-{theme}.svg").write_text("old card")
            with patch.multiple(sources,
                wakatime=MagicMock(return_value=("since May", [("Python", 65)])),
                github=MagicMock(return_value=(date(2026, 12, 28), [1] * 12, 12)),
                leetcode=MagicMock(return_value=(3, 1, 1, 1)),
                codewars=MagicMock(return_value=("8 kyu", 1, 1)),
                euler=MagicMock(side_effect=subprocess.CalledProcessError(128, ["git"])),
                pypi=MagicMock(return_value=("1.0", checked, 1, [(checked, 1)])),
            ), redirect_stdout(StringIO()) as log:
                self.assertEqual(update_activity.refresh(output, checked), 5)
            self.assertIn("Git exited with status 128", log.getvalue())
            for theme in update_activity.PALETTES:
                self.assertEqual((output / f"euler-{theme}.svg").read_text(), "old card")
                self.assertIn("Checked 29 Dec 2026", (output / f"github-{theme}.svg").read_text())


if __name__ == "__main__":
    unittest.main()
