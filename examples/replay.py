"""用虚构的面包团购回放两屏变化。直接运行只在内存中处理。"""

import argparse
import datetime as dt
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from handoff import TZ, frame, header, init, package, receive, snapshot, verify
from wechat_rows import Row, additions, clean, overlap, person_key

HERE = Path(__file__).resolve().parent


def load_case():
    return json.loads((HERE / "messages.json").read_text(encoding="utf-8"))


def simulate(case):
    # A/B/C/D 只用于构造虚构的头像和昵称特征，模拟一次本地运行。
    secret = secrets.token_bytes(32)

    def screen(events):
        rows = []
        y = 200
        for event in events:
            label = event["sender"].encode("utf-8")
            who = person_key(secret, b"avatar-" + label, b"name-" + label)
            text = clean(event["text"])
            height = 140 if text == "[图片]" else 80
            rows.append(Row(text, y, height, who))
            y += height
        return rows

    old_events = [e for e in case["events"] if e["time"] < case["lastCutoff"]]
    current = case["events"][len(old_events) - 2 :]
    old, new = screen(old_events), screen(current)
    fresh, gap = additions(old, new, screen(current))
    if gap or not fresh or len(old) + len(fresh) != len(case["events"]):
        raise ValueError("unexpected_demo_screen")
    print(f"两屏重叠 {overlap(old, new)} 行，新增 {len(fresh)} 行。")

    photos = {}  # 示例中的 46 号图片在采集端就已缺失
    with closing(sqlite3.connect(":memory:")) as db:
        init(db)
        run = secrets.token_hex(6)
        for seq, (event, row) in enumerate(zip(case["events"], old + fresh), 1):
            # 回放保留历史编号和观察时间。正常接收时由 SQLite 分配整数 id。
            at = dt.datetime.fromisoformat(case["day"] + "T" + event["time"])
            line = frame(row, run, seq, int(at.replace(tzinfo=TZ).timestamp()), gap)
            for _ in range(2 if event["id"] == 41 else 1):
                # 以函数调用代替 Unix socket，模拟 41 号消息因确认丢失而重送。
                ack = receive(db, line, replay_id=event["id"], basis=event["timeBasis"])
                if ack != b"ok\n":
                    raise ValueError("keep_queued")
        data = snapshot(db, case, photos)

    info = header(data["day"], data["cutoff"], data["events"])
    payload, checksum = package(data, photos)
    received = verify(payload, checksum, info)
    ids = [e["id"] for e in received["events"]]
    if ids != [e["id"] for e in case["events"]]:
        raise ValueError("incorrect_trace")
    print(f"41 号重送一次。{data['cutoff']} 整批编号按时间排列为 {ids}。")
    change = next(e for e in received["events"] if e["id"] == 41)
    print(f"41 号到达图文包，发言人代号 {change['sender']}，正文「{change['text']}」。")
    print(f"ZIP 校验通过，SHA-256 为 {checksum}。")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save", action="store_true", help="另存虚构图文包，不覆盖已有文件"
    )
    args = parser.parse_args()
    payload = simulate(load_case())
    if args.save:
        path = HERE / "demo-batch.zip"
        try:
            with path.open("xb") as f:
                f.write(payload)
        except FileExistsError:
            parser.error("demo-batch.zip 已存在，未覆盖。")
        print(f"已写入 {path.name}，不包含参考答案。")


if __name__ == "__main__":
    main()
