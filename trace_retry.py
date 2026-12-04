# -*- coding: utf-8 -*-
"""把 call_with_retry 的循环打印出来，看得见每一圈在干嘛。

关掉 jitter（随机抖动）+ 把 sleep 换成打印，这样延迟是纯公式算出来的。
"""
import sqlite3
import resilience as R


def fake_sleep(d):
    print(f"         ↓ 睡 {d:.2f} 秒后重试")


def make_flaky(fail_times, exc):
    state = {"n": 0}

    def fn():
        state["n"] += 1
        print(f"      ▶ 第 {state['n']} 次执行 fn()")
        if state["n"] <= fail_times:
            raise exc
        print("      ✓ fn() 成功返回")
        return f"结果(第{state['n']}次)"
    return fn


print("=" * 62)
print("① 失败 2 次后成功：看 attempt 怎么加、delay 怎么翻倍")
print("=" * 62)
R.call_with_retry(
    "demo", make_flaky(2, sqlite3.OperationalError("database is locked")),
    max_attempts=5, base_delay=1.0, jitter=False, use_cache=False,
    sleep=fake_sleep,
)

print()
print("=" * 62)
print("② 延迟有上限：base=1,max=8，看第 5 次为什么不再翻倍")
print("=" * 62)
print("   公式：delay = min(max_delay, base_delay * 2^(attempt-1))")
for attempt in range(1, 6):
    raw = 1.0 * (2 ** (attempt - 1))
    print(f"   第{attempt}次失败后：min(8, 1*2^{attempt - 1}) = min(8, {raw:g}) = {min(8, raw):g} 秒")

print()
print("=" * 62)
print("③ 确定性错误：第 1 次就返回，循环根本没转第二圈")
print("=" * 62)
R.call_with_retry(
    "demo2", make_flaky(9, sqlite3.OperationalError("no such table: songs")),
    max_attempts=5, base_delay=1.0, jitter=False, use_cache=False,
    sleep=fake_sleep,
)
