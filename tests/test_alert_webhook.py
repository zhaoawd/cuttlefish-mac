import json
import unittest
from unittest.mock import MagicMock, patch

from shared.alert_webhook import deliver, is_loopback_host


class AlertWebhookTests(unittest.TestCase):
    def test_loopback_host_handles_localhost_ip_and_public_host(self):
        self.assertTrue(is_loopback_host("localhost"))
        self.assertTrue(is_loopback_host("LOCALHOST"))
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("example.com"))
        self.assertFalse(is_loopback_host("10.0.0.1"))

    def test_non_loopback_http_rejected_cleanly(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            deliver("http://alerts.example.com/hook", {"unit": "cf-node-report"}, retry_delay=0)

    def test_localhost_http_retries_transient_503_and_succeeds(self):
        statuses = [503, 204]
        seen = []

        class FakeConnection:
            def __init__(self, host, port, timeout=None):
                self.host = host
                self.port = port

            def request(self, method, path, body, headers):
                seen.append((self.host, self.port, method, path, json.loads(body)))

            def getresponse(self):
                resp = MagicMock()
                resp.status = statuses.pop(0)
                return resp

            def close(self):
                pass

        with patch("shared.alert_webhook.http.client.HTTPConnection", FakeConnection):
            deliver("http://localhost:8080/hook?source=qa", {"unit": "cf-node-report"}, retry_delay=0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[-1], ("localhost", 8080, "POST", "/hook?source=qa", {"unit": "cf-node-report"}))
