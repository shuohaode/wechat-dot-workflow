"""运行 python -m unittest discover -s examples -v。只使用标准库和虚构数据。"""

import contextlib
import datetime as dt
import io
import json
import sqlite3
import unittest
import zipfile

import handoff as tx
from replay import load_case, simulate
from wechat_rows import (
    Row,
    additions,
    clean,
    find_controls,
    overlap,
    person_key,
    read_screen,
    same_group,
)


class Desktop:
    """用两个已选节点模拟 AT-SPI 的调用形状，便于在没有微信的机器上测试。"""

    title = ("demo", "/title")
    messages = ("demo", "/messages")

    def __init__(self):
        self.names = {"/title": "示例群（28）", "/messages": "消息列表", "/row": "改成３个"}
        self.rects = {
            "/title": (20, 410, 160, 50),
            "/messages": (10, 10, 500, 400),
            "/row": (10, 320, 500, 80),
        }

    def call_blocking(self, dest, path, interface, method, signature, args, timeout):
        if method == "Get":
            if args != ("org.a11y.atspi.Accessible", "Name"):
                raise AssertionError("wrong_property")
            return self.names[path]
        if method == "GetExtents":
            return self.rects[path]
        if method == "GetRoleName":
            return "list"
        if method == "GetChildren" and path == "/messages":
            return [("demo", "/row")]
        raise AssertionError(method)

    def read(self, ok=lambda: True, features=None):
        return read_screen(self, self.title, self.messages, "示例群", ok, features)


class TestScreen(unittest.TestCase):
    def test_find_controls_without_opening_other_lists(self):
        ui = Desktop()
        root, left, duplicate = ("demo", "/window"), ("demo", "/chats"), ("demo", "/other")
        tree = {root: [left, ui.title, ui.messages]}
        labels = {
            ui.title: "示例群 (28)",
            ui.messages: "消息列表",
            left: "会话列表",
            duplicate: "消息列表",
        }
        roles = {root: "frame", ui.title: "text"}
        access = dict(
            role=lambda node: roles.get(node, "list"),
            name=labels.__getitem__,
            children=tree.__getitem__,
            visible=lambda node: True,
        )
        self.assertEqual(find_controls(root, "示例群", **access), (ui.title, ui.messages))
        tree[root].append(duplicate)
        with self.assertRaisesRegex(ValueError, "ambiguous_controls"):
            find_controls(root, "示例群", **access)

    def test_explicit_group_and_normalization(self):
        self.assertTrue(same_group("A+B\u200b（18）\n预览", "A+B"))
        self.assertFalse(same_group("A+B分群", "A+B"))
        self.assertFalse(same_group("AAAB", "A+B"))
        self.assertEqual(Desktop().read(), [Row("改成3个", 320, 80)])

    def test_wrong_group_overlay_and_moving_row(self):
        ui = Desktop()
        with self.assertRaisesRegex(ValueError, "wrong_window"):
            ui.read(ok=lambda: False)

        def move(ref, box):
            ui.rects["/row"] = (10, 310, 500, 80)
            return "A", ""

        with self.assertRaisesRegex(ValueError, "screen_changed"):
            ui.read(features=move)
        ui.names["/title"] = "另一个群"
        with self.assertRaisesRegex(ValueError, "wrong_window"):
            ui.read()

    def test_row_types(self):
        samples = [
            ("11:04", 30, "time"),
            ("[图片]", 140, "image"),
            ("[图片]\n只改包装", 100, "multiline"),
            ("[语音]", 70, "media"),
            ("撤回了一条消息", 34, "event"),
            ("改成３个", 80, "text"),
        ]
        for text, height, kind in samples:
            with self.subTest(text=text):
                self.assertEqual(Row(clean(text), 0, height).kind, kind)

    def test_new_rows_or_gap(self):
        a, b = Row("要两个", 0, 80, "A"), Row("改成三个", 0, 80, "A")
        self.assertEqual(additions(None, [a], [a]), ([], False))
        self.assertEqual(additions([a], [a], [a]), ([], False))
        self.assertEqual(additions([a], [b], [b]), ([b], True))
        with self.assertRaisesRegex(ValueError, "screen_changing"):
            additions([a], [a], [b])

    def test_repetition_and_photo_stamps(self):
        first, extra = Row("再加一个", 0, 80, "A"), Row("再加一个", 80, 80, "A")
        self.assertEqual(overlap([first], [first, extra]), 1)
        self.assertEqual(overlap([first], [Row(first.text, 0, 80, "B")]), -1)
        a, b, c = [Row("[图片]", 0, 140, "A", s) for s in "abc"]
        self.assertEqual(overlap([a, b], [b, c]), 1)
        self.assertEqual(person_key(b"demo", b"avatar", b""), "")


