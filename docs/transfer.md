[返回案例](../README.md) · [上一步，读取微信](wechat.md) · [下一步，Dot 怎么判断](dot.md) · [传递代码](../examples/handoff.py)

# 微信消息怎么传给 Dot

**Dot 在整点打开一个单独的工作页，主动下载这一批材料。** 微信侧只把新行交给同一台 Linux 机器上的接收服务。即使 Dot 暂时没有运行，已收到的消息仍能留在本机队列和数据库里。Dot 不需要登录微信，也无需把聊天逐条转发到另一个账号。

这里有两段传输。第一段是本机进程之间的通信，第二段是已授权浏览器通过 HTTPS 取文件。工作页和接口是这个项目自己实现的，公开仓库提供关键代码和离线回放。

```mermaid
sequenceDiagram
    participant W as 微信采集端
    participant S as 同机接收服务
    participant D as Dot 云端浏览器
    W->>S: Unix socket 发送一行 JSON
    S->>S: SQLite 按 uid 去重并提交
    S-->>W: ok
    D->>S: status 查到期批次，info 取批次信息
    D->>S: download 请求指定批次
    S-->>D: ZIP 文件和 SHA-256
    D->>D: 核对清单和图片
    D->>S: lock 暂停该会话再次取包
    D->>D: 分别识别与复核
    D->>S: preview 校验草稿
    S-->>D: 草稿摘要和预览
    D->>S: publish 确认已核对的草稿
    D->>S: report 回读结果
    S-->>D: 最终回执
```

## 第一段，从消息行到本地数据库

### 先写队列，再送出去

以「改成三个，分开装」为例。采集端把运行编号和递增序号拼成一个字符串，作为本次投递的唯一编号。先写临时文件，刷新缓冲区，调用 `fsync`，再原子替换为正式队列文件。断线重试时读取同一个文件，沿用原编号。

下面是简化的本地消息。时间用 Unix 秒数表示，对应北京时间 2026 年 5 月 8 日 11:04。投递编号和本机指纹都是虚构值。真实项目的本机记录还可以带昵称和原图，后面会重新选取对外字段。

```json
{
  "cmd": "new",
  "row": {
    "id": "abcdef123abc-5",
    "when": 1778209440,
    "who": "01ab23cd45ef67ab89cd",
    "kind": "text",
    "text": "改成三个,分开装。",
    "doubt": false
  }
}
```

`frame` 把这个对象编码为 UTF-8，末尾追加换行。正文内部的换行由 JSON 转义，因此一条多行引用仍然只占一条传输记录。下面是 Linux 本机发送部分，`path` 由本机服务配置提供。

```python
import socket


def send_one(path, line):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(18)
        client.connect(path)
        client.sendall(line)
        with client.makefile("rb") as reply:
            return reply.readline(32) == b"ok\n"
```

接收端先用 Linux 的 `SO_PEERCRED` 核对进程身份，采集进程只能投递消息和健康状态。接收服务按行读取、限制大小、检查字段，再写 SQLite。**只有数据库事务成功提交并且采集端读到 `ok` 后，队列文件才会移除。** 超时、报错或未收到确认时保留文件。

### 一条消息为什么有两个编号

| 编号 | 谁生成 | 解决什么问题 |
| --- | --- | --- |
| 本地 `row.id`，入库后叫 `uid` | 采集端 | 相同投递重试时认出同一条消息 |
| 图文包里的整数 `id`，例如 41 | SQLite | 让 Dot 引用原消息、匹配图片、回查结果 |

