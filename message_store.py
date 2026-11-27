# -*- coding: utf-8 -*-
"""
messages 表的共享写入逻辑：用稳定业务指纹 msg_uid 做幂等去重。

为什么需要：
  msg_id 是 AUTOINCREMENT 代理键，同一条消息重复导入就会生成新行。
  msg_uid 由业务字段（对象 / 发送者 / 时间 / 内容 + 同批内出现序号）哈希得到，
  同一个导入单元重跑时会落到同一组 uid，被 UNIQUE 索引挡掉（INSERT OR IGNORE）。

为什么要「出现序号」：
  同一个人在同一秒发两条「哈哈哈」是合法的两条消息，不能因为字段相同就合并；
  序号让同批内的相同字段彼此区分，又能在重复导入时与原批次一一对应。
  注意：每个独立导入单元（一个 txt 文件 / 一次全量导入）要新建一个 MessageWriter，
  序号才会从 1 重新开始，跨文件重叠的消息才能命中同一个 uid。
"""
import hashlib
import sqlite3

_SEP = "\x1f"   # 单元分隔符：聊天内容里几乎不会出现，避免拼接歧义


def make_uid(partner, sender, sender_id, msg_time, content, occurrence=1) -> str:
    """生成稳定指纹。发送者优先用 QQ 号等稳定 ID，昵称可能被改。"""
    sender_key = sender_id or sender or ""
    raw = _SEP.join((
        partner or "", sender_key, msg_time or "", content or "", str(occurrence),
    ))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def ensure_schema(conn: sqlite3.Connection) -> dict:
    """建表 / 迁移旧库 / 回填 msg_uid / 建唯一索引。返回统计信息。

    可重复执行：已有 msg_uid 的行不覆盖，只补 NULL 的行。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            msg_id        INTEGER PRIMARY KEY AUTOINCREMENT,
            source        TEXT,   -- 来源文件名 / 导入通道
            chat_partner  TEXT,   -- 聊天对象（好友/群名）
            sender        TEXT,   -- 发送者昵称
            sender_id     TEXT,   -- QQ 号 / 邮箱（稳定 ID）
            content       TEXT,   -- 消息内容
            msg_time      TEXT,   -- 发送时间（原样存，可字符串排序）
            msg_uid       TEXT    -- 去重指纹（唯一索引）
        )
    """)

    cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    if "msg_uid" not in cols:                          # 旧库迁移
        conn.execute("ALTER TABLE messages ADD COLUMN msg_uid TEXT")

    # 回填历史行：按 msg_id 顺序给「同字段组」编号，规则与导入时一致
    rows = conn.execute(
        "SELECT msg_id, chat_partner, sender, sender_id, msg_time, content, msg_uid "
        "FROM messages ORDER BY msg_id"
    ).fetchall()
    seen, to_fill = {}, []
    for msg_id, partner, sender, sender_id, msg_time, content, uid in rows:
        key = (partner or "", sender_id or sender or "", msg_time or "", content or "")
        seen[key] = seen.get(key, 0) + 1
        if uid is None:
            to_fill.append((make_uid(partner, sender, sender_id, msg_time, content,
                                     seen[key]), msg_id))
    if to_fill:
        conn.executemany("UPDATE messages SET msg_uid=? WHERE msg_id=?", to_fill)

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_uid ON messages(msg_uid)")
    conn.commit()
    return {"backfilled": len(to_fill)}


class MessageWriter:
    """一个导入批次内复用；负责计算 occurrence 并做 INSERT OR IGNORE。"""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._seen = {}
        self.inserted = 0
        self.skipped = 0

    def add(self, source, partner, sender, sender_id, content, msg_time) -> bool:
        """写一条。返回 True=新插入，False=命中已有 uid（重复，已跳过）。"""
        key = (partner or "", sender_id or sender or "", msg_time or "", content or "")
        n = self._seen.get(key, 0) + 1
        self._seen[key] = n
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO messages "
            "(source, chat_partner, sender, sender_id, content, msg_time, msg_uid) "
            "VALUES (?,?,?,?,?,?,?)",
            (source, partner, sender, sender_id, content, msg_time,
             make_uid(partner, sender, sender_id, msg_time, content, n)),
        )
        if cur.rowcount:
            self.inserted += 1
            return True
        self.skipped += 1
        return False