class TestTransfer(unittest.TestCase):
    def setUp(self):
        self.case = load_case()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        tx.init(self.db)

    def insert(self, seq, instant, row=None, gap=False):
        at = int(dt.datetime.fromisoformat(instant).replace(tzinfo=tx.TZ).timestamp())
        row = row or Row("要两个", 0, 80, "local-demo")
        line = tx.frame(row, "demo", seq, at, gap)
        self.assertEqual(tx.receive(self.db, line), b"ok\n")

    def test_retry_day_and_cutoff(self):
        self.insert(1, "2026-05-07T21:59:59")
        self.insert(2, "2026-05-07T22:00:00")
        self.insert(2, "2026-05-07T22:00:00")
        self.insert(3, "2026-05-08T11:59:59")
        self.insert(4, "2026-05-08T12:00:00")
        events = tx.snapshot(self.db, self.case, {})["events"]
        self.assertEqual([x["time"] for x in events], ["22:00:00", "11:59:59"])
        self.assertEqual(events[0]["sender"], events[1]["sender"])
        self.assertEqual(
            self.db.execute("SELECT count(DISTINCT sender) FROM events").fetchone()[0], 2
        )

    def test_mask_and_uncertainty(self):
        body = "@测试者 " + "138" + "0" * 8
        self.insert(1, "2026-05-08T09:00", Row(body, 0, 80))
        self.insert(2, "2026-05-08T10:00", gap=True)
        self.insert(3, "2026-05-08T11:00", Row("长" * 2401, 0, 80, "local-demo"))
        d = tx.snapshot(self.db, self.case, {})
        self.assertEqual(d["events"][0]["text"], "[电话已隐藏]")
        self.assertTrue(all(e["doubt"] for e in d["events"]))
        self.assertNotIn(b"local-demo", tx.encode(d))

    def test_end_to_end(self):
        with contextlib.redirect_stdout(io.StringIO()):
            payload = simulate(self.case)
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            self.assertCountEqual(z.namelist(), ["messages.json", "result-template.json"])
            d = json.loads(z.read("messages.json"))
        self.assertEqual(d["cursor"], 46)
        self.assertEqual(d["events"][-1]["image"]["quality"], "missing")
        self.assertEqual(d["events"][1]["sender"], d["events"][4]["sender"])
        for got, raw in zip(d["events"], self.case["events"]):
            self.assertEqual(got["text"], clean(raw["text"]))
            self.assertEqual(got["kind"], raw["kind"])

    def test_attachment_binding_and_tamper(self):
        self.insert(1, "2026-05-08T11:00", Row("[图片]", 0, 140, "A"))
        # 仅测试编号与字节校验，不尝试解码图像。
        photos = {1: ("image/png", b"fixture")}
        data = tx.snapshot(self.db, self.case, photos)
        info = tx.header(data["day"], data["cutoff"], data["events"])
        buf, checksum = tx.package(data, photos)
        got = tx.verify(buf, checksum, info)
        self.assertEqual(got["events"][0]["image"]["file"], "message-1.png")
        with self.assertRaisesRegex(ValueError, "zip_hash_mismatch"):
            tx.verify(buf + b"x", checksum, info)
        with self.assertRaisesRegex(ValueError, "batch_changed"):
            tx.verify(buf, checksum, dict(info, cursor=2))
        with self.assertRaisesRegex(ValueError, "image_changed"):
            tx.package(data, {1: ("image/png", b"other")})

        for name, problem in [
            (None, "missing_file"),
            ("../extra", "unexpected_file"),
            ("message-1.png", "image_changed"),
        ]:
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(buf)) as src, zipfile.ZipFile(out, "w") as dest:
                for path in src.namelist():
                    if path != "message-1.png" or name == "../extra":
                        dest.writestr(path, src.read(path))
                if name:
                    dest.writestr(name, b"wrong")
            with self.assertRaisesRegex(ValueError, problem):
                tx.verify(out.getvalue(), tx.sha(out.getvalue()), info)
