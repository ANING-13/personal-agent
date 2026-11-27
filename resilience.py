# -*- coding: utf-8 -*-
"""
工具调用的健壮性层：错误分类 → 重试（指数退避 / Retry-After）→ 幂等缓存 → 审计日志。

设计核心是「先分类，再决定怎么办」——不是所有错误都该重试：

  · RETRYABLE（暂时性）：数据库锁、网络超时、限流 429（非配额耗尽）、
      408/425/500/502/503/504
      → 等一会儿再试大概率能成功；服务端给了 Retry-After 就按它等
  · PERMANENT（确定性）：鉴权失败、参数错误、表不存在、代码 bug、
      429 配额耗尽、501/505/511
      → 重试多少次结果都一样，立即失败，快速暴露问题

无法归类的一律当 PERMANENT：宁可快速失败，也不要盲目重试把问题放大
（比如对着一个写接口重试 3 次，可能造成 3 次重复写入）。

注意：错误分类解决「值不值得再试」，写操作的幂等性解决「再试安不安全」。
缓存只记录成功结果，救不了「服务端已处理但响应丢失」的重试——
写操作仍需幂等键/去重，不能只靠这一层。
"""
import hashlib
import json
import os
import random
import sqlite3
import threading
import time
from email.utils import parsedate_to_datetime

RETRYABLE = "retryable"
PERMANENT = "permanent"

# 可重试的 HTTP 状态码白名单。408/425 虽属 4xx，但协议语义允许重发；
# 501/505/511 虽属 5xx，但语义确定，重试无意义——不能对 5xx 一刀切。
_RETRYABLE_HTTP = frozenset({408, 425, 429, 500, 502, 503, 504})

# SQLite：BUSY/LOCKED 是锁竞争、IOERR 是 IO 抖动，值得重试；
# CANTOPEN 可能是路径写错（永久），按「未知就快速失败」的原则不重试。
_SQLITE_RETRYABLE_NAMES = ("SQLITE_BUSY", "SQLITE_LOCKED", "SQLITE_IOERR")
_SQLITE_RETRYABLE_PRIMARY = frozenset({5, 6, 10})   # BUSY / LOCKED / IOERR

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUDIT_PATH = os.path.join(_BASE_DIR, "logs", "audit.jsonl")

_lock = threading.Lock()
_cache = {}       # cache_key -> (写入时间戳, 结果)
_events = []      # 供 demo/测试查看本次进程内的执行事件


# ---------------------------------------------------------------- 错误分类

_oa_resolved = False
_oa = None


def _openai_module():
    """import openai 只做一次（首次 import 要近 3 秒，不能放在异常处理里反复付这个成本）。"""
    global _oa_resolved, _oa
    if not _oa_resolved:
        try:
            import openai
            _oa = openai
        except Exception:
            _oa = None
        _oa_resolved = True
    return _oa


def _quota_exhausted(exc: BaseException) -> bool:
    """429 有两种含义：请求太快（可重试）和配额/余额用完（重试白费）。

    openai SDK 3.x 的 exc.code 可能是 None，真正的码在 body["error"]["code"]。
    """
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return False
    err = body.get("error")
    if not isinstance(err, dict):
        err = body
    code = str(err.get("code") or err.get("type") or "").lower()
    return "insufficient_quota" in code or "billing" in code


def _classify_sqlite(exc: sqlite3.OperationalError) -> str:
    """SQLite 错误优先看结构化错误码（Python 3.11+），不要解析英文错误文案。"""
    name = getattr(exc, "sqlite_errorname", None)   # 如 SQLITE_BUSY / SQLITE_IOERR_READ
    if name:
        return RETRYABLE if name.startswith(_SQLITE_RETRYABLE_NAMES) else PERMANENT

    code = getattr(exc, "sqlite_errorcode", None)   # 可能是扩展码：主码在低 8 位
    if isinstance(code, int):
        return RETRYABLE if (code & 0xFF) in _SQLITE_RETRYABLE_PRIMARY else PERMANENT

    # 3.11 以下、或手工构造的异常（demo/测试）没有结构化码：回退到文本匹配
    msg = str(exc).lower()
    if any(k in msg for k in ("locked", "busy", "disk i/o")):
        return RETRYABLE
    return PERMANENT


def classify_error(exc: BaseException) -> str:
    """把一个异常归类成 RETRYABLE / PERMANENT。"""
    # 1) OpenAI SDK 的错误
    openai = _openai_module()
    if openai is not None:
        # 429 先拆开：限流可重试，配额耗尽重试无意义
        rate_limit = getattr(openai, "RateLimitError", None)
        if rate_limit is not None and isinstance(exc, rate_limit):
            return PERMANENT if _quota_exhausted(exc) else RETRYABLE
        for name in ("APITimeoutError", "APIConnectionError"):
            cls = getattr(openai, name, None)
            if cls is not None and isinstance(exc, cls):
                return RETRYABLE
        # 其余 HTTP 错误（含 InternalServerError）交给下面的状态码白名单，
        # 这样 501/505/511 不会被「>=500」一刀切地重试。
        for name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError",
                     "BadRequestError", "UnprocessableEntityError", "ConflictError"):
            cls = getattr(openai, name, None)
            if cls is not None and isinstance(exc, cls):
                return PERMANENT

    # 2) HTTP 状态码（httpx.HTTPStatusError / openai.APIStatusError 都带状态码）
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
    if isinstance(status, int):
        if status in _RETRYABLE_HTTP:
            return RETRYABLE
        if 400 <= status < 600:
            return PERMANENT

    # 3) 网络层
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return RETRYABLE

    # 4) SQLite
    if isinstance(exc, sqlite3.OperationalError):
        return _classify_sqlite(exc)
    if isinstance(exc, (sqlite3.IntegrityError, sqlite3.ProgrammingError)):
        return PERMANENT

    # 5) 不认识的错误：不重试
    return PERMANENT


