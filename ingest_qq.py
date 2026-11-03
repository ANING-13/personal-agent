# -*- coding: utf-8 -*-
"""
inbox 半自动模式：把 QQ 聊天记录（txt 导出）入库。

流程：
  1. 你手动导出 QQ 聊天记录为 txt，丢进 inbox/（见 inbox/README.md）
  2. 运行本脚本：扫描 inbox/*.txt，解析成结构化消息，写入 SQLite 的 messages 表
  3. 处理完的 txt 移到 inbox/processed/（下次不会再重复入库）

QQ txt 格式（官方「导出消息记录」）：
  - 开头几行是文件头（消息分组 / 消息对象）
  - 每条消息由一行「时间 昵称(QQ号)」开头，后面跟消息内容（可能多行）
  - 图片/表情/语音只留占位符 [图片] [表情]
  - 解析关键：以「时间行」作为消息分隔符，不能按空行切（消息内容本身会换行）
"""
import os
import re
import sqlite3

DB = "kb.db"           # 多源共用同一个库，agent 统一查
INBOX = "inbox"
DONE = os.path.join(INBOX, "processed")

# 时间行：2026-09-15 20:30:12 张三(123456789)
TIME_RE = re.compile(r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}:\d{2})\s+(.+)$")
# 拆「昵称 + (QQ号 / <邮箱>)」；括号里是纯数字或含 @ 才算 id，否则整体当昵称
SENDER_RE = re.compile(r"^(.*?)\s*[(（<](.*?)[)）>]\s*$")


def split_sender(s):
    m = SENDER_RE.match(s)
    if m:
        inner = m.group(2)
        if inner and (inner.isdigit() or "@" in inner):
            return m.group(1).strip(), inner
    return s, None


def parse_qq_txt(path):
    """解析一个 QQ 导出 txt → (chat_partner, [消息 dict])"""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()

    msgs, cur, chat_partner = [], None, None
    for raw in lines:
        line = raw.strip()
        if line.startswith("消息对象"):          # 文件头：消息对象:张三
            chat_partner = line.split(":", 1)[-1].strip() or None
        m = TIME_RE.match(line)
        if m:                                   # 命中时间行 → 新消息开始
            if cur:
                msgs.append(cur)
            ts, sender_raw = m.group(1), m.group(2).strip()
            sender, sender_id = split_sender(sender_raw)
            cur = {"time": ts, "sender": sender, "sender_id": sender_id, "content": []}
        elif cur:                               # 时间行之后的行 → 消息内容
            cur["content"].append(line)
    if cur:
        msgs.append(cur)
    for m in msgs:
        m["content"] = "\n".join(m["content"]).strip()
    return chat_partner, msgs


def main():
    if not os.path.isdir(INBOX):
        print(f"没有 {INBOX}/ 目录，请先建目录并放入 QQ 导出的 txt")
        return
    os.makedirs(DONE, exist_ok=True)

    txts = [f for f in os.listdir(INBOX) if f.lower().endswith(".txt")]
    if not txts:
        print(f"{INBOX}/ 里没有 txt。先去 PC QQ 导出聊天记录丢进来（见 inbox/README.md）")
        return

    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            msg_id        INTEGER PRIMARY KEY AUTOINCREMENT,
            source        TEXT,   -- 来源文件名
            chat_partner  TEXT,   -- 聊天对象（好友/群名）
            sender        TEXT,   -- 发送者昵称
            sender_id     TEXT,   -- QQ 号 / 邮箱
            content       TEXT,   -- 消息内容
            msg_time      TEXT    -- 发送时间（原样存，可字符串排序）
        )
    """)

    for fn in txts:
        path = os.path.join(INBOX, fn)
        partner, msgs = parse_qq_txt(path)
        if not msgs:
            print(f"⚠️ {fn} 没解析出消息（格式可能不对），跳过")
            continue
        partner = partner or os.path.splitext(fn)[0]   # 文件头没有就用文件名
        for m in msgs:
            cur.execute(
                "INSERT INTO messages (source, chat_partner, sender, sender_id, content, msg_time) "
                "VALUES (?,?,?,?,?,?)",
                (fn, partner, m["sender"], m["sender_id"], m["content"], m["time"]),
            )
        conn.commit()
        os.replace(path, os.path.join(DONE, fn))       # 移走，避免重复入库
        print(f"✅ {fn}：{len(msgs)} 条消息入库（对象：{partner}）→ 已移到 processed/")

    n = cur.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"\nmessages 表共 {n} 条消息")
    conn.close()


if __name__ == "__main__":
    main()
