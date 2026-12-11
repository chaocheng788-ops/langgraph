"""
流式聊天后端：FastAPI + LangGraph 图 + SSE

架构：
  浏览器 --POST /api/chat--> 后端
  浏览器 <--SSE 事件流------ 后端
    event: reasoning   思维链逐字
    event: tool_start  开始调用工具（loading）
    event: tool_result 工具返回结果
    event: content     正文逐字
    event: limit       撞到轮次上限
    event: done        结束

图结构（LangGraph 1.2）：
  START → model → (条件) → tools → model ... → END
  工具按名计数，单个工具达 MAX_TOOL_CALLS 后拒绝执行并提示模型收敛。

关键点：
  model 节点用裸 httpx 读 LLM 原始 SSE（因为 LangChain 不映射 reasoning_content），
  通过 get_stream_writer() 把 reasoning/content/tool_start 逐字推成 custom 事件；
  同时把完整消息写入 MessagesState —— 框架负责 state 和对话历史。
"""
import os
import json
import asyncio
import uuid
from datetime import datetime, timezone, timedelta
from typing import AsyncGenerator, TypedDict

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, HTMLResponse

from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import MessagesState
from langgraph.config import get_stream_writer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import aiosqlite
from langchain_core.messages import AIMessage, ToolMessage, HumanMessage, SystemMessage

from bocha_search import _load_dotenv

_load_dotenv()

API_URL = os.environ["LLM_BASE_URL"].rstrip("/") + "/chat/completions"
API_KEY = os.environ["LLM_API_KEY"]
MODEL = os.environ["LLM_MODEL"]
MAX_TOOL_CALLS = 3  # 单个工具最多调用次数（按工具名计数）
CHECKPOINT_DB = os.path.join(os.path.dirname(__file__), "checkpoints.db")

app = FastAPI(title="LangGraph 流式聊天 Demo")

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


def today_context() -> str:
    """天级日期上下文（精确到天，保住 prompt 缓存前缀）。"""
    now = datetime.now(timezone(timedelta(hours=8)))
    weekday = ["一", "二", "三", "四", "五", "六", "日"][now.weekday()]
    return f"\n当前日期：{now.year}年{now.month}月{now.day}日 星期{weekday}（北京时间）"


TOOLS_SCHEMA = [{
    "type": "function",
    "function": {
        "name": "bocha_search",
        "description": "全网搜索实时信息（中文优化）。当用户的问题涉及最新消息、事实核查、具体数据、新闻、外部网页内容，或你不确定/知识可能过期时，必须调用此工具联网搜索。返回带来源链接的搜索结果。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词或自然语言问题，尽量具体"},
                "freshness": {
                    "type": "string",
                    "description": (
                        "搜索时间范围，非必填。可选：noLimit（不限，默认）、oneDay（一天内）、"
                        "oneWeek（一周内）、oneMonth（一个月内）、oneYear（一年内）。"
                        "也支持单个日期（如 2025-04-06）或日期范围（如 2025-01-01..2025-04-06）。"
                        "推荐使用 noLimit，由搜索算法自动改写时间范围；指定范围可能导致没有相关结果。"
                    ),
                },
                "count": {
                    "type": "integer",
                    "description": (
                        "返回结果数量，非必填，取值范围 1–50，默认 10。"
                        "实际返回数量可能小于指定值，单次最多返回 50 条。"
                    ),
                    "minimum": 1, "maximum": 50,
                },
            },
            "required": ["query"],
        },
    },
}]


