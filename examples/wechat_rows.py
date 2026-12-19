"""从已选中的消息列表读取一屏，并比较两次快照。导入时不连接桌面。"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass


def clean(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text).strip()


def same_group(title, target):
    line = clean(title.split("\n", 1)[0])
    group = clean(target)
    return bool(group and re.fullmatch(re.escape(group) + r"(?:\s*\(\d+\))?", line))


def person_key(key, avatar_core, name_strip):
    """参数是同一行裁好的头像中心与量化后的昵称像素，不传真实姓名。"""
    if not key or not avatar_core or not name_strip:
        return ""

    def tag(data):
        return hashlib.blake2b(data, key=key, digest_size=16).digest()

    return tag(tag(avatar_core) + tag(name_strip)).hex()[:20]


@dataclass(frozen=True)
class Row:
    text: str  # 规范化后的控件 Name，保留换行
    y: int
    h: int
    who: str = ""  # 只在本机使用
    stamp: str = ""  # 图片气泡内一小块像素的指纹，可为空

    @property
    def kind(self):
        # 高度阈值来自示例布局，实际使用前应校准。
        text = self.text
        if self.h < 53:
            if re.fullmatch(r".{0,15}\b[0-2]?\d:[0-5]\d", text):
                return "time"
            return "event" if text else "empty"
        if "撤回了一条消息" in text or "已撤回" in text:
            return "event"
        if self.h >= 66 and text in ("", "图片", "[图片]", "[照片]"):
            return "image"
        if "\n" in text:
            return "multiline"
        if re.match(r"^\[?(图片|语音|视频|文件|表情|转账|红包)(\]|$| )", text):
            return "media"
        return "text" if text else "empty"


def read_screen(bus, title, messages, target, window_ok, features=None):
    """Linux 适配片段。调用方提供同一前台窗口唯一的标题、列表引用和可见性检查。

    bus 是已授权的 AT-SPI 总线连接。features(ref, rect) 可返回 (who, stamp)。
    此函数不发现账户、不切换会话、不滚屏。无法确认目标时丢弃整屏。
    """
    base = "org.a11y.atspi."

    def call(ref, interface, method, signature="", args=()):
        dest, path = ref
        return bus.call_blocking(
            str(dest), str(path), interface, method, signature, args, timeout=2
        )

    def name(ref):
        return str(
            call(
                ref,
                "org.freedesktop.DBus.Properties",
                "Get",
                "ss",
                (base + "Accessible", "Name"),
            )
        )

    def rect(ref):
        return tuple(map(int, call(ref, base + "Component", "GetExtents", "u", (0,))))

    def layout():
        if not window_ok() or not same_group(name(title), target):
            raise ValueError("wrong_window_or_group")
        if call(messages, base + "Accessible", "GetRoleName") != "list" or clean(
            name(messages)
        ) not in {"消息", "消息列表", "Messages"}:
            raise ValueError("not_message_list")
        x, y, w, h = rect(messages)
        tx, ty, tw, th = rect(title)
        if not (
            w > 0
            and h > 0
            and x <= tx < tx + tw <= x + w + 2
            and y + h <= ty + 5
            and 30 < th < 270
        ):
            raise ValueError("unexpected_layout")
        refs = call(messages, base + "Accessible", "GetChildren")
        rows = []
        for ref in refs:
            box = rect(ref)
            rx, ry, rw, rh = box
            if rx != x or rw != w or rh <= 0:
                raise ValueError("stale_row")
            if ry < y + h and ry + rh > y:
                rows.append((ref, box))
        return (x, y, w, h), rows

    first = layout()
    (_, top, _, height), children = first
    rows = []
    for ref, box in children:
        _, y, _, h = box
        text = clean(name(ref))
        who, stamp = "", ""
        if features and h >= 53 and top <= y and y + h <= top + height:
            who, stamp = features(ref, box)
        rows.append(Row(text, y, h, who, stamp))
    if layout() != first:
        raise ValueError("screen_changed")
    return rows


def aligned(a, b):
    # 程序在本机保留正文指纹。短示例直接比较规范化后的正文。
    return (
        a.text == b.text
        and a.h == b.h
        and (not a.who or not b.who or a.who == b.who)
        and (not a.stamp or not b.stamp or a.stamp == b.stamp)
    )


def overlap(old, new):
    """旧屏末尾和新屏开头最长的重叠。-1 表示断档。"""
    if not old:
        return 0
    for n in range(min(len(old), len(new)), 0, -1):
        if all(aligned(a, b) for a, b in zip(old[-n:], new[:n])):
            if n < len(new) and new[n - 1].y > old[-1].y + 1:
                continue  # 旧行向下挪了，不能按底部追加处理
            return n
    return -1


def additions(old, first, second):
    """返回 (候选新行, 是否断档)。抛错时保留上次基线，稍后重读。"""
    if first != second:
        raise ValueError("screen_changing")
    if old is None:
        return [], False  # 初次启动只建基线
    n = overlap(old, second)
    rows = [r for r in second[max(n, 0) :] if r.kind not in ("time", "empty")]
    return rows, n < 0


def find_controls(window, target, *, role, name, children, visible):
    """只遍历调用方已核实的微信窗口。到达列表就停止，不进入会话预览或消息正文。"""
    titles, lists = [], []
    pending = [(window, 0)]
    seen = set()
    while pending:
        ref, depth = pending.pop()
        key = tuple(ref)
        if key in seen:
            continue
        seen.add(key)
        if depth > 20:
            raise ValueError("unexpected_tree_depth")
        kind = role(ref)
        if kind == "list":
            if visible(ref) and clean(name(ref)) in {"消息", "消息列表", "Messages"}:
                lists.append(ref)
        elif kind == "text":
            if visible(ref) and same_group(name(ref), target):
                titles.append(ref)
        elif kind not in {
            "password text",
            "list item",
            "table",
            "tree",
            "tree table",
            "paragraph",
            "static text",
            "label",
            "push button",
        }:
            pending.extend((child, depth + 1) for child in children(ref))
    if len(titles) != 1 or len(lists) != 1:
        raise ValueError("ambiguous_controls")
    return titles[0], lists[0]
