"""
手写版 ReAct Agent —— 显式 StateGraph（与 react_agent.py 功能等价）

对照流程图：
    __start__ → model                 对应 add_edge(START, "model")
    model → tools   （需要工具）       对应 add_conditional_edges("model", should_continue)
    tools → model   （结果回传）       对应 add_edge("tools", "model")
    model → __end__ （直接回答）       对应 should_continue 返回 "__end__"

与 create_agent 高层封装的区别：
    这里手写 call_model / should_continue / ToolNode，
    能清楚看到 LLM 是如何被绑定工具、如何根据 tool_calls 分支的。

运行：
    .venv/Scripts/python.exe react_agent_manual.py "查询 2026 年 langgraph 最新版本"
"""

from __future__ import annotations

import os
import sys
from typing import Literal

from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from bocha_search import (
    _load_dotenv, bocha_web_search, extract_pages, extract_images, extract_videos, format_results,
)

_load_dotenv()


# ---------- 1. 用 @tool 注册博查搜索（与高层版相同） ----------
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


# ---------- 2. 构造 LLM（与高层版相同） ----------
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
        timeout=60,
        max_retries=1,
    )


# ---------- 3. 手写图：节点 + 条件边 ----------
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
    # 3a. 把工具绑定到 LLM：模型会看到工具定义，并可能输出 tool_calls
    llm_with_tools = build_llm().bind_tools([bocha_search])

    # 3b. model 节点：调用 LLM，注入系统提示
    def call_model(state: MessagesState) -> dict:
        messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]
        response = llm_with_tools.invoke(messages)
        return {"messages": [response]}

    # 3c. 条件函数：根据模型最后一条消息是否带 tool_calls 决定走向
    def should_continue(state: MessagesState) -> Literal["tools", "__end__"]:
        last_message = state["messages"][-1]
        if isinstance(last_message, AIMessage) and last_message.tool_calls:
            return "tools"  # 模型请求调用工具 → 走 tools 节点
        return "__end__"  # 模型给出最终答案 → 结束

    # 3d. tools 节点：ToolNode 自动执行 tool_calls 并把结果写回 state
    tool_node = ToolNode([bocha_search])

    # 3e. 组装图
    builder = StateGraph(MessagesState)
    builder.add_node("model", call_model)
    builder.add_node("tools", tool_node)

    builder.add_edge(START, "model")  # 入口
    builder.add_conditional_edges(
        "model",
        should_continue,
        {"tools": "tools", "__end__": END},  # 模型 → 工具 / 结束
    )
    builder.add_edge("tools", "model")  # 工具结果回传模型，形成循环

    return builder.compile(checkpointer=MemorySaver())


# ---------- 4. 运行（与高层版相同） ----------
if __name__ == "__main__":
    question = sys.argv[1] if len(sys.argv) > 1 else "今天有什么关于 LangGraph 的最新消息？"

    try:
        agent = build_agent()
    except RuntimeError as exc:
        print(f"\n[配置提示]\n{exc}\n")
        sys.exit(1)

    print("=" * 60)
    print("手写 StateGraph ReAct Agent（LLM + 博查联网搜索）")
    print("=" * 60)
    print(f"\n【问题】{question}\n")
    print("【执行过程】")

    # recursion_limit 限制"模型↔工具"循环轮数，防止 LLM 反复搜索消耗额度
    config = {
        "configurable": {"thread_id": "react-manual-demo-1"},
        "recursion_limit": 24,  # 约 12 轮工具调用，防失控又留收敛空间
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
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for tc in msg.tool_calls:
                print(f"  - model 决定调用工具: {tc['name']}({tc['args']})")
        elif msg.type == "tool":
            print(f"  - 工具返回结果: {str(msg.content)[:80]}...")

    print("\n【图结构】")
    print(agent.get_graph().draw_mermaid())
