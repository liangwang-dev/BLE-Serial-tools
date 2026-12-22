from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path


class SettingsStore:
    """程序目录下的一个小 JSON 文件，保存需要跨次启动记住的设置。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._data = self._load()

    @property
    def path(self) -> Path:
        return self._path

    def get(self, key: str, default=None):
        value = self._data.get(key)
        return default if value is None else value

    def set(self, key: str, value) -> bool:
        """更新一项设置并立即写盘，返回是否保存成功。"""
        self._data[key] = value
        return self._save()

    def _load(self) -> dict:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 文件不存在或内容损坏时从空设置开始，下次保存会把它覆盖掉
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self) -> bool:
        # 先写临时文件再替换，避免写到一半时程序退出留下残缺的文件
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp_name = tempfile.mkstemp(dir=self._path.parent, prefix=self._path.name, suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(self._data, stream, ensure_ascii=False, indent=2)
                os.replace(temp_name, self._path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temp_name)
                raise
        except OSError:
            return False
        return True
