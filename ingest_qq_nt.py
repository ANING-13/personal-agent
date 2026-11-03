# -*- coding: utf-8 -*-
"""
从 QQ NT 本地数据库直接解密并导入聊天记录（私聊 + 群聊）到 kb.db 的 messages 表。

背景：新版 QQ(NT) 没有「导出消息记录」功能，聊天记录存在本地 SQLCipher 加密库。
本脚本走「解密 → 解析」全自动链路，不再需要手动导出 txt：

  1. 密钥存在 .env 的 QQ_DB_KEY（通过内存调试提取，见 _qq_tools/README.md）
  2. nt_msg.db / profile_info.db / group_info.db 都是「1024 字节头 + SQLCipher(4096 页)」
  3. 剥掉 1024 字节头后，用 sqlcipher3 + 同一套 PRAGMA 解密
  4. 从 profile_info.db 取 QQ号→备注/网名，从 group_info.db 取 群号→群名
  5. 解析 40800 protobuf 提取纯文本，写入 messages 表

依赖：pip install sqlcipher3 python-dotenv
用法：python ingest_qq_nt.py   （在项目根目录运行）
"""
import os
import datetime
import sqlite3
from dotenv import load_dotenv
from sqlcipher3 import dbapi2 as sqlcipher

load_dotenv()

DB_PATH = "kb.db"
QQ_DB_DIR = os.environ["QQ_DB_DIR"]        # QQ 数据目录（含 nt_msg.db 等）
QQ_DB_KEY = os.environ["QQ_DB_KEY"]        # 16 字节 ASCII 密钥（敏感，勿提交）
QQ_SELF   = os.environ.get("QQ_SELF", "")  # 自己的 QQ 号，用于标记「我」

HEADER_LEN = 1024                          # QQ NT 自定义头长度


# ---- SQLCipher 解密（PRAGMA 顺序不能乱）----
def _decrypt(path):
    conn = sqlcipher.connect(path)
    cur = conn.cursor()
    cur.execute("PRAGMA cipher_page_size = 4096;")
    cur.execute("PRAGMA key = '%s';" % QQ_DB_KEY)
    cur.execute("PRAGMA kdf_iter = 4000;")
    cur.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1;")
    cur.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512;")
    return conn, cur


def _strip_header(name):
    """源库剥掉 1024 字节头 → 写到 _qq_tools/ 下的临时文件，返回路径。"""
    os.makedirs("_qq_tools", exist_ok=True)
    src = os.path.join(QQ_DB_DIR, name)
    dst = os.path.join("_qq_tools", name.replace(".db", "_clear.db"))
    with open(src, "rb") as f:
        data = f.read()
    with open(dst, "wb") as f:
        f.write(data[HEADER_LEN:])
    return dst


# ---- protobuf 文本提取（40800 列，field 45101 = 文本段）----
def _read_varint(buf, i):
    """读一个 varint，越界返回 (None, i)。"""
    r, s = 0, 0
    while i < len(buf):
        b = buf[i]
        i += 1
        r |= (b & 0x7F) << s
        if not (b & 0x80):
            return r, i
        s += 7
    return None, i


def extract_texts(blob):
    """从 40800 的 protobuf 里递归抽出所有 field 45101 的文本段（best-effort）。"""
    if not isinstance(blob, (bytes, bytearray)):
        return []
    buf = bytes(blob)
    texts = []

    def walk(b, depth=0):
        i = 0
        while i < len(b):
            tag, i = _read_varint(b, i)
            if tag is None:
                break
            fn, wt = tag >> 3, tag & 7
            if wt == 0:
                _, i = _read_varint(b, i)
            elif wt == 1:
                i += 8
            elif wt == 2:
                ln, i = _read_varint(b, i)
                if ln is None or i + ln > len(b):
                    break
                val = b[i:i + ln]
                i += ln
                if fn == 45101:
                    texts.append(val.decode("utf-8", errors="replace"))
                elif depth < 8:
                    walk(val, depth + 1)
            elif wt == 5:
                i += 4
            else:
                break

    try:
        walk(buf)
    except (IndexError, ValueError):
        pass  # 损坏/截断的 protobuf：能抽多少算多少
    return texts


