"""仅使用随机的合成令牌，不读取用户配置或生产凭据。"""
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import queue_vault as vault


SERVER = "https://queue.example.test:443"


class QueueVaultTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "测试工作台"
        self.root.mkdir()
        self.token = secrets.token_urlsafe(36)

    def test_reject_invalid_input_without_echoing_it(self):
        for bad in (None, b"bytes", "", self.token + " ", "\n", "无效", "x" * 4097):
            with self.assertRaises(ValueError) as error:
                vault.protect(self.root, SERVER, bad)
            self.assertNotIn(self.token, str(error.exception))
        for blob in (None, self.token, b"", b"x" * 65537):
            with self.assertRaises(ValueError) as error:
                vault.reveal(self.root, SERVER, blob)
            self.assertNotIn(self.token, str(error.exception))

    def test_no_plaintext_fallback(self):
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(vault.available())
            with self.assertRaisesRegex(ValueError, "Windows"):
                vault.protect(self.root, SERVER, self.token)
            with self.assertRaisesRegex(ValueError, "Windows"):
                vault.reveal(self.root, SERVER, b"\x01\0\0\0x")
        with patch.object(sys, "platform", "win32"), patch.object(vault, "_functions", side_effect=OSError):
            self.assertFalse(vault.available())
            with self.assertRaisesRegex(ValueError, "Windows"):
                vault.protect(self.root, SERVER, self.token)

    @unittest.skipUnless(sys.platform == "win32", "DPAPI 仅在 Windows 上可用")
    def test_windows_round_trip_across_processes(self):
        self.assertTrue(vault.available())
        token = self.token.ljust(4096, "~")
        blob = vault.protect(self.root, SERVER, token)
        self.assertIsInstance(blob, bytes)
        self.assertNotIn(self.token.encode(), blob)
        # 另一个同用户的调度进程能够解密；不将令牌放入命令行或日志里。
        script = """
from pathlib import Path
import sys, queue_vault
value = queue_vault.reveal(Path(sys.argv[1]), sys.argv[2], sys.stdin.buffer.read())
sys.stdout.buffer.write(value.encode())
"""
        child = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(self.root), SERVER],
                               cwd=HERE, input=blob, capture_output=True, timeout=15)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(child.stdout == token.encode())
        self.assertFalse(list(self.root.iterdir()))

    @unittest.skipUnless(sys.platform == "win32", "DPAPI 仅在 Windows 上可用")
    def test_windows_wrong_scope_and_damaged_blob_are_rejected(self):
        blob = vault.protect(self.root, SERVER, self.token)
        other = self.root.parent / "另一个工作台"
        other.mkdir()
        for root, server, data in (
            (other, SERVER, blob),
            (self.root, "https://other.example.test:443", blob),
            (self.root, "https://queue.example.test:444", blob),
            (self.root, "http://queue.example.test:443", blob),
            (self.root, SERVER, blob[:-1] + bytes([blob[-1] ^ 1])),
            (self.root, SERVER, blob + b"trailing"),
            (self.root, SERVER, blob[:8]),
            (self.root, SERVER, self.token.encode()),
        ):
            with self.assertRaises(ValueError) as error:
                vault.reveal(root, server, data)
            for private in (self.token, server, str(root)):
                self.assertNotIn(private, str(error.exception))