class GraphState(MessagesState):
    """图状态：messages 由 MessagesState 提供（add_messages 累加）。
    display_round: 模型调用轮次，纯前端展示用（每调一次模型 +1，不做上限控制）。
    tool_calls_used: 各工具名 → 已调用次数（用于硬上限）。
    force_finish: 工具超限时置 True，防模型无视提示继续调工具导致死循环。
    """
    display_round: int
    tool_calls_used: dict
    force_finish: bool
    usage_total: dict   # 本次请求所有模型轮次的 token 累计（普通字段，覆盖写回）


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def call_llm_raw(
    messages: list[dict],
    tools: list[dict] | None,
    writer,
    round_label: int | str,
) -> tuple[dict | None, dict, str]:
    """
    调 LLM 原始 SSE：
      - 逐字 reasoning/content 通过 writer 推成 custom 事件
      - 拼完整 tool_calls 和 reasoning 文本
    返回 (assistant_message_dict 或 None, usage, reasoning_text)
    """
    payload = {
        "model": MODEL, "stream": True, "messages": messages, "temperature": 0,
    }
    if tools:
        payload["tools"] = tools

    tool_calls: dict[int, dict] = {}
    usage: dict = {}
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason = None

    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream(
            "POST", API_URL,
            headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
            json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                writer({"type": "error", "message": f"LLM HTTP {resp.status_code}: {body.decode('utf-8','replace')[:300]}"})
                return None, usage, ""

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except Exception:
                    continue

                # usage 通常在最后一个独立 chunk 的顶层，且 choices 为空
                # 必须在 `if not choices: continue` 之前捕获，否则永远拿不到
                if chunk.get("usage"):
                    usage = chunk["usage"]   # 交给 model_node 累加后统一推送
                    continue

                choices = chunk.get("choices", [])
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                finish_reason = choices[0].get("finish_reason") or finish_reason

                # 逐字思维链 / 正文 → 推 custom 事件
                if delta.get("reasoning_content"):
                    reasoning_parts.append(delta["reasoning_content"])
                    writer({"type": "reasoning", "text": delta["reasoning_content"], "round": round_label})
                if delta.get("content"):
                    text = delta["content"]
                    content_parts.append(text)
                    writer({"type": "content", "text": text, "round": round_label})

                # tool_calls 分片按 index 累积
                for tc in delta.get("tool_calls", []):
                    idx = tc.get("index", 0)
                    slot = tool_calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                    if tc.get("id"):
                        slot["id"] += tc["id"]
                    fn = tc.get("function", {})
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]

    if tool_calls:
        # 推 tool_start（前端 loading）
        tc_list = []
        for idx in sorted(tool_calls):
            slot = tool_calls[idx]
            try:
                args = json.loads(slot["args"]) if slot["args"] else {}
            except Exception:
                args = {}
            tc_list.append({"id": slot["id"], "name": slot["name"], "args": args})
        writer({"type": "tool_start", "tools": tc_list, "round": round_label})

        # 构造 assistant message，交给 state 保存
        return {
            "role": "assistant",
            "content": "".join(content_parts) or None,
            "tool_calls": [{
                "id": tc["id"], "type": "function",
                "function": {"name": tc["name"], "arguments": json.dumps(tc["args"], ensure_ascii=False)},
            } for tc in tc_list],
        }, usage, "".join(reasoning_parts)

    # 无工具调用：纯文本回答
    return {"role": "assistant", "content": "".join(content_parts)}, usage, "".join(reasoning_parts)


def to_api_messages(langchain_messages: list) -> list[dict]:
    """把 LangChain 消息转成 OpenAI API 格式的 dict。"""
    out = []
    for m in langchain_messages:
        if isinstance(m, SystemMessage):
            out.append({"role": "system", "content": m.content})
        elif isinstance(m, HumanMessage):
            out.append({"role": "user", "content": m.content})
        elif isinstance(m, ToolMessage):
            out.append({
                "role": "tool", "tool_call_id": m.tool_call_id,
                "name": getattr(m, "name", "bocha_search"), "content": m.content,
            })
        elif isinstance(m, AIMessage):
            msg: dict = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                msg["tool_calls"] = [{
                    "id": tc["id"], "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["args"], ensure_ascii=False)},
                } for tc in m.tool_calls]
            out.append(msg)
        else:
            # 兜底
            role = "assistant" if getattr(m, "type", "") == "ai" else "user"
            out.append({"role": role, "content": getattr(m, "content", "")})
    return out


