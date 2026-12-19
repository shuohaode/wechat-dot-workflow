"""同机收件、按营业日取数、制作和核验 Dot 图文包。仅供虚构数据演示。"""

import copy
import datetime as dt
import hashlib
import io
import json
import re
import stat
import zipfile

# 样例日期使用北京时间。实际项目用 ZoneInfo("Asia/Shanghai")。
TZ = dt.timezone(dt.timedelta(hours=8))
EMPTY = {"plan": {"orders": [], "reviews": [], "ignored": []}, "images": []}
MAX_SIZE = 68 * 1024 * 1024
EXT = {"image/jpeg": "jpg", "image/png": "png"}


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def frame(row, run, seq, when, gap):
    """同一个队列文件重试时发送相同的字节。示例省略本地昵称和原始截图。"""
    event = {
        "id": f"{run}-{seq}",
        "when": when,
        "who": row.who or f"unknown-{seq}",
        "kind": row.kind,
        "text": row.text[:2400],
        "doubt": bool(gap or not row.who or len(row.text) > 2400),
    }
    return encode({"cmd": "new", "row": event}) + b"\n"


def init(db):
    db.execute(
        """CREATE TABLE events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE NOT NULL,
        day TEXT, at INTEGER, sender TEXT, kind TEXT, body TEXT, doubt INTEGER,
        basis TEXT)"""
    )


def receive(db, line, *, replay_id=None, basis="received"):
    """只模拟已获准的本地采集进程。replay_id 由回放器指定，绝不从请求接受。"""
    request = json.loads(line)
    if not line.endswith(b"\n") or request["cmd"] != "new":
        raise ValueError("bad_frame")
    e = request["row"]
    t = dt.datetime.fromtimestamp(e["when"], TZ)
    day = (t.date() + dt.timedelta(days=int(t.hour >= 22))).isoformat()
    sender = "S" + sha(encode([day, e["who"]]))[:12]
    with db:
        db.execute(
            """INSERT INTO events(id,uid,day,at,sender,kind,body,doubt,basis)
                   VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO NOTHING""",
            (
                replay_id,
                e["id"],
                day,
                e["when"],
                sender,
                e["kind"],
                e["text"],
                e["doubt"],
                basis,
            ),
        )
    return b"ok\n"  # 事务提交后才确认


def scrub(text):
    text = re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[电话已隐藏]", text)
    text = re.sub(r"(?<!\d)\d{15,19}[Xx]?(?!\d)", "[号码已隐藏]", text)
    return re.sub(r"@[^@，,。 \t\n\u2005]{1,32}[ \u2005]+", "", text)[:1500]


def public_event(record, photos):
    eid, at, sender, kind, body, doubt, basis = record
    t = dt.datetime.fromtimestamp(at, TZ)
    image = None
    if kind == "image":
        if eid in photos:
            mime, data = photos[eid]
            image = {"quality": "full", "mime": mime, "sha": sha(data)}
        else:
            image = {"quality": "missing", "sha": "", "w": 0, "h": 0}
    if kind == "event":
        body = "[撤回消息]" if "撤回" in body else "[群系统提示]"
    elif kind in ("empty", "media"):
        body = "[非文字消息]"
    return {
        "id": eid,
        "date": t.date().isoformat(),
        "time": t.strftime("%H:%M:%S"),
        "sender": sender,
        "kind": kind,
        "text": scrub(body),
        "doubt": bool(doubt),
        "timeBasis": basis,
        "image": image,
    }


def boundary(day, cutoff):
    if not re.fullmatch(r"(?:0[89]|1\d|2[012]):00", cutoff):
        raise ValueError("invalid_cutoff")
    return int(dt.datetime.fromisoformat(day + "T" + cutoff).replace(tzinfo=TZ).timestamp())


def header(day, cutoff, events):
    stop = boundary(day, cutoff)
    return {
        "day": day,
        "cutoff": cutoff,
        "cursor": max((e["id"] for e in events), default=0),
        "base": sha(encode([day, stop, events])),
    }


def snapshot(db, case, photos):
    """case 为本地可信规则和上批结果。当前 events 必须从库中读取。"""
    day, cutoff = case["day"], case["cutoff"]
    rows = db.execute(
        """SELECT id,at,sender,kind,body,doubt,basis FROM events
                         WHERE day=? AND at<? ORDER BY at,id""",
        (day, boundary(day, cutoff)),
    )
    events = [public_event(row, photos) for row in rows]
    fields = (
        "timezone",
        "menu",
        "aliases",
        "menuRules",
        "last",
        "lastImages",
        "lastCutoff",
    )
    return {**header(day, cutoff, events), "events": events, **{k: case[k] for k in fields}}


def picture_name(eid, mime):
    if type(eid) is not int or eid < 1 or mime not in EXT:
        raise ValueError("invalid_image")
    return f"message-{eid}.{EXT[mime]}"


def package(snapshot_data, photos):
    """只把与事件对应、内容一致的附件写到根目录。"""
    d = copy.deepcopy(snapshot_data)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as z:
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
    payload = stream.getvalue()
    if len(payload) > MAX_SIZE:
        raise ValueError("too_large")
    return payload, sha(payload)


def verify(payload, expected_sha, expected_batch):
    """只在内存里读取本例格式，不解压到文件系统，不执行包里的内容。"""
    if len(payload) > MAX_SIZE or sha(payload) != expected_sha:
        raise ValueError("zip_hash_mismatch")
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        names = z.namelist()
        if len(set(names)) != len(names) or any(
            i.compress_type != zipfile.ZIP_STORED
            or i.flag_bits & 1
            or i.file_size != i.compress_size
            or stat.S_ISLNK(i.external_attr >> 16)
            for i in z.infolist()
        ):
            raise ValueError("unexpected_entry")
        expected = {"messages.json", "result-template.json"}
        if (
            not expected.issubset(names)
            or json.loads(z.read("result-template.json")) != EMPTY
        ):
            raise ValueError("bad_template")
        d = json.loads(z.read("messages.json"))
        events = copy.deepcopy(d["events"])
        for event in events:
            image = event["image"]
            if event["kind"] != "image":
                if image is not None:
                    raise ValueError("unexpected_image")
                continue
            if not image or not image.get("sha"):
                if not image or image.get("quality") != "missing" or "file" in image:
                    raise ValueError("missing_image_metadata")
                continue
            name = picture_name(event["id"], image["mime"])
            if image.pop("file", None) != name or name not in names:
                raise ValueError("missing_file")
            if sha(z.read(name)) != image["sha"]:
                raise ValueError("image_changed")
            expected.add(name)
        if set(names) != expected:
            raise ValueError("unexpected_file")
        batch = header(d["day"], d["cutoff"], events)
        if batch != expected_batch or any(d[k] != v for k, v in batch.items()):
            raise ValueError("batch_changed")
        return d