# ---- 名称映射：QQ号→名称（备注优先，其次网名），群号→群名 ----
def build_name_maps():
    qq2name = {}
    pconn, pcur = _decrypt(_strip_header("profile_info.db"))
    for qq, remark, nick in pcur.execute(
            'SELECT "1002", "20009", "20002" FROM "profile_info_v2"'):
        name = (remark or "").strip() or (nick or "").strip()
        if name and qq is not None:
            qq2name[str(qq)] = name
    pconn.close()

    group2name = {}
    gconn, gcur = _decrypt(_strip_header("group_info.db"))
    for gid, gname in gcur.execute(
            'SELECT "60001", "60007" FROM "group_detail_info_ver1"'):
        if gname and gid is not None:
            group2name[str(gid)] = gname
    gconn.close()
    return qq2name, group2name


def _sender_name(qq2name, qq):
    if qq is None:
        return ""
    qq = str(qq)
    if qq == QQ_SELF:
        return "我"
    return qq2name.get(qq, qq)


def _ts2str(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def ingest():
    qq2name, group2name = build_name_maps()
    print(f"映射：好友/联系人 {len(qq2name)} 个，群 {len(group2name)} 个")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            msg_id        INTEGER PRIMARY KEY AUTOINCREMENT,
            source        TEXT,
            chat_partner  TEXT,
            sender        TEXT,
            sender_id     TEXT,
            content       TEXT,
            msg_time      TEXT
        )
    """)
    # 幂等：清掉上次导入的 qq_nt 数据再重导
    cur.execute("DELETE FROM messages WHERE source LIKE 'qq_nt%'")

    nconn, ncur = _decrypt(_strip_header("nt_msg.db"))
    n_c2c = n_group = 0

    def _insert(kind, partner, sender_qq, content, ts):
        sender = _sender_name(qq2name, sender_qq)
        cur.execute(
            "INSERT INTO messages (source, chat_partner, sender, sender_id, content, msg_time) "
            "VALUES (?,?,?,?,?,?)",
            (kind, partner, sender, str(sender_qq or ""), content, _ts2str(ts)),
        )

    # 私聊：40033=发送者QQ，40030=对方QQ
    for sender_qq, peer_qq, ts, blob in ncur.execute(
            'SELECT "40033","40030","40050","40800" FROM "c2c_msg_table" '
            'WHERE "40800" IS NOT NULL'):
        content = " ".join(t.strip() for t in extract_texts(blob) if t.strip())
        if not content:
            continue
        partner = qq2name.get(str(peer_qq), str(peer_qq))
        _insert("qq_nt_c2c", partner, sender_qq, content, ts)
        n_c2c += 1

    # 群聊：40033=发送者QQ，40030=群号
    for sender_qq, group_qq, ts, blob in ncur.execute(
            'SELECT "40033","40030","40050","40800" FROM "group_msg_table" '
            'WHERE "40800" IS NOT NULL'):
        content = " ".join(t.strip() for t in extract_texts(blob) if t.strip())
        if not content:
            continue
        partner = group2name.get(str(group_qq), str(group_qq))
        _insert("qq_nt_group", partner, sender_qq, content, ts)
        n_group += 1
    nconn.close()

    conn.commit()
    total = cur.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"✅ 导入完成：私聊 {n_c2c} 条 + 群聊 {n_group} 条 = {n_c2c + n_group} 条；"
          f"messages 表共 {total} 条")

    print("\n最近样例：")
    for partner, sender, content, t in cur.execute(
            "SELECT chat_partner, sender, content, msg_time FROM messages "
            "WHERE source LIKE 'qq_nt%' ORDER BY msg_time DESC LIMIT 8"):
        print(f"  [{t}] {sender} @ {partner}: {content[:45]}")
    conn.close()


if __name__ == "__main__":
    ingest()