接收端按 `uid` 建唯一约束。下面是把投递写入表的核心语句，`id` 是自动递增主键。完整示例见 [frame、receive](../examples/handoff.py#L29-L77)。

```sql
INSERT INTO events (uid, day, at, sender, kind, body, doubt, basis)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(uid) DO NOTHING;
```

假设 41 号已经入库，但确认丢了。采集端重送同一个 `uid`，数据库保留已有行，服务仍可确认收到。若 A 真的又发一条内容相同的消息，会分配新的 `uid`。这只能防止**同一次投递重送**，无法识别采集时已错误分成两条的同一气泡。

## 第二段，服务为 Dot 准备图文包

### 确定范围，再选字段

在这个项目里，Dot 按北京时间每天 08:00 至 22:00 逐小时检查工作页，从最早的到期批次开始。每天 22:00 起的消息归入下一营业日。以 5 月 8 日 12 点这批为例，取数范围是 **5 月 7 日 22:00 ≤ 观察时间 < 5 月 8 日 12:00**。11 点已经处理过的记录仍在包里，12 点整到达的记录等下一批。

```sql
SELECT id, at, sender, kind, body, doubt, basis
FROM events
WHERE day = ? AND at < ?
ORDER BY at, id;
```

这解释了两个容易混淆的点。

- `cursor` 是本批最大的整数编号。它用来比较有没有新增。若查询里只取比旧游标大的记录，41 号就看不到 34 号原先的「要两个」。
- `events` 先按时间、再按编号排序。补录的 37 号出现在 36 号前面，仍按这个顺序交给 Dot。

每行重新组装为允许对外提供的字段。昵称、头像、本机指纹和原始队列编号不随包发送。`sender` 来自营业日与 `who` 的组合摘要。正文过滤常见手机号码、长号码和部分 @ 提及，最长保留 1,500 个字符。图片和自由文本仍可能含身份信息，发送前需要额外检查。

下面的 A 是为了对照案例而写的短代号。回放会显示类似 `S…` 的实际代号。同一天 31、34、41 三条消息的代号一致。

```json
{
  "id": 41,
  "date": "2026-05-08",
  "time": "11:04:00",
  "timeBasis": "received",
  "sender": "A",
  "kind": "text",
  "text": "改成三个,分开装。",
  "doubt": false,
  "image": null
}
```

### 固定这批消息，避免边读边变

工作页先用 `desk.info` 查询指定营业日的批次。面包团购这次发出的请求如下。

```json
{"action": "desk.info", "data": {"day": "2026-05-08"}}
```

响应里有记录数 `count`、图片事件数 `images`、是否需要重新识别 `due`，还有标识本批的四个字段。46 号是图片消息，采集时没取到图，所以这里有 1 条图片事件，实际没有图片附件。下方省略了长摘要。

```json
{
  "count": 7, "images": 1, "due": true, "last": "11:00",
  "batch": {
    "day": "2026-05-08", "cutoff": "12:00",
    "cursor": 46, "base": "此处为完整的 SHA-256 摘要"
  }
}
```

`base` 的输入是营业日、截止时间的 Unix 秒数、已筛选的事件数组。JSON 序列化要统一键顺序、分隔符和编码。

```python
def header(day, cutoff, events):
    stop = boundary(day, cutoff)
    return {
        "day": day,
        "cutoff": cutoff,
        "cursor": max((e["id"] for e in events), default=0),
        "base": sha(encode([day, stop, events])),
    }
```

`download` 和 `lock` 都把响应里的 `batch` 原样放入请求的 `data`。服务端重新计算并比较，四项都一致才继续。比如查看摘要后补录了一条 10:30 的消息，旧批次就会失效，需要刷新。锁定后的草稿按原截止时间复查，下一时段到达的消息留到下一批。

`base` 用来比对事件快照，整包 SHA-256 用来校验下载字节，图片 SHA-256 用来核对单个附件。这三者各有用途。可查看 [整理对外字段和构造批次](../examples/handoff.py#L79-L146)。

### ZIP 里具体有什么

```text
messages.json          事件、菜单、别名、规则、上一次结果和批次信息
result-template.json   空白结果结构
message-52.jpg         仅举例，有图时按对应事件编号附上
```

图片和文字靠 `id` 关联。比如 52 号有一张 JPEG，`events` 中相应的 `image.file` 才会写成 `message-52.jpg`，并带上图片摘要。打包前检查实际图片字节和元数据是否一致。`base` 在填入这个文件名之前计算。下面是打包的核心循环，完整函数见 [package 和 verify](../examples/handoff.py#L155)。

```python
for event in d["events"]:
    image = event["image"]
    if not image or not image["sha"]:
        continue
    mime, data = photos[event["id"]]
    if mime != image["mime"] or sha(data) != image["sha"]:
        raise ValueError("image_changed")
    image["file"] = picture_name(event["id"], mime)
    z.writestr(image["file"], data)

z.writestr("messages.json", encode(d))
z.writestr("result-template.json", encode(EMPTY))
```

**两种缺图的处理完全不同。** 案例里的 46 号在微信端就没取到图，`quality` 是 `missing`，包中只有两份 JSON。Dot 应把 46 号列为待核对。若清单明确列出了 `message-52.jpg`，但附件不存在或摘要不匹配，就要停下核实整个包，不能当作普通缺图继续。

## Dot 到底怎样拿到文件

我给 Dot 的主任务指定一个私人工作页。首次由这个浏览器发起绑定申请，经过人工批准，再在独立运行中核对申请编号和标记，启用后用同一浏览器保留会话。工作页检查登录状态和同源请求，浏览器自行携带会话。主任务说明和识别材料都不含 Cookie。

到点后，Dot 操作的是页面上的「下载图文包」按钮。真正发 HTTP 请求的是页面的 JavaScript。下面保留了请求结构，接口路径和自定义头用示例名替代。代码运行在自建的 HTTPS 工作页中，需要有对应的服务端。

```javascript
async function desk(op, data = {}) {
  const res = await fetch("/example/desk", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Demo-Desk": "1" },
    body: JSON.stringify({ action: "desk." + op, data }),
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error"
  })
  if (!res.ok) throw new Error("desk HTTP " + res.status)
  if (op !== "download") return res.json()

  const bytes = await res.arrayBuffer()
  const hash = await crypto.subtle.digest("SHA-256", bytes)
  const hex = Array.from(new Uint8Array(hash), b =>
    b.toString(16).padStart(2, "0")).join("")
  if (hex !== res.headers.get("X-Package-SHA256")) {
    throw new Error("zip_hash_mismatch")
  }
  return { bytes, hex }
}

async function download(day) {
  const info = await desk("info", { day })
  if (!info.count || !info.due) return null
  const { bytes, hex } = await desk("download", info.batch)
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }))
  const a = document.createElement("a")
  a.href = url
  a.download = "batch-" + day + "-" + info.batch.cutoff.replace(":", "") + ".zip"
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 60000)
  return { info, hex }  // 供页面展示。下载完成后还需核对本地文件
}
```

这一步只下载文件。主任务再用私人临时区里的 ZIP 对照页面显示的摘要、日期、截止点、消息数和图片事件数。只读清单和对应附件，拒绝越级路径、链接、重复文件名和清单外文件。核对通过后才点「已核对文件，锁定下载」。锁定期间，同一会话不能再次取包，仍能查看状态和回执。

## 从下载到提交，每一步拿什么

| 工作页动作 | 请求 | 传递的内容和结果 |
| --- | --- | --- |
| 刷新状态 | `desk.status` | 返回到期批次、监听状态及正在处理的批次，有未完成的先恢复 |
| 看批次信息 | `desk.info` | 传营业日，返回 `batch`、记录数、图片数及是否有更新 |
| 下载图文包 | `desk.download` | 传 `batch`，收到 ZIP 字节和整包摘要 |
| 核对后锁定 | `desk.lock` | 传同一个 `batch`，返回处理期限，限制本会话重复下载 |
| 校验草稿 | `desk.preview` | 页面把 `batch`、识别配置与 `result.json` 的 `plan`、`images` 一起提交，返回草稿摘要 `digest` 和预览 |
| 确认提交 | `desk.publish` | 只传已核对的 `digest`，服务端保存对应草稿 |
| 查看回执 | `desk.report` | 传营业日，重新读取结果，与提交响应逐项核对 |
| 仅更新截止时间 | `desk.checkpoint` | 已有结果、截止点后移且无新增时沿用原结果 |

工作页把较大的草稿分成多段，通过 `desk.segment` 上传，再用 `desk.assemble` 合并校验。预览时，服务端在 SQLite 保存点里试算，再回滚试算结果，单独保留候选草稿。正式确认前不会改写已生效的结果。网络中断先查 `status` 和 `report`，已有匹配回执就不用重交。

## 交给 Dot 的主任务怎么写

主任务负责取包和交接。可以用下面这段概括操作约定。方括号里的内容需要由工作页的使用者自行指定，单独复制这段不会建立服务或自动任务。

```text
仅在[已获授权的私人工作页]处理[指定时段]到期的批次，不操作微信。
先查状态和上次回执。若有未完成批次，优先恢复，不能确定时停下说明。
没有新材料时只按页面提示更新截止时间。有新增时下载对应的图文包。
核对日期、截止点、记录数、图片数、整包摘要和每张图片，确认后再锁定。

将识别规则、messages.json 及对应图片分别交给两个独立的新上下文。
只提供这一批资料，不传登录状态、网页地址和其他对话。
第二次判断不看第一次的答案。按消息编号比较结果，回看原文解决分歧。
无法完成复核时停止提交。把仍不确定的消息列入待核对。
将合并结果写成 result.json。先校验草稿，得到授权并核对预览后再确认。
重新查看回执，核对截止点、结果摘要、数量、金额与待核对数。
只汇报必要的统计和异常。完成后清理本批临时文件。
```

下一步读 [Dot 的识别提示词和结果核对方法](dot.md#识别提示词)。你也可以先运行 [离线回放](../README.md#离线回放)，打开虚构的 ZIP，亲眼看看传到浏览器的材料。
