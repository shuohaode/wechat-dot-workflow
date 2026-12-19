[返回案例](../README.md) · [下一步，解析消息行](wechat.md) · [Python 示例](../examples/linux_session.py) · [启动脚本](../examples/desktop.sh)

# Linux 服务器怎样运行微信并监听一个群

我把服务器当作一台有独立桌面的电脑。**微信一直运行在服务器上，手机负责确认登录。** 监听程序只读一个已经核实的聊天窗口，把新增行交给同机的接收服务。Dot 之后才来[取图文包](transfer.md)，不接触登录页面。

这中间有三个容易混淆的信号。`systemd` 显示 `active`，只说明服务在运行。手机确认后看到主窗口，说明可以选群。接收端持续收到目标群监听器的心跳，才把监听标成在线。

```mermaid
sequenceDiagram
    participant P as 本人和手机
    participant W as Linux 微信
    participant L as 群监听器
    participant R as 同机接收服务
    P->>W: 查看私有登录窗口，扫码并确认
    W-->>L: 主窗口可见
    L->>W: 定位指定群，核对标题和消息列表
    L->>L: 记住当前这一屏
    L->>R: 上报监听心跳
    loop 持续观察同一个聊天窗口
        L->>W: 读取可见行，有变化再读一次
        alt 群正确且有稳定的新增行
            L->>R: 发送排队的消息
            R-->>L: 提交成功后回复 ok
        else 群名或窗口无法确认
            L->>L: 停读，等待重新确认
        end
    end
```

