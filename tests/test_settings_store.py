from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.settings_store import SettingsStore


class SettingsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"

    def read_json(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_missing_file_starts_empty(self) -> None:
        store = SettingsStore(self.path)
        self.assertEqual(store.get("network"), None)
        self.assertEqual(store.get("network", {"a": 1}), {"a": 1})

    def test_saved_values_survive_a_restart(self) -> None:
        self.assertTrue(SettingsStore(self.path).set("addresses", ["192.168.1.8", "设备.本地"]))
        self.assertEqual(self.read_json(), {"addresses": ["192.168.1.8", "设备.本地"]})
        reopened = SettingsStore(self.path)
        self.assertEqual(reopened.get("addresses"), ["192.168.1.8", "设备.本地"])
        reopened.set("port", 9000)
        reopened.set("addresses", ["10.0.0.9"])
        self.assertEqual(SettingsStore(self.path).get("addresses"), ["10.0.0.9"])
        self.assertEqual(SettingsStore(self.path).get("port"), 9000)

    def test_corrupt_or_foreign_content_is_ignored(self) -> None:
        for content in ("{not json", "[1, 2, 3]", "", "null"):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                store = SettingsStore(self.path)
                self.assertEqual(store.get("network"), None)
                # 下次保存会把它覆盖成正常的文件
                store.set("network", 1)
                self.assertEqual(self.read_json(), {"network": 1})

    def test_unwritable_location_reports_failure(self) -> None:
        blocker = self.path.parent / "blocker"
        blocker.write_text("", encoding="utf-8")
        store = SettingsStore(blocker / "settings.json")  # 父级是个文件，建不出目录
        self.assertFalse(store.set("network", 1))
        self.assertEqual(store.get("network"), 1)  # 本次运行期间仍然记得，只是没有写盘

    def test_failed_save_leaves_previous_file_intact(self) -> None:
        store = SettingsStore(self.path)
        store.set("first", 1)
        with patch("app.core.settings_store.os.replace", side_effect=OSError("disk full")):
            self.assertFalse(store.set("second", 2))
        self.assertEqual(self.read_json(), {"first": 1})
        self.assertEqual([path.name for path in self.path.parent.iterdir()], ["settings.json"])  # 没有残留的临时文件


if __name__ == "__main__":
    unittest.main()
