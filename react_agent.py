"""
LangGraph ReAct Agent —— 带 LLM，自主决定是否调用博查联网搜索

架构：
    LLM(deepseek-v4-pro via 博查 Model API)  <-->  博查 Web Search 工具
              ^                                        |
              |_______ ToolNode 执行工具，结果回传 LLM _|

特点：
  - 用 @tool 把博查搜索注册为标准 LangChain 工具
  - 用 create_react_agent 构造完整 ReAct 循环（模型 ↔ 工具）
  - LLM 默认走博查 Model API（同一个 BOCHA_API_KEY，OpenAI 兼容格式）
  - 可用环境变量切换到任意 OpenAI 兼容服务（见 .env.example）

运行：
    .venv/Scripts/python.exe react_agent.py "查询 2026 年 langgraph 最新版本"

注意：博查 Model API 需要账户有大模型额度（与 Web Search 额度分开）。
      若返回 403 "not enough money"，去开放平台充值或换 KEY。
"""

from __future__ import annotations

import os
import sys

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver

from bocha_search import (
    _load_dotenv, bocha_web_search, extract_pages, extract_images, extract_videos, format_results,
)

_load_dotenv()


# ---------- 1. 用 @tool 注册博查搜索 ----------
@tool
def bocha_search(query: str, freshness: str = "noLimit", count: int = 10) -> str:
    """全网搜索实时信息（中文优化）。

    当用户的问题涉及最新消息、事实核查、具体数据、新闻、产品价格、
    外部网页内容，或你不确定/知识可能过期时，必须调用此工具联网搜索，
    而不是凭记忆回答。返回带来源链接的搜索结果。

    Args:
        query: 搜索关键词或自然语言问题，尽量具体
        freshness: 搜索时间范围，非必填。可选 noLimit（不限，默认）、oneDay（一天内）、
            oneWeek（一周内）、oneMonth（一个月内）、oneYear（一年内）；
            也支持单个日期（如 2025-04-06）或日期范围（如 2025-01-01..2025-04-06）。
            推荐使用 noLimit，由搜索算法自动改写时间范围；指定范围可能导致没有相关结果。
        count: 返回结果数量，非必填，取值范围 1–50，默认 10。
            实际返回数量可能小于指定值，单次最多返回 50 条。
    """
    raw = bocha_web_search(query, count=count, summary=True, freshness=freshness)
    pages = extract_pages(raw)
    images = extract_images(raw)
    videos = extract_videos(raw)
    print(f"\n      [工具调用] bocha_search(query={query!r}, freshness={freshness!r}, count={count}) -> 网页{len(pages)}/图片{len(images)}/视频{len(videos)}\n")
    return format_results(query, pages, images, videos)


# ---------- 2. 构造 LLM（默认博查 Model API，可切换） ----------
def build_llm() -> ChatOpenAI:
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("BOCHA_API_KEY", "")
    if not api_key or api_key.lower().startswith("your-"):
        raise RuntimeError("缺少 LLM 密钥：请设置 LLM_API_KEY 或 BOCHA_API_KEY")

    base_url = os.environ.get("LLM_BASE_URL", "https://api.bocha.cn/v1")
    model = os.environ.get("LLM_MODEL", "deepseek-v4-flash")

    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=0,
        timeout=120,
        max_retries=1,
        streaming=False,  # 关闭流式输出
    )


# ---------- 3. 构造 ReAct agent ----------
SYSTEM_PROMPT = (
    "你是一个配备联网搜索能力的助手。回答时效性问题、事实、新闻、数据类问题时，"
    "在调用 bocha_search 工具之前，深入识别用户意图，搜索关键词或自然语言问题，尽量具体。"
    "调用 bocha_search 工具获取最新信息，再基于搜索结果作答，并注明来源链接。"
    "对于简单的寒暄或纯逻辑推理，可以直接回答而不调用工具。"
    "\n决定调用 bocha_search 时，需要注意以下几点：\n"
    "1、状态评估：LLM 分析返回结果，自主评估其完整性与准确性，识别矛盾点或信息缺口。\n"
    "2、策略制定：基于评估结果，决策是否需要追加搜索。若需要，则生成更具针对性的长尾搜索指令进行调用工具。\n"
    "3、循环终止：当信息满足覆盖率要求，自动停止探索。\n"
    "4、整合报告：对全量高质量信息进行去重、校对，生成最终研究报告。\n"
    "5、针对一轮对话同一个工具最多调用3次，超出的话直接基于目前工具信息返回回答。"
    "例如：第一轮提问，调用同一个工具可以是一次、两次、三次。"
    "第二轮提问，调用同一个工具可以是一次、两次、三次，和上一轮没有关系。"
)


def build_agent():
    llm = build_llm()

    # 控制循环轮数：模型最多被调用 5 次（= 最多 5 轮 ReAct）
    # exit_behavior="end"：到限后优雅跳到 END，注入一条说明消息，不抛异常
    limiter = ModelCallLimitMiddleware(
        run_limit=5,
        exit_behavior="end",
    )

    agent = create_agent(
        model=llm,
        tools=[bocha_search],
        system_prompt=SYSTEM_PROMPT,
        checkpointer=MemorySaver(),
        middleware=[limiter],
    )
    return agent


# ---------- 4. 运行 ----------
if __name__ == "__main__":
    question = sys.argv[1] if len(sys.argv) > 1 else "今天有什么关于 LangGraph 的最新消息？"

    try:
        agent = build_agent()
    except RuntimeError as exc:
        print(f"\n[配置提示]\n{exc}\n")
        sys.exit(1)

    print("=" * 60)
    print("ReAct Agent（LLM + 博查联网搜索）")
    print("=" * 60)
    print(f"\n【问题】{question}\n")
    print("【执行过程】")

    # 限制循环轮数，防止 LLM 反复搜索消耗额度
    config = {
        "configurable": {"thread_id": "react-demo-1"},
        "recursion_limit": 24,
    }
    try:
        result = agent.invoke(
            {"messages": [{"role": "user", "content": question}]},
            config=config,
        )
    except Exception as exc:
        print(f"\n[调用失败] {type(exc).__name__}: {exc}")
        print("\n提示：若报错 403 / not enough money，说明博查 Model API 额度不足，")
        print("      去 https://open.bochaai.com 充值，或设置 LLM_API_KEY/LLM_BASE_URL ")
        print("      切换到其他 OpenAI 兼容模型服务。")
        sys.exit(1)

    print("\n【最终答案】")
    print(result["messages"][-1].content)

    print("\n【推理轨迹】")
    for msg in result["messages"]:
        if msg.type == "ai" and getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls:
                print(f"  - 决定调用工具: {tc['name']}({tc['args']})")
        elif msg.type == "tool":
            print(f"  - 工具返回结果: {str(msg.content)[:80]}...")

    print("\n【图结构】")
    print(agent.get_graph().draw_mermaid())
