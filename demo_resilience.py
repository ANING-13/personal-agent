# -*- coding: utf-8 -*-
"""离线验证健壮性层：错误分类 / 重试退避 / 确定性错误快速失败 / 幂等缓存。

不需要 LLM，秒级跑完：python -X utf8 demo_resilience.py
"""
import sqlite3
import resilience as R

calls = {"n": 0}


def flaky():
    """前两次抛「数据库被锁」，第三次成功——模拟暂时性抖动。"""
    calls["n"] += 1
    if calls["n"] <= 2:
        raise sqlite3.OperationalError("database is locked")
    return "查到 3 首歌"


def broken():
    """每次都抛「表不存在」——确定性错误，重试无意义。"""
    calls["n"] += 1
    raise sqlite3.OperationalError("no such table: songs")


def always_down():
    """一直暂时性失败，验证重试耗尽后的返回。"""
    calls["n"] += 1
    raise TimeoutError("read timed out")


if __name__ == "__main__":
    R.clear_cache()

    print("=" * 66)
    print("① 暂时性错误：重试后成功")
    calls["n"] = 0
    out = R.call_with_retry("flaky_tool", flaky, base_delay=0.01)
    print(f"   结果：{out}")
    print(f"   实际执行次数：{calls['n']}（期望 3：失败 → 失败 → 成功）")

    print("=" * 66)
    print("② 确定性错误：不重试，立即失败")
    calls["n"] = 0
    out = R.call_with_retry("broken_tool", broken, base_delay=0.01)
    print(f"   结果：{out}")
    print(f"   实际执行次数：{calls['n']}（期望 1：重试也没用，直接放弃）")

    print("=" * 66)
    print("③ 暂时性错误但重试耗尽")
    calls["n"] = 0
    out = R.call_with_retry("down_tool", always_down, max_attempts=3, base_delay=0.01)
    print(f"   结果：{out}")
    print(f"   实际执行次数：{calls['n']}（期望 3：用满了 max_attempts）")

    print("=" * 66)
    print("④ 幂等缓存：同参数第二次不走函数")
    R.clear_cache()
    calls["n"] = 0
    a = R.call_with_retry("most_played", flaky, base_delay=0.01)
    n_first = calls["n"]
    b = R.call_with_retry("most_played", flaky, base_delay=0.01)   # 同参数
    print(f"   第一次：{a}（执行 {n_first} 次）")
    print(f"   第二次：{b}（累计执行仍 {calls['n']} 次 → 命中缓存，没有重复执行）")

    print("=" * 66)
    print("⑤ 审计日志（每次尝试都留痕）")
    for e in R.events():
        kind = f" [{e['error_kind']}]" if e.get("error_kind") else ""
        err = f" {e['error']}" if e.get("error") else ""
        print(f"   {e['tool']:<12} {e['status']:<9} 第{e['attempt']}次"
              f"{e.get('duration_ms', 0):>7.1f}ms{kind}{err}")
    print(f"\n   日志文件：{R.AUDIT_PATH}")