**想先看结果，可以在仓库根目录运行 `python examples/linux_session.py`。** [离线示例](../examples/linux_session.py#L149)使用虚构控件和消息，只需要 Python 标准库。真实桌面需要的适配部分在下文单独说明。

## 1. 没有显示器，微信窗口开在哪里

项目运行的是[微信 Linux 桌面客户端](https://linux.weixin.qq.com/)。专用的普通用户拥有一块私有 X11 显示，客户端在里面正常绘制登录窗口和聊天窗口。窗口的位置和缩放会影响后面的行高、头像和图片判断，我把观察区域固定在 1440 × 900。

| 组件 | 在这里的作用 |
| --- | --- |
| X11、`DISPLAY`、`XAUTHORITY` | 指定哪块显示，以及哪个进程有权连接。窗口坐标和局部图像都属于这块显示 |
| 会话 D-Bus | 给这个图形会话里的应用提供本地通信 |
| AT-SPI 辅助功能总线 | 让读取程序找到应用、标题、列表及消息行，取得控件文字和位置 |
| systemd | 管理客户端与监听控制器的启动顺序、退出和重试 |

### 一个最小启动例子

项目配置能确认私有 X11、`dbus-run-session` 和单独的辅助功能总线地址。底层启动脚本没有随项目一起公开。这里用 [xvfb-run](https://manpages.debian.org/bookworm/xvfb/xvfb-run.1.en.html) 演示如何创建虚拟显示，再用 [dbus-run-session](https://dbus.freedesktop.org/doc/dbus-run-session.1.html) 创建会话总线。[desktop.sh](../examples/desktop.sh) 最后执行的就是下面两行。

```sh
exec xvfb-run -a -s "-screen 0 1440x900x24 -nolisten tcp" \
    dbus-run-session -- "$@"
```

脚本要求专用普通账号，检查 `Xvfb`、`xvfb-run`、`xauth` 和 `dbus-run-session`。还需要已安装的客户端、中文字体，以及能提供 AT-SPI 控件的桌面环境。先确认本机应用启动器里实际的可执行文件路径。假设它是 `/usr/bin/wechat`，在仓库根目录可以这样启动。

```sh
sh examples/desktop.sh /usr/bin/wechat
```

`-a` 选择空闲显示号。`xvfb-run` 负责临时的显示授权文件，脚本没有开放 X11 的 TCP 监听。传入的前台程序退出后，会话总线和显示也随之结束。如果客户端启动器把实际进程放入后台后立刻退出，需要改用能跟随客户端生命周期的前台入口。

**这个命令只创建桌面，不会在 SSH 终端里显示二维码。** 初次验证时，可以直接在本人可见的专用 Linux 图形桌面上启动微信。使用虚拟显示时，需要一个已授权、能查看同一块显示的私有入口。另开一个桌面看不到原会话。项目中的入口见下一节。

### 服务怎样常驻

下面是桌面服务的示例配置。假设已创建专用账号 `wechat-demo`，将上面的脚本放到 `/usr/local/lib/wechat-demo/desktop.sh`。示例单独保留客户端的用户目录，把临时运行文件放在另一个目录，权限都限于该账号。保留目录不能保证下次免扫码。

```ini
[Unit]
Description=Private WeChat desktop example
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=1800
StartLimitBurst=3

[Service]
Type=exec
User=wechat-demo
UMask=0077
StateDirectory=wechat-demo
StateDirectoryMode=0700
RuntimeDirectory=wechat-demo
RuntimeDirectoryMode=0700
Environment=HOME=/var/lib/wechat-demo
Environment=XDG_RUNTIME_DIR=/run/wechat-demo
ExecStart=/bin/sh /usr/local/lib/wechat-demo/desktop.sh /usr/bin/wechat
KillMode=control-group
Restart=on-failure
RestartSec=60s

[Install]
WantedBy=multi-user.target
```

将这个例子保存为 `wechat-desktop.service` 并安装到系统的 unit 目录后，可由有权限的管理员运行下面的命令。先检查脚本和客户端路径，避免同时启动两份微信。

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now wechat-desktop.service
systemctl show wechat-desktop.service \
    -p ActiveState -p SubState -p MainPID -p Restart -p RestartUSec -p NRestarts
```

上面只启动桌面。项目里另有一个监听控制器，用 `After=` 和 `BindsTo=` 让它依赖桌面服务，用 `PartOf=` 跟随桌面的停止和重启。它只用本机 Unix 套接字，客户端自己联网。两个服务之间要显式交接显示、授权文件和辅助功能总线地址，启动顺序不会传递环境变量。开启 `PrivateTmp` 时，还要确认两个进程能访问同一个显示套接字。

配置细节可查 [systemd 服务重启规则](https://manpages.debian.org/bookworm/systemd/systemd.service.5.en.html)、[服务之间的依赖](https://manpages.debian.org/bookworm/systemd/systemd.unit.5.en.html)和[运行目录](https://manpages.debian.org/bookworm/systemd/systemd.exec.5.en.html)。

## 2. 在哪里扫码，怎样确认登录成功

我在自己的电脑上打开受限的登录小窗。它通过已认证的私有连接查看服务器上的微信登录窗口，手机扫的是**这次服务器会话里微信客户端显示的码**。管理端也能请求这个窗口，只有管理员有权打开，管理授权有时限。两条路径都把登录画面和聊天内容分开。

1. **先查现有会话。** 恢复工具先查 `watch.online`。如果监听健康就直接返回。桌面服务已停止才尝试启动，若只是暂停了监听，先确认是否需要恢复。
2. **在私有窗口里核对登录页。** 程序先核对窗口所属应用、可见性和数量。这个版本的登录框约为 280 × 380 像素。单凭尺寸不能认定它是微信。出现遮挡、多个候选或主窗口时，不再展示登录画面。
3. **本人操作手机。** 如果客户端显示「登录」，由本人选择。出现二维码时，打开手机微信「扫一扫」，扫码后核对设备和账号，再在手机上确认。若客户端提供「同步最近消息」，按授权范围选择。二维码过期就通过客户端刷新，设备或账号异常时停下来核实。
4. **确认这一次真的进入了主窗口。** 登录小窗在主窗口出现时清空并关闭。恢复工具还会检查登录结果标记的生成时间，只接受本次操作之后的 `main_visible`。上一次留下的成功标记不能沿用。
5. **再启用群监听。** 此时能看见主窗口，仍需要定位群聊。首次启用时先等消息同步，核实目标群并停在聊天底部。

登录状态来自当前窗口的可见按钮。下面是[简化判断](../examples/linux_session.py#L47)，传入的只是已经核实的窗口状态和按钮名。

```python
def login_state(*, login=False, main=False, buttons=(), ambiguous=False):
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
    return "scan"
```

这里的 `scan` 只提示本人看一下登录页。`confirm_phone` 表示仍在等手机确认。`main` 才能进入选群步骤。客户端升级后如果窗口特征变了，先人工核实。登录画面、显示授权文件和微信用户目录都留在私有环境里，不能放入日志、Git 仓库或 Dot 的输入包。

## 3. 怎样保持在线，掉线后谁来恢复

我把恢复分为三层。**程序退出可以重启，微信要求重新确认时需要本人操作，漏掉的消息需要另外核对。**

| 看哪一层 | 项目怎样处理 | 仍要检查什么 |
| --- | --- | --- |
| 桌面服务 | 基础配置遇到失败等 60 秒再拉起，30 分钟内最多启动 3 次。另有覆盖配置可改为 `always`、间隔 10 秒 | 用上面的 `systemctl show` 看实际生效值。反复退出先查资源和启动日志 |
| 控制器和监听子进程 | 控制器退出后由 systemd 间隔 15 秒重启。监听子进程退出后，控制器按保存的开关和目标群状态决定是否再启动 | 初始开关为暂停。常规恢复检查间隔约 45 秒，只有仍处于 `target` 才重新启动读取 |
| 接收服务 | 有变化时尽快同步，平时约每 15 秒同步一次。接收服务用自己的时钟记录收到心跳的时间 | 检查最后心跳、积压数量、断档次数和 Dot 的批次回执 |

```python
def online(enabled, phase, stamp, now):
    return bool(
        enabled and phase == "live" and stamp is not None and 0 <= now - stamp <= 60
    )
```

举例说，最后心跳在 11:04:00 到达。11:05:00 仍在阈值内，11:05:01 就超时了。暂停或 `storage_low` 会让[判断](../examples/linux_session.py#L63)直接返回假。这个心跳只发给同机接收服务，群里安静时也不需要发送任何保活消息。

心跳有两个局限。界面卡在旧画面上时，读屏进程可能仍然正常。刚切群停读时，最后一次心跳也可能暂时有效。**健康状态只能说明近期采集链路有响应，无法证明微信网络畅通或消息齐全。** 本例的交互式恢复工具在登录、选群后最多检查 12 次，每次间隔 4 秒。恢复后还要回看中断时间段。

## 4. 只监听指定群，如何避开相似群名

这里的「监听」是定期检查客户端当前可见的一个聊天区。没有使用群消息订阅接口。左侧会话列表用于找群，右侧消息列表才用于读正文。

### 先连接同一会话的辅助功能总线

项目的监听服务读取桌面启动时保存的私有辅助功能总线地址。在同一图形会话内，也可以用下面的方式询问会话总线，再连接 AT-SPI。这个入口需要 Linux 的 `dbus-python` 和 AT-SPI 服务。参考 [GNOME 的总线地址查询](https://github.com/GNOME/at-spi2-core/blob/main/atspi/atspi-misc.c)和[控件接口](https://gnome.pages.gitlab.gnome.org/at-spi2-core/devel-docs/doc-org.a11y.atspi.Accessible.html)。

```python
def connect_atspi():
    import dbus

    session = dbus.SessionBus()
    address = session.call_blocking(
        "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", "", (), timeout=2
    )
    if not address:
        raise ValueError("no_accessibility_bus")
    return dbus.bus.BusConnection(str(address))
```

从 `org.a11y.atspi.Registry` 的根节点取应用列表，先把对象和专用桌面上的微信主窗口对应起来。[atspi_access](../examples/linux_session.py#L24) 把查询封装为 `role`、`name`、`children` 和调用方提供的 `visible`。在新的 SSH 终端里直接运行这段代码，通常连接不到原来的图形会话。

### 在左侧只找一个候选

启用时，如果已经在目标群，就直接检查右侧。若当前只有 `main`，控制器启动定位程序。它找到唯一的会话列表，确认列表位于主窗口左侧，逐行只拿显示名的**第一行**做匹配。群名在本机配置，文章统一用「示例群」。

```python
from linux_session import choose_chat

items = [
    ("left-1", "示例群二群", True),
    ("left-2", "示例群（28）\n最后一条消息预览", True),
    ("left-3", "其他群\n有人提到示例群", True),
]
assert choose_chat(items, "示例群") == "left-2"
```

[choose_chat](../examples/linux_session.py#L70) 复用 [same_group](../examples/wechat_rows.py#L14)。先规范化全角字符、去掉部分不可见字符，再做完整匹配，只允许附带人数后缀。第三列表示该行是否完整可见。没有合适的行返回 `None`，同一批中有多个候选就停止。

实际定位程序只在会话列表范围内滚动，最多滚动 40 轮，连续两轮内容和位置不变就提前结束。选中前再次确认行的位置、名字和遮挡情况。找不到时停止定位，等待人工处理。**标题无法区分两个完全同名的群**，即使当前只看到一个，也可能有另一个在屏幕外。存在这种情况时先人工核实，不能靠选第一条解决。

### 打开后重新核对右侧

打开候选只代表做了选择。程序还要找到唯一的目标标题和唯一的 `消息`、`消息列表` 或 `Messages` 列表，确认其可见性和相对位置。读之前、读完之后都要检查。下面把[桌面入口](../examples/linux_session.py#L80)接到[消息行解析](wechat.md)上。

```python
from linux_session import atspi_access, connect_atspi, read_target


def make_reader(window, window_ok, visible):
    bus = connect_atspi()
    access = atspi_access(bus, visible)

    def read():
        return read_target(bus, window, "示例群", window_ok, access)

    return read
```

这里的 `window` 是本次会话内核实过的 AT-SPI 主窗口引用。`window_ok()` 验证它仍是指定微信窗口且没有被遮挡。`visible(ref)` 判断节点在窗口内是否可见。这两个检查需要根据当前桌面实现，不能一律返回真。要区分发言人，还可以传入[行特征回调](wechat.md#发言人怎么对应)。

## 5. 从第一次打开群到读出新消息

假设打开群时「原味贝果要两个」已经在屏幕上。先把它记作基线，待「改成三个」出现，再判断旧屏末尾与新屏开头重叠了多少行。项目常规轮询间隔约 1.45 秒，发现变化等 0.42 秒再读一次。两次之间切了群，或者界面仍在变化，就不能交出这一批。

```python
import time
from linux_session import Batch
from wechat_rows import additions


def poll(previous, read, *, resume=False, wait=time.sleep):
    first = list(read())
    if previous is None or first == previous:
        return Batch(first, [])
    wait(0.42)
    second = list(read())
    fresh, gap = additions(previous, first, second)
    if resume and gap:
        return Batch(second, [], gap=True)
    return Batch(second, fresh, gap, bool(fresh) and (resume or gap))
```

上面摘自 [poll](../examples/linux_session.py#L103)。`read` 是上节返回的函数，每次调用都校验群。示例对两次快照做完整比较，项目主要比较正文和图片特征。判断差异的细节见[两屏怎样对齐](wechat.md#第四步判断哪几行是新增)。

| 场景 | 怎样处理这一屏 |
| --- | --- |
| 首次启用或主动重新建立基线 | `previous=None`，记住当前画面，已有消息不入队 |
| 正常轮询，有重叠 | 只交出重叠之后的新行，跳过时间分隔条和空行 |
| 正常轮询，两屏完全接不上 | 记录断档，把可见候选标记为需要复核 |
| 意外退出后自动恢复 | 用保存的旧屏作 `previous`，首次比对传 `resume=True`。能衔接就将补到的行标为可疑，无法衔接就只记断档并重建基线 |
| 读屏中途换群、遮挡或控件被替换 | 丢弃本次结果，保留上次稳定基线。无法确认群时停读，等待再次核实 |

### 怎样让它持续运行

[observe](../examples/linux_session.py#L116) 把单次采样放到循环里。下面把它接到上文的 `make_reader`，队列和开关由调用方提供。

```python
from linux_session import observe


def watch_group(window, window_ok, visible, save, sync, enabled, last_view=None):
    read = make_reader(window, window_ok, visible)
    observe(read, save, sync, enabled, previous=last_view)
```

- `enabled()` 返回管理员设置的监听开关，采样前和交付前各查一次。
- `save(batch)` 先将 `batch.fresh` 逐条可靠写入队列，保留 `batch.uncertain` 和断档信息，再保存 `batch.view`。自动恢复时，旧屏必须属于同一账号和同一目标群。
- `sync()` 尝试发送队列并上报健康状态。初次、画面变化后立即尝试，安静时约每 15 秒一次。示例连续 4 次读到不稳定画面会退出，遇到错误群名当次就退出。

项目每轮最多取 40 条，经本机 Unix 套接字交付。接收端提交后返回 `ok`，发送端才移除对应队列文件。到这里，「改成三个」才具备了进入下一批图文包的条件。后续见[队列、去重和 Dot 取包](transfer.md)。

## 6. 怎样验证

在仓库根目录运行下面的命令。离线示例不会启动微信，也不会请求登录或访问网络。

```sh
python examples/linux_session.py
python examples/replay.py
python -m unittest discover -s examples -v
```

第一条演示登录、选群和恢复，第二条演示两屏消息进入图文包，第三条运行[会话测试](../examples/test_linux_session.py)和[解析与传递测试](../examples/test_workflow.py)。第一条输出的后半段应该是这样。

```text
首次启用，新增 0
稳定后待入队 改成三个,分开装。
停止读取 wrong_group
心跳已过 61 秒，监听在线 False
重启后补到 1 条，需复核 True
```

在自己的授权测试群验证时，可以让另一位测试成员发一条约定的消息。检查基线里的旧消息没有重复出现，新消息只入队一次，切换到其他会话后立即停读。关掉本地登录小窗，确认服务端客户端仍运行，并观察接收端心跳是否更新。

**公开范围**　这里分享的是运行方法和关键代码。启动脚本只负责创建虚拟显示和会话总线，Python 文件默认跑离线示例。私有登录入口、窗口定位和遮挡判断、服务间授权、队列持久化都要由实际环境提供。只处理已获授权的会话，向外部服务交付前还要核实文字及图片的使用范围。
