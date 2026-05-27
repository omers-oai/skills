import unittest

from emulator_qa_logcat_input import ViewerInput, handle_input_route


class FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    async def drain(self) -> None:
        pass

    def body(self) -> bytes:
        return b"".join(self.chunks).split(b"\r\n\r\n", 1)[1]

    def status(self) -> bytes:
        return b" ".join(b"".join(self.chunks).split(b"\r\n", 1)[0].split()[1:3])


class TouchInputRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_touch_route_sends_motion_event(self) -> None:
        calls: list[list[str]] = []

        async def run_adb(command: list[str]) -> tuple[int, str]:
            calls.append(command)
            return 0, ""

        writer = FakeWriter()
        handled = await handle_input_route(
            writer,
            ViewerInput(run_adb),
            "/touch",
            {"action": ["move"], "x": ["12.9"], "y": ["45.1"]},
        )

        self.assertTrue(handled)
        self.assertEqual(b"200 OK", writer.status())
        self.assertEqual(b"ok", writer.body())
        self.assertEqual(
            [["shell", "input", "touchscreen", "motionevent", "MOVE", "12", "45"]],
            calls,
        )

    async def test_touch_route_rejects_bad_action(self) -> None:
        calls: list[list[str]] = []

        async def run_adb(command: list[str]) -> tuple[int, str]:
            calls.append(command)
            return 0, ""

        writer = FakeWriter()
        handled = await handle_input_route(
            writer,
            ViewerInput(run_adb),
            "/touch",
            {"action": ["pinch"], "x": ["12"], "y": ["45"]},
        )

        self.assertTrue(handled)
        self.assertEqual(b"400 Bad", writer.status())
        self.assertEqual(b"bad touch action", writer.body())
        self.assertEqual([], calls)

    async def test_touch_route_rejects_cancel_action(self) -> None:
        calls: list[list[str]] = []

        async def run_adb(command: list[str]) -> tuple[int, str]:
            calls.append(command)
            return 0, ""

        writer = FakeWriter()
        handled = await handle_input_route(
            writer,
            ViewerInput(run_adb),
            "/touch",
            {"action": ["cancel"], "x": ["12"], "y": ["45"]},
        )

        self.assertTrue(handled)
        self.assertEqual(b"400 Bad", writer.status())
        self.assertEqual(b"bad touch action", writer.body())
        self.assertEqual([], calls)


if __name__ == "__main__":
    unittest.main()
