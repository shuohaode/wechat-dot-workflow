[返回案例](../README.md) · [上一步，Linux 登录与选群](linux.md) · [下一步，消息怎么到达 Dot](transfer.md) · [查看 Python 代码](../examples/wechat_rows.py)

# 从微信界面读出一条新消息

在群里看到「改成三个，分开装。」时，采集程序只需要回答三个问题。**这是目标群里的消息吗？它刚刚出现吗？能把它和先前的发言人对应起来吗？** 这里还不判断改的是哪一种商品。后面的 Dot 会看到前文。

下面跟着 [41 号消息](../examples/messages.json) 走一遍。我用的是 Linux 桌面版微信，人在专用桌面上完成登录，打开获准处理的群并停在聊天底部。文字来自微信界面提供的辅助功能信息，图片和发言人线索来自已经核对过的消息行。整个过程不读微信数据库，也无需对整张屏幕做 OCR。

## 第一步，找对聊天窗口

我通过 D-Bus 访问 AT-SPI 辅助功能接口。从当前已授权桌面的 `org.a11y.atspi.Registry` 根节点取应用列表，人工确认目标微信窗口。再在这个窗口的可见控件里找标题和消息列表。下面是示意结构，省略了中间容器。

```text
微信窗口
├─ 会话列表                 ← 左侧会话预览，不能当成聊天正文
├─ 文本控件  示例群（28）   ← 标题首行
└─ 列表控件  消息列表
   ├─ 列表项  11:04        ← 时间分隔条
   └─ 列表项  改成三个，分开装。
```

