import io
import unittest
from types import SimpleNamespace

from core import rpc


def request(raw, length=None):
    headers = {"Content-Length": str(len(raw)) if length is None else length}
    return SimpleNamespace(headers=headers, rfile=io.BytesIO(raw))


class LocalApiTests(unittest.TestCase):
    def test_accepts_unicode_including_valid_pairs(self):
        body = '{"name":"Билли \\ud83d\\udcaa", "seconds":2.5}'.encode()
        self.assertEqual(rpc.read_json_body(request(body)), {"name":"Билли 💪", "seconds":2.5})
        self.assertEqual(rpc.read_json_body(request(b"")), {})

    def test_malformed_header_is_unauthorized_not_an_exception(self):
        self.assertTrue(rpc.auth_ok("Bearer local", "local"))
        for header in (None, "", "Bearer", "Bearer локальный", "Bearer lócál"):
            self.assertFalse(rpc.auth_ok(header, "local"))
        self.assertFalse(rpc.auth_ok("Bearer local", "локальный"))

    def test_bad_lengths_do_not_read_the_body_and_short_reads_are_not_applied(self):
        for length in ("", "-1", "+2", "1_0", "999", "２", "not a number"):
            with self.subTest(length=length):
                req = request(b"{}", length)
                with self.assertRaises(ValueError):
                    rpc.read_json_body(req, max_bytes=8)
                self.assertEqual(req.rfile.tell(), 0)
        with self.assertRaisesRegex(ValueError, "неполный"):
            rpc.read_json_body(request(b"{}", "3"))

    def test_rejects_data_that_cannot_round_trip_through_profile_and_ui(self):
        for value in (b"NaN", b"-Infinity", b"1e5000", b'"\xff"', br'"\ud800"', br'"\uDC00"',
                      b"[" * 2000 + b"]" * 2000):
            with self.subTest(value=value[:32]), self.assertRaisesRegex(ValueError, "Некорректный JSON"):
                rpc.read_json_body(request(b'{"item":' + value + b"}"))
        with self.assertRaisesRegex(ValueError, "JSON-объект"):
            rpc.read_json_body(request(b"[]"))
