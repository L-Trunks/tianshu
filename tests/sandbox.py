import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4


class Sandbox(unittest.TestCase):
    """One disposable identity per case. Keep its files available for inspection."""

    def setUp(self):
        super().setUp()
        parent = Path(os.environ.get("TIANSHU_TEST_DIR", "test-runs")).resolve()
        case = parent / uuid4().hex
        self.home, self.root, self.data, self.trash = (
            case / name for name in ("home", "workspace", "data", "trash")
        )
        for folder in (self.home, self.root, self.data, self.trash):
            folder.mkdir(parents=True)
        env = {
            k: os.environ[k]
            for k in ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC")
            if k in os.environ
        }
        env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            APPDATA=str(self.home / "Roaming"),
            LOCALAPPDATA=str(self.home / "Local"),
            TMP=str(case),
            TEMP=str(case),
            TMPDIR=str(case),
            TIANSHU_ROOT=str(self.root),
            TIANSHU_DATA_DIR=str(self.data),
            TIANSHU_TRASH_DIR=str(self.trash),
            TIANSHU_TEST_DIR=str(parent),
            NO_PROXY="*",
        )
        isolate = patch.dict(os.environ, env, clear=True)
        isolate.start()
        self.addCleanup(isolate.stop)
        self.assertEqual(Path.home(), self.home)
