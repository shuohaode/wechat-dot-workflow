"""虚构登录状态、AT-SPI 控件和心跳。无需 Linux、微信或网络。"""

import json
import sys
import unittest
from unittest.mock import Mock, patch

from handoff import frame
from linux_session import (
    atspi_access,
    choose_chat,
    connect_atspi,
    login_state,
    observe,
    online,
    poll,
    read_target,
)
from test_workflow import Desktop
from wechat_rows import Row


class TestSession(unittest.TestCase):
    def test_login_requires_main_window(self):
        self.assertEqual(login_state(), "starting")
        for buttons, state in [
            (["登录"], "signed_out"),
            ([], "scan"),
            (["刷新二维码"], "expired"),
            (["取消登录"], "confirm_phone"),
        ]:
            with self.subTest(state=state):
                self.assertEqual(login_state(login=True, buttons=buttons), state)
        self.assertEqual(login_state(main=True), "main")
        self.assertEqual(login_state(main=True, login=True), "attention")
        self.assertEqual(login_state(ambiguous=True), "attention")

    def test_receiver_health(self):
        self.assertTrue(online(True, "live", 100, 100))
        self.assertTrue(online(True, "live", 100, 160))
        for stamp in (99, 161, None):
            self.assertFalse(online(True, "live", stamp, 160))
        self.assertFalse(online(False, "live", 100, 100))
        self.assertFalse(online(True, "storage_low", 100, 100))

    def test_one_visible_chat(self):
        items = [("a", "示例群二群", True), ("b", "另一个群\n示例群", True)]
        self.assertIsNone(choose_chat(items, "示例群"))
        self.assertIsNone(choose_chat(items + [("c", "示例群", False)], "示例群"))
        items.append(("c", "示例群（２８）\n预览", True))
        self.assertEqual(choose_chat(items, "示例群"), "c")
        with self.assertRaisesRegex(ValueError, "ambiguous_chat"):
            choose_chat(items + [("d", "示例群", False)], "示例群")

    def test_separate_bus(self):
        dbus = Mock()
        get = dbus.SessionBus.return_value.call_blocking
        get.return_value = "demo-bus"
        with patch.dict(sys.modules, {"dbus": dbus}):
            self.assertIs(connect_atspi(), dbus.bus.BusConnection.return_value)
            get.assert_called_once_with(
                "org.a11y.Bus",
                "/org/a11y/bus",
                "org.a11y.Bus",
                "GetAddress",
                "",
                (),
                timeout=2,
            )
            dbus.bus.BusConnection.assert_called_once_with("demo-bus")
            get.return_value = ""
            with self.assertRaisesRegex(ValueError, "no_accessibility_bus"):
                connect_atspi()


class Window(Desktop):
    root = ("demo", "/window")

    def __init__(self):
        super().__init__()
        self.nodes = [self.title, self.messages]
        self.reads = 0

    def call_blocking(self, dest, path, interface, method, signature, args, timeout):
        if method == "GetRoleName":
            return {"/window": "frame", "/title": "text"}.get(path, "list")
        if method == "GetChildren" and path == "/window":
            return self.nodes
        if method == "Get" and path == "/row":
            self.reads += 1
        return super().call_blocking(
            dest, path, interface, method, signature, args, timeout
        )

    def snapshot(self, ok=lambda: True, features=None):
        access = atspi_access(self, visible=lambda ref: True)
        return read_target(self, self.root, "示例群", ok, access, features)


