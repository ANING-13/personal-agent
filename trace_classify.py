# -*- coding: utf-8 -*-
"""把 classify_error 的判断结果全部打出来，看规则表实际怎么工作。"""
import sqlite3

import resilience as R

cases = []


def add(desc, exc):
    cases.append((desc, exc))


# —— SQLite 一类 ——
add("数据库被锁", sqlite3.OperationalError("database is locked"))
add("数据库忙", sqlite3.OperationalError("database is busy"))
add("表不存在", sqlite3.OperationalError("no such table: songs"))
add("SQL 语法错", sqlite3.OperationalError("near 'SELEC': syntax error"))
add("唯一约束冲突", sqlite3.IntegrityError("UNIQUE constraint failed: songs.id"))
add("用错 API", sqlite3.ProgrammingError("Cannot operate on a closed database"))

# —— 网络 / 超时 ——
add("读超时", TimeoutError("read timed out"))
add("连接失败", ConnectionError("connection reset by peer"))

# —— 我们自己的 bug ——
add("类型错误(代码bug)", TypeError("unsupported operand type"))
add("值错误(代码bug)", ValueError("invalid literal"))

# —— OpenAI SDK 的 HTTP 错误（真的构造出来）——
try:
    import httpx
    import openai

    def http_err(cls, code):
        req = httpx.Request("POST", "https://api.deepseek.com")
        resp = httpx.Response(code, request=req)
        return cls(f"HTTP {code}", response=resp, body=None)

    add("限流 429", http_err(openai.RateLimitError, 429))
    add("服务端 500", http_err(openai.InternalServerError, 500))
    add("鉴权失败 401", http_err(openai.AuthenticationError, 401))
    add("请求错误 400", http_err(openai.BadRequestError, 400))
    print("（openai 异常构造成功，下面包含 HTTP 类用例）\n")
except Exception as e:
    print(f"（构造 openai 异常失败：{e}，跳过 HTTP 用例）\n")

print(f"{'场景':<20}{'异常':<34}{'归类'}")
print("-" * 76)
for desc, exc in cases:
    kind = R.classify_error(exc)
    name = type(exc).__name__
    mark = "↻ 可重试" if kind == R.RETRYABLE else "✗ 不重试"
    print(f"{desc:<20}{name:<34}{mark}")