async def do_search(query: str, freshness: str = "noLimit", count: int = 10) -> str:
    return await asyncio.to_thread(_search_sync, query, freshness, count)


def _search_sync(query: str, freshness: str = "noLimit", count: int = 10) -> str:
    from bocha_search import (
        bocha_web_search, extract_pages, extract_images, extract_videos, format_results,
    )
    raw = bocha_web_search(query, count=count, summary=True, freshness=freshness)
    return format_results(query, extract_pages(raw), extract_images(raw), extract_videos(raw))


# ---------------- LangGraph 图 ----------------

def _accumulate_usage(total: dict | None, delta: dict) -> dict:
    """把本轮 usage 累加到累计值（只加数字字段）。"""
    out = dict(total or {})
    if not delta:
        return out
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        out[key] = out.get(key, 0) + delta.get(key, 0)
    # 缓存命中和推理 token 来自 details，单独累加
    pd = delta.get("prompt_tokens_details") or {}
    cd = delta.get("completion_tokens_details") or {}
    out["cached_tokens"] = out.get("cached_tokens", 0) + pd.get("cached_tokens", 0)
    out["reasoning_tokens"] = out.get("reasoning_tokens", 0) + cd.get("reasoning_tokens", 0)
    return out


async def model_node(state: GraphState) -> dict:
    """模型节点：读原始 SSE 推逐字事件，把完整消息写回 state。"""
    writer = get_stream_writer()
    # 展示轮次：每调用一次模型 +1，与工具次数无关（工具次数只用于硬上限）
    round_label = state.get("display_round", 0) + 1
    api_messages = to_api_messages(state["messages"])
    assistant_msg, usage, reasoning = await call_llm_raw(api_messages, TOOLS_SCHEMA, writer, round_label)

    # 累加本轮 token 并推送累计值给前端
    usage_total = _accumulate_usage(state.get("usage_total"), usage)
    writer({"type": "usage", "usage": usage_total})

    update = {"display_round": round_label, "usage_total": usage_total}
    if assistant_msg is None:
        return update

    # reasoning 和轮次存进 additional_kwargs，供历史回显用
    extra = {"reasoning_content": reasoning, "round": round_label}
    if assistant_msg.get("tool_calls"):
        ai = AIMessage(
            content=assistant_msg.get("content") or "",
            tool_calls=[{
                "name": tc["function"]["name"],
                "args": json.loads(tc["function"]["arguments"]),
                "id": tc["id"],
                "type": "tool_call",
            } for tc in assistant_msg["tool_calls"]],
            additional_kwargs=extra,
        )
        update["messages"] = [ai]
    else:
        update["messages"] = [AIMessage(
            content=assistant_msg.get("content") or "",
            additional_kwargs=extra,
        )]
    return update


async def tools_node(state: GraphState) -> dict:
    """工具节点：按工具名计数，超 MAX_TOOL_CALLS 的工具拒绝执行并回提示。
    超限时不真跑工具，避免继续消耗额度；回灌 ToolMessage 让模型基于已有信息收敛。
    """
    writer = get_stream_writer()
    last = state["messages"][-1]
    used = dict(state.get("tool_calls_used", {}))
    results = []
    hit_limit = False

    for tc in last.tool_calls:
        name = tc["name"]
        count = used.get(name, 0)

        if count >= MAX_TOOL_CALLS:
            # 该工具已达上限 → 不执行，回提示让模型收敛
            hit_limit = True
            text = (
                f"工具 {name} 已达到调用上限（{MAX_TOOL_CALLS}次），本次不执行。"
                "请立即停止调用工具，基于已获得的搜索结果直接给出最终答案。"
            )
            writer({"type": "limit", "tool": name, "limit": MAX_TOOL_CALLS,
                    "message": f"{name} 已达 {MAX_TOOL_CALLS} 次调用上限，正在收尾..."})
        else:
            used[name] = count + 1
            args = tc["args"]
            try:
                text = await do_search(
                    args.get("query", ""),
                    args.get("freshness", "noLimit"),
                    args.get("count", 10),
                )
            except Exception as exc:
                text = f"工具执行失败：{exc}"
            writer({"type": "tool_result", "id": tc["id"], "name": name, "text": text})

        results.append(ToolMessage(content=text, tool_call_id=tc["id"], name=name))

    # force_finish: 一旦超限就置位，下一轮若模型仍请求工具则强制 END（防死循环）
    return {
        "messages": results,
        "tool_calls_used": used,
        "force_finish": hit_limit or state.get("force_finish", False),
    }


