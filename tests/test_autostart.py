"""开机自启动模块确定性测试：状态识别、注册表读写、命令生成。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.web import autostart


class FakeKey:
    """模拟注册表键值：读写共用同一份数据，便于验证写入后的状态回读。"""

    def __init__(self, value=None):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _query(key):
    if key.value is None:
        raise FileNotFoundError("value not registered")
    return key.value


def _set(key, value):
    key.value = value


def _delete(key):
    key.value = None


class TestAutoStart(unittest.TestCase):
    def test_status_reports_unsupported_without_registry_access(self):
        with patch.object(autostart, "supported", return_value=False), \
             patch.object(autostart, "_open_key", side_effect=AssertionError("should not open")):
            self.assertEqual(autostart.status(), {"supported": False, "enabled": False})

    def test_status_is_false_when_no_value_registered(self):
        with patch.object(autostart, "supported", return_value=True), \
             patch.object(autostart, "_open_key", return_value=FakeKey()), \
             patch.object(autostart, "_query_value", side_effect=FileNotFoundError):
            self.assertFalse(autostart.is_enabled())

    def test_status_recognizes_only_our_service_command(self):
        key = FakeKey()
        with patch.object(autostart, "supported", return_value=True), \
             patch.object(autostart, "_open_key", return_value=key):
            with patch.object(autostart, "_query_value", return_value="wscript.exe other.vbs"):
                self.assertFalse(autostart.is_enabled())
            with patch.object(autostart, "_query_value",
                              return_value='"pythonw.exe" "D:\\Project\\NewsHOT\\run_app.py" --service'):
                self.assertTrue(autostart.is_enabled())

    def test_set_enabled_writes_command(self):
        key = FakeKey()
        command = '"pythonw.exe" "D:\\Project\\NewsHOT\\run_app.py" --service'
        with patch.object(autostart, "supported", return_value=True), \
             patch.object(autostart, "_open_key", return_value=key), \
             patch.object(autostart, "build_command", return_value=command), \
             patch.object(autostart, "_query_value", side_effect=_query), \
             patch.object(autostart, "_set_value", side_effect=_set) as write, \
             patch.object(autostart, "_delete_value", side_effect=_delete) as delete:
            result = autostart.set_enabled(True)
        write.assert_called_once_with(key, command)
        delete.assert_not_called()
        self.assertEqual(key.value, command)
        self.assertTrue(result["enabled"])

    def test_set_enabled_deletes_existing_command(self):
        command = '"pythonw.exe" "D:\\Project\\NewsHOT\\run_app.py" --service'
        key = FakeKey(command)
        with patch.object(autostart, "supported", return_value=True), \
             patch.object(autostart, "_open_key", return_value=key), \
             patch.object(autostart, "_query_value", side_effect=_query), \
             patch.object(autostart, "_set_value", side_effect=_set) as write, \
             patch.object(autostart, "_delete_value", side_effect=_delete) as delete:
            result = autostart.set_enabled(False)
        delete.assert_called_once_with(key)
        write.assert_not_called()
        self.assertIsNone(key.value)
        self.assertFalse(result["enabled"])

    def test_set_enabled_rejects_unsupported_platform(self):
        with patch.object(autostart, "supported", return_value=False):
            with self.assertRaises(RuntimeError):
                autostart.set_enabled(True)

    def test_build_command_uses_pythonw_and_service_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            interpreter = Path(tmp) / "python.exe"
            interpreter.write_text("", encoding="utf-8")
            (Path(tmp) / "pythonw.exe").write_text("", encoding="utf-8")
            with patch.object(autostart.sys, "executable", str(interpreter)):
                command = autostart.build_command()
        self.assertIn("pythonw.exe", command)
        self.assertIn("run_app.py", command)
        self.assertIn("--service", command)

    def test_build_command_fails_clearly_without_pythonw(self):
        with tempfile.TemporaryDirectory() as tmp:
            interpreter = Path(tmp) / "python.exe"
            interpreter.write_text("", encoding="utf-8")
            with patch.object(autostart.sys, "executable", str(interpreter)):
                with self.assertRaises(RuntimeError) as ctx:
                    autostart.build_command()
        self.assertIn("pythonw.exe", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