class TestObserver(unittest.TestCase):
    def test_idle_heartbeat_and_immediate_sync(self):
        now = [0.0]
        trace = []
        a, b = Row("要两个", 0, 80, "A"), Row("改成三个", 80, 80, "A")

        def wait(seconds):
            now[0] += seconds

        observe(
            lambda: [a] if now[0] < 17 else [a, b],
            lambda batch: trace.append(("save", batch.fresh)),
            lambda: trace.append(("sync", round(now[0], 2))),
            lambda: now[0] < 20,
            wait=wait,
            clock=lambda: now[0],
        )
        self.assertEqual(
            trace,
            [("save", []), ("sync", 0), ("sync", 15.95), ("save", [b]), ("sync", 17.82)],
        )

    def test_pause_or_wrong_group_stops_delivery(self):
        save, sync = Mock(), Mock()
        observe(lambda: [], save, sync, Mock(side_effect=[True, False]))
        with self.assertRaisesRegex(ValueError, "wrong_group"):
            observe(Mock(side_effect=ValueError("wrong_group")), save, sync, lambda: True)
        save.assert_not_called()
        sync.assert_not_called()

    def test_retry_preserves_resume_and_stops_on_repeated_errors(self):
        a, b = Row("要两个", 0, 80, "A"), Row("改成三个", 80, 80, "A")
        save, sync = Mock(), Mock()
        read = Mock(side_effect=[ValueError("stale_row"), [a, b], [a, b]])
        observe(
            read,
            save,
            sync,
            Mock(side_effect=[True, True, True, False]),
            previous=[a],
            wait=lambda _: None,
        )
        batch = save.call_args.args[0]
        self.assertTrue(batch.uncertain)
        self.assertEqual(batch.fresh, [b])
        sync.assert_called_once()
        read = Mock(side_effect=ValueError("stale_row"))
        with self.assertRaisesRegex(ValueError, "stale_row"):
            observe(read, save, sync, lambda: True, wait=lambda _: None)
        self.assertEqual(read.call_count, 4)
        sync.assert_called_once()

    def test_reject_before_reading_rows(self):
        ui = Window()
        with self.assertRaisesRegex(ValueError, "wrong_window"):
            ui.snapshot(ok=lambda: False)
        ui.names["/title"] = "示例群二群"
        with self.assertRaisesRegex(ValueError, "ambiguous_controls"):
            ui.snapshot()
        self.assertEqual(ui.reads, 0)

    def test_new_controls_during_read(self):
        ui = Window()

        def replace(ref, box):
            ui.nodes[1] = ("demo", "/replacement")
            ui.names["/replacement"] = "消息列表"
            return "A", ""

        with self.assertRaisesRegex(ValueError, "controls_changed"):
            ui.snapshot(features=replace)

    def test_switch_between_samples(self):
        ui = Window()

        def switch(seconds):
            self.assertEqual(seconds, 0.42)
            ui.names["/title"] = "另一个群"

        with self.assertRaisesRegex(ValueError, "ambiguous_controls"):
            poll([], ui.snapshot, wait=switch)
        self.assertEqual(ui.reads, 1)

    def test_baseline_stability_and_resume(self):
        a = Row("要两个", 0, 80, "A")
        b = Row("改成三个", 80, 80, "A")
        read = Mock(return_value=[a])
        base = poll(None, read)
        self.assertEqual(base.fresh, [])
        self.assertEqual(poll(base.view, read).fresh, [])
        self.assertEqual(read.call_count, 2)
        read.side_effect = [[a, b], [b]]
        with self.assertRaisesRegex(ValueError, "screen_changing"):
            poll(base.view, read, wait=lambda _: None)
        self.assertEqual(base.view, [a])
        for resume in (False, True):
            batch = poll(base.view, lambda: [a, b], resume=resume, wait=lambda _: None)
            self.assertEqual(batch.fresh, [b])
            self.assertFalse(batch.gap)
            line = frame(batch.fresh[0], "demo", 1, 100, batch.uncertain)
            self.assertEqual(json.loads(line)["row"]["doubt"], resume)

    def test_gap_on_restart_and_during_live_polling(self):
        old = [Row("要两个", 0, 80, "A")]
        new = [Row("换个口味", 0, 80, "B")]
        live = poll(old, lambda: new, wait=lambda _: None)
        self.assertTrue(live.gap and live.uncertain)
        self.assertEqual(live.fresh, new)
        restart = poll(old, lambda: new, resume=True, wait=lambda _: None)
        self.assertTrue(restart.gap)
        self.assertEqual(restart.fresh, [])
        self.assertEqual(restart.view, new)
