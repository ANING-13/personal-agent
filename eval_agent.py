# -*- coding: utf-8 -*-
"""
agent 级评测：工具调用准确率 + 参数准确率 + 平均步数 + 任务成功率。

任务成功率分两种方法：
  · 确定性问题 → 规则匹配（答案里要有 expect_answer 里的关键子串）
  · 模糊问题   → LLM 当裁判（DeepSeek 拿「问题 + 回答 + 参考答案要点」判对错）

和 evaluate.py（检索层 Recall/MRR）的区别：evaluate.py 测向量检索本身，本脚本测整个 agent。
"""
import json
import os
import uuid

from dotenv import load_dotenv
from openai import OpenAI

from agent import get_agent  # 复用 agent.py 里的 Agent（含 checkpoint）

agent = get_agent()

load_dotenv()

_judge = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")


def _tool_calls(result):
    """从 invoke 结果里抽出所有被调用的 (工具名, 参数) 列表。"""
    out = []
    for m in result["messages"]:
        if m.type == "ai" and m.tool_calls:
            for tc in m.tool_calls:
                out.append((tc["name"], tc.get("args", {})))
    return out


def _final_answer(result):
    """最后一个不带工具调用的 AI 消息内容，即 agent 的最终回答。"""
    for m in reversed(result["messages"]):
        if m.type == "ai" and not m.tool_calls:
            return m.content or ""
    return ""


def _llm_judge(question, answer, reference):
    """用 LLM 判断答案对不对，返回 (correct, reason)。"""
    prompt = (
        "你是评测裁判，判断一个个人知识库 agent 的回答是否正确。\n\n"
        f"问题：{question}\n"
        f"Agent 的回答：{answer}\n"
        f"参考答案要点：{reference}\n\n"
        "判断标准：关键事实是否与参考答案要点一致；有没有编造（说了要点里没有且明显错误的东西）；有没有答非所问。\n"
        '只输出 JSON：{"correct": true 或 false, "reason": "一句话理由"}'
    )
    try:
        resp = _judge.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0,
        )
        data = json.loads(resp.choices[0].message.content)
        c = data.get("correct")
        hit = c if isinstance(c, bool) else str(c).lower() == "true"
        return hit, data.get("reason", "")
    except Exception as e:
        return False, f"裁判出错：{e}"


def main(path="agent_eval.json"):
    items = json.load(open(path, encoding="utf-8"))
    n = len(items)
    tool_ok = arg_ok = ans_ok = ans_tested = 0
    total_steps = 0
    judged = []  # (问题, correct, reason)

    print(f"{'问题':<22}{'期望工具':<16}{'实际调用':<30}{'工具':<4}{'参数':<4}{'答案'}")
    print("-" * 96)
    for it in items:
        q = it["question"]
        expect = it["expect_tool"]
        expect_arg = it.get("expect_arg")
        expect_ans = it.get("expect_answer")
        reference = it.get("reference")

        result = agent.invoke(
            {"messages": [("user", q)]},
            {"configurable": {"thread_id": str(uuid.uuid4())}},
        )
        called = _tool_calls(result)
        names = [c[0] for c in called]

        hit_tool = expect in names
        hit_arg = any(expect_arg in str(a) for _, a in called) if expect_arg else True

        hit_ans = None
        if expect_ans:
            ans = _final_answer(result)
            hit_ans = any(e in ans for e in expect_ans)
        elif reference:
            ans = _final_answer(result)
            hit_ans, reason = _llm_judge(q, ans, reference)
            judged.append((q, hit_ans, reason))

        if hit_ans is not None:
            ans_tested += 1
            if hit_ans:
                ans_ok += 1
        tool_ok += hit_tool
        arg_ok += hit_arg
        total_steps += len(called)

        f_tool = "✓" if hit_tool else "✗"
        f_arg = "✓" if hit_arg else "✗"
        f_ans = ("✓" if hit_ans else "✗") if hit_ans is not None else "-"
        print(f"{q:<22}{expect:<16}{str(names):<30}{f_tool:<4}{f_arg:<4}{f_ans}")

    print("-" * 96)
    n_rule = sum(1 for i in items if i.get("expect_answer"))
    n_llm = sum(1 for i in items if i.get("reference"))
    print(f"工具调用准确率：{tool_ok}/{n} = {tool_ok/n:.1%}")
    print(f"参数准确率：    {arg_ok}/{n} = {arg_ok/n:.1%}")
    print(f"平均步数：      {total_steps/n:.2f}")
    print(f"任务成功率：    {ans_ok}/{ans_tested} = {ans_ok/ans_tested:.1%}"
          f"（规则 {n_rule} 题 + LLM 裁判 {n_llm} 题）")

    if judged:
        print("\n=== LLM 裁判详情（模糊题）===")
        for q, ok, reason in judged:
            print(f"  {'✓' if ok else '✗'} {q} → {reason}")


if __name__ == "__main__":
    main()
