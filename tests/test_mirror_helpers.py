import os
import sys
import types
import unittest
from pathlib import Path

# Provide minimal env vars so Memo/main.py can be imported in unit tests
os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_hash")
os.environ.setdefault("BOT_TOKEN", "123:TEST")
os.environ.setdefault("DB_CHANNEL_ID", "-1001234567890")

# Stub optional runtime deps if not installed in a bare test environment
if "telethon" not in sys.modules:
    telethon_mod = types.ModuleType("telethon")

    class _DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        def on(self, *args, **kwargs):
            def deco(fn):
                return fn
            return deco

    class _DummyEvents:
        class StopPropagation(Exception):
            pass

        @staticmethod
        def NewMessage(*args, **kwargs):
            return None

        @staticmethod
        def CallbackQuery(*args, **kwargs):
            return None

    telethon_mod.TelegramClient = _DummyClient
    telethon_mod.events = _DummyEvents
    telethon_mod.Button = types.SimpleNamespace()
    telethon_mod.functions = types.SimpleNamespace()
    telethon_mod.types = types.SimpleNamespace(
        MessageEntityTextUrl=type("MessageEntityTextUrl", (), {}),
        DocumentAttributeFilename=type("DocumentAttributeFilename", (), {}),
        DocumentAttributeVideo=type("DocumentAttributeVideo", (), {}),
    )
    sys.modules["telethon"] = telethon_mod

    errors_mod = types.ModuleType("telethon.errors")
    errors_mod.FloodWaitError = type("FloodWaitError", (Exception,), {"seconds": 5})
    sys.modules["telethon.errors"] = errors_mod

    net_mod = types.ModuleType("telethon.network")
    net_mod.ConnectionTcpIntermediate = object
    sys.modules["telethon.network"] = net_mod

if "aiohttp" not in sys.modules:
    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.web = types.SimpleNamespace()
    aiohttp_mod.ClientError = Exception
    aiohttp_mod.ClientPayloadError = Exception
    sys.modules["aiohttp"] = aiohttp_mod

if "aiofiles" not in sys.modules:
    sys.modules["aiofiles"] = types.ModuleType("aiofiles")

import atexit
import shutil
import tempfile

_ORIG_CWD = os.getcwd()
_TMP_TEST_DIR = tempfile.mkdtemp(prefix="memo_test_")
os.chdir(_TMP_TEST_DIR)
atexit.register(lambda: (os.chdir(_ORIG_CWD), shutil.rmtree(_TMP_TEST_DIR, ignore_errors=True)))

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as memo_main  # noqa: E402


class MemoMirrorHelperTests(unittest.TestCase):
    SAMPLE_URL = (
        "https://luvu2.acerpaserjhddnd.com/Downloads/movie/"
        "Avengers%20Doomsday%202026/Full%20HD%20Movie/Avengers%20Doomsday%202026.mp4"
    )

    def test_clean_mirror_url_unwraps_telethon_markdown_link(self):
        wrapped = f"[{self.SAMPLE_URL}]({self.SAMPLE_URL})"
        self.assertEqual(memo_main.clean_mirror_url(wrapped), self.SAMPLE_URL)

    def test_clean_mirror_url_encodes_spaces_without_double_encoding(self):
        raw = "https://example.com/My Movies/Avengers Doomsday 2026.mp4"
        self.assertEqual(
            memo_main.clean_mirror_url(raw),
            "https://example.com/My%20Movies/Avengers%20Doomsday%202026.mp4",
        )
        # Already-encoded %20 must not become %2520
        self.assertEqual(memo_main.clean_mirror_url(self.SAMPLE_URL), self.SAMPLE_URL)

    def test_parse_mirror_text_exact_user_command(self):
        cmd = f"/mirror {self.SAMPLE_URL} AvengersDoomsday.mp4"
        parsed = memo_main.parse_mirror_text(cmd)
        self.assertEqual(parsed, [(self.SAMPLE_URL, "AvengersDoomsday.mp4")])

    def test_parse_mirror_text_markdown_wrapped_command(self):
        cmd = f"/mirror [{self.SAMPLE_URL}]({self.SAMPLE_URL}) AvengersDoomsday.mp4"
        parsed = memo_main.parse_mirror_text(cmd)
        self.assertEqual(parsed, [(self.SAMPLE_URL, "AvengersDoomsday.mp4")])

    def test_parse_mirror_text_single_url_without_filename_and_with_spaces_in_name(self):
        self.assertEqual(
            memo_main.parse_mirror_text(f"/mirror {self.SAMPLE_URL}"),
            [(self.SAMPLE_URL, None)],
        )
        self.assertEqual(
            memo_main.infer_filename_from_url(self.SAMPLE_URL),
            "Avengers Doomsday 2026.mp4",
        )
        self.assertEqual(
            memo_main.parse_mirror_text(f"/mirror {self.SAMPLE_URL} Avengers Doomsday 2026"),
            [(self.SAMPLE_URL, "Avengers Doomsday 2026.mp4")],
        )

    def test_parse_mirror_text_multiple_urls(self):
        cmd = (
            "/mirror\n"
            "https://host.test/a.mp4 Movie One.mp4\n"
            "https://host.test/b.mkv Movie Two.mkv"
        )
        self.assertEqual(
            memo_main.parse_mirror_text(cmd),
            [
                ("https://host.test/a.mp4", "Movie One.mp4"),
                ("https://host.test/b.mkv", "Movie Two.mkv"),
            ],
        )

    def test_parse_mirror_command_with_ref_flag(self):
        cmd = f"/mirror {self.SAMPLE_URL} AvengersDoomsday.mp4 ref=https://scenepacks.com/"
        tasks, headers = memo_main.parse_mirror_command(cmd)
        self.assertEqual(tasks, [(self.SAMPLE_URL, "AvengersDoomsday.mp4")])
        self.assertEqual(headers.get("Referer"), "https://scenepacks.com/")

    def test_parse_mirror_command_with_pasted_curl(self):
        cmd = (
            "/mirror !curl -L -f \\\n"
            '  -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" \\\n'
            '  -H "Referer: https://scenepacks.com/" \\\n'
            '  -o "/content/drive/MyDrive/EditClips/DoomsDayNew.mp4" \\\n'
            f'  "{self.SAMPLE_URL}"'
        )
        tasks, headers = memo_main.parse_mirror_command(cmd)
        self.assertEqual(tasks, [(self.SAMPLE_URL, "DoomsDayNew.mp4")])
        self.assertEqual(headers.get("Referer"), "https://scenepacks.com/")
        self.assertIn("Chrome/131.0.0.0", headers.get("User-Agent", ""))

    def test_doodstream_removed_from_memo_main(self):
        source_text = (REPO_ROOT / "main.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("dood_key", source_text)
        self.assertNotIn("doodstream", source_text)
        self.assertNotIn("fix_dood_link", source_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