def retry_after_seconds(exc: BaseException) -> float | None:
    """解析 429/503 响应里的 Retry-After（delta-seconds 或 HTTP-date）。

    解析不到返回 None，调用方回退到指数退避。
    """
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after")
    if raw is None:
        raw = headers.get("Retry-After")   # 普通 dict 是大小写敏感的
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))        # "120"
    except (TypeError, ValueError):
        pass
    try:
        # "Wed, 21 Oct 2015 07:28:00 GMT"：用绝对时间戳相减，避免时区换算
        return max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


# ---------------------------------------------------------------- 审计日志

def _audit(event: dict):
    """写一条 JSONL 审计记录（失败不影响主流程）。"""
    event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
    with _lock:
        _events.append(event)
        try:
            os.makedirs(os.path.dirname(AUDIT_PATH), exist_ok=True)
            with open(AUDIT_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass


def events():
    """返回本次进程内的所有执行事件（供 demo 展示）。"""
    return list(_events)


def clear_cache():
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------- 主入口

def _cache_key(name, args, kwargs):
    raw = json.dumps([name, repr(args), repr(kwargs)], ensure_ascii=False)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _error_result(name, kind, attempts, exc):
    """失败时返回给模型看的字符串——必须告诉它「为什么」和「接下来该怎么办」。"""
    if kind == RETRYABLE:
        return (f"[工具失败] {name}：暂时性错误，重试 {attempts} 次仍失败"
                f"（{type(exc).__name__}: {exc}）。可稍后再试，或换用别的工具。")
    return (f"[工具失败] {name}：确定性错误"
            f"（{type(exc).__name__}: {exc}）。重试无意义，请勿重复调用，"
            f"直接告知用户这个工具当前不可用。")


def _server_busy_result(name, seconds, exc):
    """服务端要求等待太久时直接返回——同步 sleep 会把 agent 主循环卡死。"""
    return (f"[工具失败] {name}：服务端要求约 {seconds:.0f} 秒后再试"
            f"（{type(exc).__name__}: {exc}）。超过本地等待上限，未继续重试；"
            f"请稍后再试，或换用别的工具。")


def call_with_retry(name, fn, *args,
                    max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=True,
                    max_retry_after=60.0,
                    use_cache=True, cache_ttl=300.0, raise_on_failure=False,
                    sleep=time.sleep, **kwargs):
    """带错误分类 / 指数退避 / 幂等缓存 / 审计日志的执行包装。

    Args:
        name: 工具名（审计日志 + 缓存键用）
        fn:   真正要执行的函数
        max_attempts: 最多尝试次数（含第一次）
        base_delay:   首次重试等待秒数，之后每次翻倍
        max_retry_after: 服务端 Retry-After 超过该秒数就放弃等待，直接返回失败
                         （避免一次工具调用把 agent 卡住几分钟）
        use_cache:    是否启用幂等缓存（同参数 N 秒内直接复用上次结果）
        raise_on_failure: True 则最终失败时抛异常（给需要降级处理的调用方用）
    """
    key = _cache_key(name, args, kwargs)
    if use_cache:
        with _lock:
            hit = _cache.get(key)
        if hit and (time.time() - hit[0]) < cache_ttl:
            _audit({"tool": name, "status": "cache_hit", "attempt": 0})
            return hit[1]

    attempt = 0
    while attempt < max_attempts:
        attempt += 1
        t0 = time.perf_counter()
        try:
            result = fn(*args, **kwargs)
            dur_ms = (time.perf_counter() - t0) * 1000
        except Exception as e:
            dur_ms = (time.perf_counter() - t0) * 1000   # 只计真正执行的耗时，不含分类/日志
            kind = classify_error(e)
            _audit({
                "tool": name, "status": "error", "error_kind": kind,
                "error": f"{type(e).__name__}: {e}", "attempt": attempt,
                "duration_ms": round(dur_ms, 1),
            })
            # 确定性错误：不浪费一次重试，立刻失败
            if kind == PERMANENT or attempt >= max_attempts:
                if raise_on_failure:
                    raise
                return _error_result(name, kind, attempt, e)

            # 服务端明确要求「N 秒后再来」：只能晚到，不能早到
            server_delay = retry_after_seconds(e)
            if server_delay is not None and server_delay > max_retry_after:
                if raise_on_failure:
                    raise
                return _server_busy_result(name, server_delay, e)
            if server_delay is not None:
                # 抖动只能加、不能减，否则还是会提前撞门
                delay = server_delay * (random.uniform(1.0, 1.2) if jitter else 1.0)
            else:
                delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
                if jitter:
                    delay *= random.uniform(0.5, 1.5)   # 抖动：避免多个客户端同时重试打爆下游
            sleep(delay)
            continue

        _audit({
            "tool": name, "status": "ok", "attempt": attempt,
            "duration_ms": round(dur_ms, 1),
        })
        if use_cache:
            with _lock:
                _cache[key] = (time.time(), result)
        return result

    raise AssertionError("unreachable")