def route_after_model(state: GraphState) -> str:
    """模型后路由：有工具且未强制收尾 → tools；否则 END。
    force_finish 在工具超限时置位，防模型无视「已达上限」提示继续调工具。
    """
    last = state["messages"][-1]
    has_tools = isinstance(last, AIMessage) and bool(last.tool_calls)
    if has_tools and not state.get("force_finish", False):
        return "tools"
    return "__end__"


async def build_graph():
    """异步构建图：AsyncSqliteSaver 的连接必须在事件循环里创建。"""
    builder = StateGraph(GraphState)
    builder.add_node("model", model_node)
    builder.add_node("tools", tools_node)
    builder.add_edge(START, "model")
    builder.add_conditional_edges("model", route_after_model, {
        "tools": "tools", "__end__": END,
    })
    builder.add_edge("tools", "model")
    # aiosqlite 连接长期持有（不用 with，否则退出即关）
    conn = await aiosqlite.connect(CHECKPOINT_DB)
    checkpointer = AsyncSqliteSaver(conn)
    await checkpointer.setup()  # 首次建表
    return builder.compile(checkpointer=checkpointer)


# 图单例：首次请求时懒加载，避免模块 import 时没有事件循环
_graph = None
_graph_lock = asyncio.Lock()


async def get_graph():
    global _graph
    if _graph is None:
        async with _graph_lock:
            if _graph is None:
                _graph = await build_graph()
    return _graph


# ---------------- FastAPI 路由 ----------------

@app.get("/", response_class=HTMLResponse)
async def index():
    with open(os.path.join(os.path.dirname(__file__), "chat.html"), encoding="utf-8") as f:
        return f.read()


def _msg_to_dict(m, ts=""):
    """把 LangChain 消息转成前端好渲染的简化结构。"""
    role = "user" if isinstance(m, HumanMessage) else (
        "tool" if isinstance(m, ToolMessage) else "assistant"
    )
    d = {"role": role, "content": m.content or "", "ts": ts}
    extra = getattr(m, "additional_kwargs", {}) or {}
    if isinstance(m, AIMessage):
        if extra.get("reasoning_content"):
            d["reasoning"] = extra["reasoning_content"]
        if extra.get("round") is not None:
            d["round"] = extra["round"]
        if m.tool_calls:
            d["tool_calls"] = [
                {"id": tc["id"], "name": tc["name"], "args": tc["args"]}
                for tc in m.tool_calls
            ]
    if isinstance(m, ToolMessage):
        d["tool_call_id"] = m.tool_call_id
        d["name"] = m.name
    return d


@app.get("/api/sessions")
async def list_sessions():
    """列出所有会话：thread_id + 首条用户消息当标题 + 最后更新时间。"""
    graph = await get_graph()
    # alist 会按时间返回所有快照；重复 thread_id 保留最后一条（即最新）
    latest = {}
    async for cp in graph.checkpointer.alist(None):
        tid = cp.config.get("configurable", {}).get("thread_id")
        if not tid:
            continue
        # 直接从快照的 channel_values 取消息，不再 aget_state（避免同连接并发死锁）
        cv = (cp.checkpoint or {}).get("channel_values", {}) or {}
        msgs = cv.get("messages")
        if msgs is None:
            for v in cv.values():
                if isinstance(v, dict) and "messages" in v:
                    msgs = v["messages"]
                    break
        msgs = msgs or []
        title = next((m.content for m in msgs if isinstance(m, HumanMessage)), "新会话")
        updated = (cp.checkpoint or {}).get("ts", "")[:16].replace("T", " ")
        latest[tid] = {
            "thread_id": tid,
            "title": str(title)[:40],
            "message_count": len(msgs),
            "updated": updated,
        }
    sessions = sorted(latest.values(), key=lambda s: s.get("updated", ""), reverse=True)
    return {"sessions": sessions}


