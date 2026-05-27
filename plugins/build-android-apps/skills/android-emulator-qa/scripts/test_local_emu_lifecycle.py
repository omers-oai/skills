#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_emu


class LocalViewerLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_session_publishes_metadata_and_cleans_viewer_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wrapper = self._write_wrapper(root)
            session_file = root / "session.json"
            events: list[str] = []
            logcat_task = asyncio.create_task(self._wait_until_cancelled(events))
            await asyncio.sleep(0)
            server = object()

            async def start_viewer(args, serial, adb_wrapper, screen_size):
                self.assertEqual(args.adb_path, "/fake/adb")
                self.assertEqual(args.session_file, str(session_file))
                self.assertEqual(serial, "emulator-5554")
                self.assertEqual(adb_wrapper, wrapper)
                self.assertEqual(screen_size, (720, 1280))
                return server, logcat_task, "http://127.0.0.1:12345"

            async def close_server(closed_server):
                self.assertIs(closed_server, server)
                events.append("server")

            with (
                mock.patch.object(local_emu, "_adb_wrapper", return_value=wrapper) as adb_wrapper,
                mock.patch.object(local_emu, "_start_viewer", side_effect=start_viewer),
                mock.patch.object(
                    local_emu, "close_logcat_viewer_server", side_effect=close_server
                ),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                async with local_emu._local_viewer_session(
                    argparse.Namespace(adb_path="/fake/adb", session_file=str(session_file)),
                    backend="local",
                    avd="test_avd",
                    serial="emulator-5554",
                    screen_size=(720, 1280),
                ) as active_wrapper:
                    self.assertEqual(active_wrapper, wrapper)
                    self.assertTrue(wrapper.parent.exists())

            adb_wrapper.assert_called_once_with("/fake/adb", "emulator-5554")
            self.assertEqual(events, ["task", "server"])
            self.assertFalse(wrapper.parent.exists())
            self.assertIn("ANDROID_VIEWER_URL=http://127.0.0.1:12345", stdout.getvalue())
            self.assertEqual(
                json.loads(session_file.read_text(encoding="utf-8")),
                {
                    "backend": "local",
                    "avd": "test_avd",
                    "serial": "emulator-5554",
                    "viewer_url": "http://127.0.0.1:12345",
                    "pid": local_emu.os.getpid(),
                    "ready": True,
                },
            )

    async def test_session_cleans_wrapper_when_viewer_start_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = self._write_wrapper(Path(tmp))

            async def start_viewer(args, serial, adb_wrapper, screen_size):
                self.assertEqual(args.adb_path, "/fake/adb")
                self.assertEqual(args.session_file, None)
                self.assertEqual(serial, "emulator-5554")
                self.assertEqual(adb_wrapper, wrapper)
                self.assertEqual(screen_size, (720, 1280))
                raise RuntimeError("viewer failed")

            with (
                mock.patch.object(local_emu, "_adb_wrapper", return_value=wrapper),
                mock.patch.object(local_emu, "_start_viewer", side_effect=start_viewer),
                mock.patch.object(local_emu, "close_logcat_viewer_server") as close_server,
            ):
                with self.assertRaisesRegex(RuntimeError, "viewer failed"):
                    async with local_emu._local_viewer_session(
                        argparse.Namespace(adb_path="/fake/adb", session_file=None),
                        backend="connect",
                        serial="emulator-5554",
                        screen_size=(720, 1280),
                    ):
                        self.fail("context should not enter")

            close_server.assert_not_called()
            self.assertFalse(wrapper.parent.exists())

    async def _wait_until_cancelled(self, events: list[str]) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("task")
            raise

    def _write_wrapper(self, root: Path) -> Path:
        wrapper_dir = root / "wrapper"
        wrapper_dir.mkdir()
        wrapper = wrapper_dir / "adb"
        wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
        return wrapper


if __name__ == "__main__":
    unittest.main()
