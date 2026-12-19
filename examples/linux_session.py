"""Linux 桌面监听的关键判断。直接运行只回放虚构界面，不连接微信。"""

import json
import time
from dataclasses import dataclass

from handoff import frame
from wechat_rows import Row, additions, find_controls, read_screen, same_group


def connect_atspi():
    """仅供同一个已授权的 Linux 图形会话调用。离线回放不导入 dbus。"""
    import dbus

    session = dbus.SessionBus()
    address = session.call_blocking(
        "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", "", (), timeout=2
    )
    if not address:
        raise ValueError("no_accessibility_bus")
    return dbus.bus.BusConnection(str(address))


def atspi_access(bus, visible):
    """给 find_controls 提供节点操作。visible 由当前桌面的窗口适配器实现。"""
    base = "org.a11y.atspi.Accessible"

    def call(ref, iface, method, signature="", args=()):
        dest, path = ref
        return bus.call_blocking(
            str(dest), str(path), iface, method, signature, args, timeout=2
        )

    def name(ref):
        return str(
            call(ref, "org.freedesktop.DBus.Properties", "Get", "ss", (base, "Name"))
        )

    return dict(
        role=lambda ref: str(call(ref, base, "GetRoleName")),
        name=name,
        children=lambda ref: list(call(ref, base, "GetChildren")),
        visible=visible,
    )


def login_state(*, login=False, main=False, buttons=(), ambiguous=False):
    """调用方先确认窗口归属、数量和可见性。只传按钮名，不接收登录画面。"""
    if ambiguous or (login and main):
        return "attention"
    if not login:
        return "main" if main else "starting"
    names = set(buttons)
    if "登录" in names:
        return "signed_out"
    if names & {"刷新", "刷新二维码", "二维码已失效", "重新获取二维码"}:
        return "expired"
    if names & {"取消登录", "取消", "返回"}:
        return "confirm_phone"
    return "scan"  # 仅提示本人查看客户端，不能据此判定登录成功


def online(enabled, phase, stamp, now):
    """stamp 是接收服务记录心跳的时间，单位为秒。"""
    return bool(
        enabled and phase == "live" and stamp is not None and 0 <= now - stamp <= 60
    )


def choose_chat(items, target):
    """只处理当前会话列表中 (节点引用, 显示名, 是否完整可见) 三元组。"""
    matches = [(ref, full) for ref, name, full in items if same_group(name, target)]
    if len(matches) > 1:
        raise ValueError("ambiguous_chat")
    if not matches or not matches[0][1]:
        return None
    return matches[0][0]


def read_target(bus, window, target, window_ok, access, features=None):
    """每次重新核对指定窗口里的唯一标题、消息列表。失败时不返回任何行。"""

    def controls():
        if not window_ok():
            raise ValueError("wrong_window")
        return find_controls(window, target, **access)

    title, messages = controls()
    rows = read_screen(bus, title, messages, target, window_ok, features)
    if controls() != (title, messages):
        raise ValueError("controls_changed")
    return rows


@dataclass(frozen=True)
class Batch:
    view: list[Row]  # 下一次对齐的基线，示例仅保存在内存
    fresh: list[Row]
    gap: bool = False  # 两屏无法衔接
    uncertain: bool = False  # 本批候选行需要复核


def poll(previous, read, *, resume=False, wait=time.sleep):
    """read 每次都要验证目标群。调用方应先将候选行可靠入队，再更新基线。"""
    first = list(read())
    if previous is None or first == previous:
        return Batch(first, [])
    wait(0.42)
    second = list(read())
    fresh, gap = additions(previous, first, second)
    if resume and gap:
        return Batch(second, [], gap=True)  # 重启后无法衔接，只记断档
    return Batch(second, fresh, gap, bool(fresh) and (resume or gap))


def observe(
    read, save, sync, enabled, *, previous=None, wait=time.sleep, clock=time.monotonic
):
    """传入旧屏表示自动恢复。save 先入队再存基线，sync 尝试发送并报告心跳。"""
    resume = previous is not None
    due = None
    errors = 0
    while enabled():
        try:
            batch = poll(previous, read, resume=resume, wait=wait)
        except ValueError as exc:
            errors += 1
            if (
                str(exc) not in {"screen_changed", "screen_changing", "stale_row"}
                or errors >= 4
            ):
                raise
            wait(1.45)
            continue
        if not enabled():
            return
        errors = 0
        changed = previous != batch.view
        if changed:
            save(batch)
            previous = batch.view
        resume = False
        if due is None or changed or clock() >= due:
            sync()
            due = clock() + 15
        wait(1.45)


def demo():
    target = "示例群"
    for buttons in (["登录"], [], ["刷新二维码"], [], ["取消登录"]):
        print("登录窗口", login_state(login=True, buttons=buttons))
    print("主窗口", login_state(main=True))
    items = [("left-1", "示例群二群", True), ("left-2", "示例群（28）\n预览", True)]
    print("左侧候选", choose_chat(items, target))

    # 用虚构的标题和行模拟已核实的右侧聊天区。真实适配入口见 read_target。
    title = "示例群（28）"
    view = [Row("原味贝果要两个。", 200, 80, "A")]

    def read():
        if not same_group(title, target):
            raise ValueError("wrong_group")
        return view.copy()

    base = poll(None, read)
    print("首次启用，新增", len(base.fresh))
    view.append(Row("改成三个,分开装。", 280, 80, "A"))
    batch = poll(base.view, read, wait=lambda _: None)
    line = frame(batch.fresh[0], "demo", 1, 100, batch.uncertain)
    print("稳定后待入队", json.loads(line)["row"]["text"])
    title = "示例群二群"
    try:
        poll(batch.view, read)
    except ValueError as err:
        print("停止读取", err)
    print("心跳已过 61 秒，监听在线", online(True, "live", 100, 161))
    title = "示例群"
    view.append(Row("再加一个。", 360, 80, "A"))
    restored = poll(batch.view, read, resume=True, wait=lambda _: None)
    print("重启后补到", len(restored.fresh), "条，需复核", restored.uncertain)


if __name__ == "__main__":
    demo()