@app.get("/api/history/{thread_id}")
async def get_history(thread_id: str):
    """读取指定会话的完整消息历史。"""
    graph = await get_graph()
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)
    if not snapshot.values:
        return {"messages": [], "thread_id": thread_id}
    msgs = snapshot.values.get("messages", [])
    # 时间近似：用该会话最新快照的时间（LangChain 消息本身不带时间戳）
    snap_ts = ""
    async for cp in graph.checkpointer.alist(
        {"configurable": {"thread_id": thread_id}}, limit=1
    ):
        snap_ts = (cp.checkpoint or {}).get("ts", "")[:16].replace("T", " ")
        break
    # 跳过 SystemMessage（前端只展示 user/assistant/tool）
    rendered = [_msg_to_dict(m, snap_ts) for m in msgs if not isinstance(m, SystemMessage)]
    return {"messages": rendered, "thread_id": thread_id}


@app.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    question = body.get("message", "").strip()
    thread_id = body.get("thread_id") or str(uuid.uuid4())
    if not question:
        return StreamingResponse(iter([sse("error", {"message": "空消息"})]), media_type="text/event-stream")

    async def event_stream():
        config = {"configurable": {"thread_id": thread_id}}
        graph = await get_graph()
        # 判断是新会话还是老会话：老会话由 checkpointer 恢复历史，只需传新消息
        snapshot = await graph.aget_state(config)
        is_new = not snapshot.values

        if is_new:
            input_messages = [
                SystemMessage(content=SYSTEM_PROMPT + today_context()),
                HumanMessage(content=question),
            ]
        else:
            # 老会话：历史已在 state 里，只追加新 user 消息
            input_messages = [HumanMessage(content=question)]

        initial = {
            "messages": input_messages,
            "display_round": 0,
            "tool_calls_used": {},
            "force_finish": False,
            "usage_total": {},
        }
        total_tool_calls = 0
        final_usage = {}
        reason = "complete"

        try:
            # 先告诉前端当前 thread_id（新建对话时前端要记住）
            yield sse("session", {"thread_id": thread_id})

            async for part in graph.astream(
                initial,
                config,
                stream_mode=["custom", "updates"],
            ):
                mode, data = part
                if mode == "custom":
                    ev = data
                    t = ev.get("type")
                    if t in ("reasoning", "content"):
                        yield sse(t, {"text": ev.get("text", ""), "round": ev.get("round", 1)})
                    elif t == "tool_start":
                        yield sse("tool_start", {"tools": ev["tools"], "round": ev.get("round", 1)})
                    elif t == "tool_result":
                        yield sse("tool_result", ev)
                    elif t == "usage":
                        yield sse("usage", ev.get("usage", {}))
                    elif t == "limit":
                        reason = "tool_limit"
                        yield sse("limit", {"tool": ev["tool"], "limit": ev["limit"],
                                            "message": ev["message"]})
                    elif t == "error":
                        yield sse("error", {"message": ev["message"]})
                        return
                elif mode == "updates":
                    # 拿工具调用计数与 token 累计的最终值
                    for node_name, update in data.items():
                        if isinstance(update, dict) and "tool_calls_used" in update:
                            total_tool_calls = sum(update["tool_calls_used"].values())
                        if isinstance(update, dict) and "usage_total" in update:
                            final_usage = update["usage_total"]

            yield sse("done", {"reason": reason, "tool_calls": total_tool_calls,
                               "usage": final_usage})

        except Exception as exc:
            yield sse("error", {"message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