[find_controls](../examples/wechat_rows.py#L162) 从选定窗口向下找。遇到 `list` 就检查列表名并停止向下展开，避免把左侧会话预览里的群名当作标题。遇到 `text` 就检查标题首行。只有唯一的标题和唯一的消息列表同时出现，才把两个节点交给下一步。

标题只匹配群名本身以及可选的人数后缀。「示例群（28）」能匹配「示例群」，「示例群二群」不能。下面的 `clean` 把全角数字、括号等规范化，并移除部分不可见字符。

```python
import re
import unicodedata


def clean(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text).strip()


def same_group(title, target):
    line = clean(title.split("\n", 1)[0])
    group = clean(target)
    return bool(group and re.fullmatch(re.escape(group) + r"(?:\s*\(\d+\))?", line))


assert same_group("示例群（28）", "示例群")
assert not same_group("示例群二群", "示例群")
```

**同名群是个例外。** 两个会话显示完全相同的标题时，单靠标题不能证明身份，需要人工确认当前会话。窗口被遮挡、切群或布局不符合预期时，放弃本次读取。

## 第二步，从控件拿到正文和位置

AT-SPI 的一个节点引用由总线名称和对象路径组成。`GetChildren` 给出消息列表的子项，`Properties.Get` 读取每一项的 `Accessible.Name`，`GetExtents` 给出屏幕坐标和宽高。这几次调用分工不同，**文字取自控件，位置用于判断哪一行可见，以及局部图应该对应哪条消息**。

下面摘出三次调用，方便看参数。`bus` 是调用方已有的辅助功能连接，`messages` 是已核实的列表引用。实际调用前后的窗口检查见 [read_screen](../examples/wechat_rows.py#L58-L126)。

```python
def read_items(bus, messages):
    base = "org.a11y.atspi."

    def call(ref, interface, method, signature="", args=()):
        dest, path = ref
        return bus.call_blocking(
            str(dest), str(path), interface, method, signature, args, timeout=2
        )

    for ref in call(messages, base + "Accessible", "GetChildren"):
        text = call(ref, "org.freedesktop.DBus.Properties", "Get",
                    "ss", (base + "Accessible", "Name"))
        x, y, width, height = call(ref, base + "Component", "GetExtents", "u", (0,))
        yield clean(str(text)), (x, y, width, height)
```

我在读取前后各检查一次标题、列表和各行的位置。比如刚读到正文，群里突然又来一张图，原先的行可能已被挤到上面。这时沿用旧坐标会把 A 的话配上 B 的头像。检查失败就丢弃这一屏，保留上次稳定画面，等下一轮。

公开代码把选窗和可见性检查交给调用方。`read_screen` 需要传入 `title`、`messages`、`target` 和 `window_ok`。示例的几何条件对应当时的布局，换客户端、显示缩放或语言后，要先检查控件树和位置关系。

## 第三步，分清文字、引用和图片

我先看规范化后的文字，再结合行高和位置分类。[Row.kind](../examples/wechat_rows.py#L32-L55) 收录了常见分支。高度 53、66 像素是这套布局里的经验值。

| 界面上读到的内容 | 分类 | 接下来做什么 |
| --- | --- | --- |
| 矮行里的 `11:04` | `time` | 作为时间线索，跳过这条分隔线 |
| 改成三个，分开装。 | `text` | 原意保留，等待合并上下文 |
| 引用块和下方的「多少钱一个？」 | `multiline` | 保留换行，避免把引用的数量算给询价人 |
| 图片占位或符合图片特征的高空行 | `image` | 核对这条气泡，尝试取图 |
| 撤回了一条消息 | `event` | 对外只保留撤回提示，不能猜被撤回的内容 |
| 语音、视频等 | `media` | 只提供非文字占位，本例不做语音转写 |

时间也有来源。实时采集记的是看到新行的时间，记为 `received`。回看历史时可能只能根据分隔条估计，记为 `divider`。例如 37 号是补录的询价，虽然编号比 36 大，发生时间却更早。

### 发言人怎么对应

这一版界面没有给每条消息一个稳定的群成员 ID。我从同一条入站消息旁取头像中央区域和昵称字形区域，去掉多余边缘，把昵称像素的亮暗分档，以减少细微差异。两块特征分别生成带本机密钥的短指纹，再组合成 `who`。任一部分缺失，就不靠另一部分猜人。

```python
import hashlib


def person_key(key, avatar_core, name_strip):
    if not key or not avatar_core or not name_strip:
        return ""

    def tag(data):
        return hashlib.blake2b(data, key=key, digest_size=16).digest()

    return tag(tag(avatar_core) + tag(name_strip)).hex()[:20]
```

`who` 留在本机。接收服务再根据营业日和 `who` 生成交给 Dot 的 `sender`。头像或显示名变了可能把一个人拆成两人，相同外观也可能造成误合并。无法确认时给这条记录单独的临时代号并标记 `doubt`。示例的 `features` 回调只接收完整可见的行，没提供回调时不会凭空生成身份。

### 一串「[图片]」怎么区分

同样写着「[图片]」的两行可能是两张不同的图。对齐时，我在气泡内部取小块像素的指纹 `stamp`。它只帮助判断画面是否滚动。交给 Dot 之前还要取得图片文件本身。

1. 再次确认目标群、行高、位置、正文、发言人和可取得的 `stamp` 仍吻合。
2. 在专用 X11 桌面上，仅当能确认当前图片菜单及唯一的「复制」项时，才通过复制取图，并检查返回的 JPEG。取不到完整图时，按气泡范围保留预览、局部图或缺失标记。
3. `full` 表示取得完整图，`preview` 表示可见预览。`partial` 和 `missing` 一律待核对。图像模糊时即使文件完整也不能猜内容。

图片里可能仍有姓名、地址或个人照片。换成代号只处理了发言人字段，图文离开本机前还需单独核对内容和授权范围。

## 第四步，判断哪几行是新增

假设上次看到 4 行，这次看到 5 行。下表的编号是事后加上去方便对照的。微信控件此时还没有这些数据库编号。

```text
旧屏   31   34   37   36
新屏             37   36   41   45   46
                 └─重叠─┘   └── 新增 ──┘
```

我找的是旧屏结尾与新屏开头最长的连续重叠。先比正文和行高，如果双方都有发言人或图片指纹，就要求这些特征也一致。位置用来排除旧行反而向下移动的情况。这样同一人连续发两次「再加一个」，第二次仍有机会被保留下来。

```python
def aligned(a, b):
    return (
        a.text == b.text and a.h == b.h
        and (not a.who or not b.who or a.who == b.who)
        and (not a.stamp or not b.stamp or a.stamp == b.stamp)
    )


def overlap(old, new):
    if not old:
        return 0
    for n in range(min(len(old), len(new)), 0, -1):
        if all(aligned(a, b) for a, b in zip(old[-n:], new[:n])):
            if n < len(new) and new[n - 1].y > old[-1].y + 1:
                continue
            return n
    return -1
```

实际采集大约每 1.45 秒检查一次。有变化时等约 0.42 秒再读一屏，画面还在变就延后。线上用正文指纹比较，公开示例直接比较规范化后的文字，并要求两次读出的行完全相同。可在 [additions](../examples/wechat_rows.py#L151) 查看分支。

| 状态 | 处理 |
| --- | --- |
| 第一次启动，没有旧屏 | 只建基线，避免把当前整屏历史当成新消息 |
| 前后两次采样不稳定 | 保留旧基线，稍后重读 |
| 重叠 2 行 | 取 `new[2:]`，得到 41、45、46 |
| 正常运行时完全失去重叠 | 记录断档，把当前候选行标成可疑，不能自动成单 |
| 重启后恢复 | 能接上旧屏时把补到的新增行标成可疑。完全接不上时记断档，重建基线 |

连续完全相同的行、快速刷屏和撤回都可能导致漏读。后面的校验能发现图文包里遗漏的编号，无法恢复从未出现在可见界面里的内容。

## 第五步，把候选行交给本地队列

41 号此时还是一行文字。`clean` 会把全角逗号转为半角，下面用 A 表示只在本机使用的发言人特征。

```python
Row(text="改成三个,分开装。", y=360, h=80, who="A", stamp="")
```

采集端给它分配队列编号并附上观察时间。断档、缺少发言人或正文超过 2,400 个字符都会触发 `doubt`。下一篇会跟着它看[队列编号如何变成 41，以及 Dot 怎么拿到这一批](transfer.md)。
