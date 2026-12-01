# -*- coding: utf-8 -*-
"""凭证存取：掩码、格式校验、DPAPI 往返、环境变量优先级。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zhiyu_finance import credentials

TOKEN = "sk-" + "a1b2c3d4" * 5   # 43 chars, shaped like the real thing


class MaskTest(unittest.TestCase):
    def test_keeps_both_ends(self):
        self.assertEqual(credentials.mask("sk-abcdefghijkl"), "sk-abc…ijkl")

    def test_short_values_keep_only_two_chars_each_side(self):
        self.assertEqual(credentials.mask("abcdef"), "ab…ef")

    def test_empty_reads_as_unconfigured(self):
        self.assertEqual(credentials.mask(""), "未配置")

    def test_never_returns_the_whole_token(self):
        self.assertNotIn(TOKEN, credentials.mask(TOKEN))


class ValidTest(unittest.TestCase):
    def test_accepts_token_shape(self):
        self.assertTrue(credentials.looks_valid(TOKEN))

    def test_rejects_too_short(self):
        self.assertFalse(credentials.looks_valid("sk-abc"))

    def test_rejects_embedded_whitespace(self):
        self.assertFalse(credentials.looks_valid("sk-" + "a" * 30 + " b"))

    def test_rejects_empty_and_none(self):
        self.assertFalse(credentials.looks_valid(""))
        self.assertFalse(credentials.looks_valid(None))

    def test_rejects_non_ascii(self):
        self.assertFalse(credentials.looks_valid("sk-这是一个中文粘贴"))


class StoreTest(unittest.TestCase):
    """Redirect the state directory so the real credential file is never touched."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        for name, value in (("STATE_DIR", self.root),
                            ("TOKEN_BIN", self.root / "token.bin"),
                            ("TOKEN_CLIXML", self.root / "token.clixml")):
            patcher = mock.patch.object(credentials, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("JIN10_MCP_TOKEN", None)

    def test_roundtrip(self):
        credentials.save_token(TOKEN)
        self.assertTrue(credentials.TOKEN_BIN.is_file())
        self.assertEqual(credentials.load_token(), TOKEN)

    @unittest.skipUnless(os.name == "nt", "DPAPI 只在 Windows 上加密")
    def test_stored_file_is_not_plaintext(self):
        credentials.save_token(TOKEN)
        self.assertNotIn(TOKEN.encode("utf-8")[:16], credentials.TOKEN_BIN.read_bytes())

    def test_environment_beats_the_file(self):
        credentials.save_token(TOKEN)
        preferred = "sk-" + "9" * 40
        os.environ["JIN10_MCP_TOKEN"] = preferred
        self.assertEqual(credentials.load_token(), preferred)

    def test_blank_environment_value_falls_through_to_file(self):
        credentials.save_token(TOKEN)
        os.environ["JIN10_MCP_TOKEN"] = "   "
        self.assertEqual(credentials.load_token(), TOKEN)

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(credentials.load_token(), "")
        self.assertFalse(credentials.has_token())

    def test_blank_token_is_refused(self):
        with self.assertRaises(ValueError):
            credentials.save_token("   ")

    def test_clear_removes_the_file(self):
        credentials.save_token(TOKEN)
        self.assertTrue(credentials.clear_token())
        self.assertFalse(credentials.TOKEN_BIN.exists())
        self.assertEqual(credentials.load_token(), "")

    def test_clear_on_empty_state_is_harmless(self):
        self.assertFalse(credentials.clear_token())

    def test_status_never_contains_the_secret(self):
        credentials.save_token(TOKEN)
        info = credentials.status()
        self.assertTrue(info["configured"])
        self.assertTrue(info["valid"])
        self.assertEqual(info["masked"], credentials.mask(TOKEN))
        self.assertNotIn(TOKEN, str(info["source"]))

    def test_status_reports_unconfigured(self):
        info = credentials.status()
        self.assertFalse(info["configured"])
        self.assertEqual(info["masked"], "未配置")


if __name__ == "__main__":
    unittest.main()
