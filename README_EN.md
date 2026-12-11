# ReAct Agent · A Streaming Web-Search Chat Application

A streaming chat application built on **FastAPI + LangGraph 1.2 + Bocha Search**. The browser displays the model's **chain of thought (reasoning)**, **tool-call process**, **tool results**, and **final answer** in real time; the backend uses a LangGraph graph to manage the ReAct loop and a SQLite checkpointer to persist multi-session history.

---

## Table of Contents

- [1. Features](#1-features)
- [2. Quick Start](#2-quick-start)
- [3. Dependencies](#3-dependencies)
- [4. Configuration Guide](#4-configuration-guide)
  - [4.1 Bocha Search](#41-bocha-search-required-tool)
  - [4.2 LLM Model](#42-llm-required)
  - [4.3 Optional Parameters](#43-optional-parameters)
  - [4.4 How to Configure Tools](#44-how-to-configure-tools-addingmodifying-tools-for-the-model)
  - [4.5 How to Configure the Prompt](#45-how-to-configure-the-prompt)
- [5. Project Structure](#5-project-structure)
- [6. Architecture and Core Technologies](#6-architecture-and-core-technologies)
  - [6.1 Overall Architecture](#61-overall-architecture)
  - [6.2 ReAct Loop and Graph Structure](#62-react-loop-and-graph-structure)
  - [6.3 State / Reducer / MessagesState](#63-state--reducer--messagesstate)
  - [6.4 Checkpoint and Short-Term Memory](#64-checkpoint-and-short-term-memory)
  - [6.5 Implementing Token-by-Token Reasoning (A Key Decision)](#65-implementing-token-by-token-reasoning-a-key-decision)
  - [6.6 Tool: Bocha Web Search](#66-tool-bocha-web-search)
  - [6.7 Loop and Tool-Call Limits](#67-loop-and-tool-call-limits)
  - [6.8 Token Statistics](#68-token-statistics)
  - [6.9 Date Context Injection](#69-date-context-injection)
- [7. SSE Event Contract](#7-sse-event-contract)
- [8. API Endpoints](#8-api-endpoints)
- [9. Frontend](#9-frontend)
- [10. Design Trade-offs and Pitfalls](#10-design-trade-offs-and-pitfalls)
- [11. FAQ](#11-faq)

---

## 1. Features

- **Token-by-token streaming**: reasoning and answer text are pushed to the browser character by character; tool calls show a loading state, and results can be expanded/collapsed
- **Per-round display**: each model request counts as one round; reasoning, tools, and answers are grouped under their respective round
- **Conversation context**: each session automatically carries its history (system prompt always present + full history), so follow-up questions can resolve references like "it" or "just now"; different sessions are isolated from each other
- **ReAct autonomous decisions**: the model decides on its own whether to search the web, how many times, and when to stop (no hard-coded round count)
- **Web search**: Bocha Web Search (an API key must be applied for)
- **Hard tool-call limit**: counted per tool name, at most 3 calls per tool per round; excess calls are refused and the model is guided to converge on existing information (prevents infinite loops)
- **Checkpoint persistence**: session state snapshots are saved in SQLite, so history survives page refreshes and service restarts; switching between multiple sessions by `thread_id` is supported
- **Multi-session management**: a left-hand session list, with create/switch/delete history, and full replay of historical messages (including reasoning and tool results)
- **Markdown rendering**: headings, bold, links, lists, and tables
- **Token statistics**: the final card shows total / input cache hit / input cache miss / output tokens for the round
- **Graceful degradation**: when a tool limit is hit, the model gives an honest partial answer based on existing results instead of throwing an error

---

## 2. Quick Start

### 2.1 Requirements

- Python 3.10+ (validated with 3.13)
- Windows / macOS / Linux

### 2.2 Install Dependencies

```bash
# 1) Create a virtual environment
python -m venv .venv

# 2) Activate it (Windows)
.venv\Scripts\activate
#    macOS / Linux: source .venv/bin/activate

# 3) Install dependencies (see the dependency section below)
pip install fastapi uvicorn httpx aiosqlite langgraph langgraph-checkpoint-sqlite langchain-core
```

### 2.3 Configuration

```bash
cp .env.example .env
```

Edit `.env` and fill in the three required items (see [Section 4](#4-configuration-guide)):

```ini
BOCHA_API_KEY=your-bocha-key
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen3.7-plus
LLM_API_KEY=your-dashscope-key
```

### 2.4 Start the Server

```bash
python server.py
```

Open **<http://127.0.0.1:8000>** in a browser to use the app.

> ⚠️ **Note**: Access the page through `http://127.0.0.1:8000` — do not double-click `chat.html` in an editor to open it as a local file.  
> The page's `fetch('/api/chat')` is a relative path and only resolves to the correct endpoint when served by the backend; opening the local file directly produces `Failed to fetch`.

---

## 3. Dependencies

Required Python packages (versions validated in this project):

| Package | Purpose |
| ------------------------------------- | -------------------------------------------------------------- |
| `fastapi` (0.165.2) | Web framework; provides the `/api/chat` SSE endpoint and static page |
| `uvicorn` (0.56.0) | ASGI server |
| `httpx` (0.29.0) | Async HTTP client; reads raw LLM SSE directly (key to token-by-token reasoning) |
| `langgraph` (1.2.25) | Graph orchestration: StateGraph / get_stream_writer / astream |
| `langgraph-checkpoint-sqlite` (3.1.3) | SQLite checkpointer (`AsyncSqliteSaver`), session persistence |
| `aiosqlite` (0.22.1) | Async SQLite driver |
| `langchain-core` (1.9.1) | Message types (HumanMessage/AIMessage/ToolMessage/SystemMessage) |
| `langchain-openai` (1.8.7) | Used by the legacy `react_agent.py` script |
| `langchain` (1.5.2) | Used by the legacy `react_agent.py` script (create_agent/middleware) |
| `sse-starlette` (3.7.1) | SSE support (the main service actually uses FastAPI's native StreamingResponse) |

Installation example:

```bash
python -m venv .venv
# Windows
.\.venv\Scripts\pip install fastapi uvicorn httpx langgraph langgraph-checkpoint-sqlite aiosqlite langchain-core langchain-openai langchain
# macOS / Linux
source .venv/bin/activate
pip install fastapi uvicorn httpx langgraph langgraph-checkpoint-sqlite aiosqlite langchain-core langchain-openai langchain
```

### About the `langgraph` Directory (Important)

The `langgraph/` directory in this workspace is a **source-code clone** (langchain-ai/langgraph), and `.venv` contains an editable-install pointer `_editable_impl_langgraph.pth` pointing to `./langgraph/libs/langgraph`. In other words, **the current service actually runs this source copy, not the pip-published wheel**.

- When packaging for others, if you want them to use the **official pip version** (1.2.25), you can **omit the `langgraph/` directory** — they only need `pip install langgraph>=1.2`. The project uses only standard APIs (StateGraph / MessagesState / get_stream_writer / AsyncSqliteSaver), all included in the official wheel.
- If you choose to package `langgraph/` as well, you must keep the editable pointer in `.venv` with a matching path — otherwise loading will fail. **The recommended approach is the former: omit `langgraph/` and let the other party pip-install it.**

---

## 4. Configuration Guide

Copy `.env.example` to `.env` and fill in three groups of key-related configuration:

### 4.1 Bocha Search (Required Tool)

- Register at: <https://open.bochaai.com>
- Fill in `BOCHA_API_KEY`
- API: `POST https://api.bochaai.com/v1/web-search`, Bearer Token
- **Pitfall**: the actual response has one extra `data` wrapper compared with the official docs (`{code, msg, data: {webPages: {value: [...]}}}`); `bocha_search.py`'s `_body()` / `extract_pages()` already handle both
- Returns three kinds of results: web pages `webPages`, images `images`, and videos `videos` (videos are often null; the code handles that)

### 4.2 LLM (Required Model)

The project calls the LLM over the OpenAI-compatible protocol, with three variables:

```env
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen3.7-plus
LLM_API_KEY=sk-xxxx
```

- The current configuration is **Alibaba Cloud DashScope compatibility mode + qwen3.7-plus**
- Switching to any OpenAI-compatible service (DeepSeek, OpenAI, other DashScope models) requires **changing only these three variables — zero code changes**
- New DashScope users get a free quota (about 1 million tokens per model, valid 90 days, real-name verification required, only in the China North 2 (Beijing) region); when exhausted, the API returns `insufficient_quota` / `Arrearage` — just switch keys or top up
- **Model requirement**: the model must support the `delta.reasoning_content` streaming field for reasoning display; models without that field still work, just without a visible thinking process

### 4.3 Optional Parameters

- `BOCHA_API_ENDPOINT`: custom search endpoint
- `MAX_TOOL_CALLS` (at the top of `server.py`, default 3): hard per-round limit on calls to a single tool

### 4.4 How to Configure Tools (Adding/Modifying Tools for the Model)

Tools are defined as **OpenAI tools JSON Schema**, centralized in the `TOOLS_SCHEMA` constant of `server.py` (around line 76). To give the model an additional tool, follow three steps:

**Step 1: Declare the tool in `TOOLS_SCHEMA`** (the model relies on this description to decide when to call it)

```python
TOOLS_SCHEMA = [
    # existing search tool
    {"type": "function", "function": {...}},
    # a new "get weather" tool
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Query the current weather for a city. Must be called when the user asks about weather, temperature, or whether it will rain.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "City name, e.g. 'Beijing'"},
                },
                "required": ["city"],
            },
        },
    },
]
```

> Tip: the clearer the `description`, the more accurate the model's calls; `required` lists mandatory parameters; each parameter needs a `type` and `description`.

**Step 2: Implement execution logic in `tools_node`** (around line 325)

```python
for tc in last.tool_calls:
    name = tc["name"]
    if name == "bocha_search":
        text = await do_search(...)
    elif name == "get_weather":
        text = await get_weather(tc["args"]["city"])   # your implementation
    ...
    results.append(ToolMessage(content=text, tool_call_id=tc["id"], name=name))
```

> Tip: every tool_call must be answered with a `ToolMessage` carrying its `tool_call_id`, otherwise the model thinks the tool returned nothing. Wrap synchronous functions with `await asyncio.to_thread(...)` to avoid blocking the event loop.

**Step 3: Explain when to use it in the prompt** (see 4.5)

After changing `server.py`, **restart the server** for the changes to take effect.

**Built-in tool parameters**: `bocha_search` supports `query` (required), `freshness` (time range), and `count` (number of results, 1–50).

### 4.5 How to Configure the Prompt

The system prompt is the `SYSTEM_PROMPT` constant at the top of `server.py` (around line 53), written as **a concatenated string**. Edit it to change the model's behavioral guidelines:

```python
SYSTEM_PROMPT = (
    "You are an assistant equipped with web-search capability. ..."   # role definition
    "\nWhen deciding to call bocha_search, note the following:\n"
    "1. State assessment: ...\n"
    "2. Strategy planning: ...\n"
    "3. Loop termination: ...\n"
    "4. Report synthesis: ...\n"
    "5. Call the same tool at most 3 times per conversation round, ..."  # <- soft tool-call limit
)
```

**Configuration points**:

1. **Tool-use rules**: tell the model explicitly "when a tool must be called and when to answer directly" (currently: time-sensitive questions must be searched; greetings / pure logic are answered directly)
2. **Count constraints**: "at most N times" in the prompt is a **soft constraint** — the model cannot count precisely; the real safeguard is the `MAX_TOOL_CALLS` hard limit (see 4.3). **Keep the two consistent**, otherwise you get a mismatch like "the model emits 3 calls per the prompt while the code only allows 2"
3. **Do not hard-code the date**: the current date is automatically appended to the end of the prompt by `today_context()` (see 6.9); don't hard-code dates in `SYSTEM_PROMPT`
4. **Prefix stability**: `today_context()` is appended at the **end** precisely to keep a fixed prefix and preserve the prompt cache (KV Cache) hit rate

**Three copies of the prompt**: `server.py`, `react_agent.py`, and `react_agent_manual.py` each contain a `SYSTEM_PROMPT`. If you change the prompt and want the legacy reference scripts to stay in sync, update all three; if you only use the main service, updating `server.py` alone is enough.

> Tip: to quickly verify a prompt change, send a question that triggers a tool and inspect the SSE events to see whether the model follows the new rules (e.g. whether it passes `freshness`, or how many tool_calls it emits in one round).

---

## 5. Project Structure

```
project-root/
├── server.py            # Main service: FastAPI + LangGraph graph + SSE (core)
├── chat.html            # Frontend single page: session sidebar + streaming rendering
├── bocha_search.py      # Bocha search wrapper + .env loading + result formatting
├── react_agent.py       # Legacy: high-level create_agent ReAct (reference only, not used by main service)
├── react_agent_manual.py# Legacy: hand-written StateGraph ReAct (reference only, not used by main service)
├── .env                 # Your secrets (not packaged)
├── .env.example         # Configuration sample
├── .gitignore
├── checkpoints.db       # SQLite session history (generated at runtime, need not be packaged)
│   ├── checkpoints.db-shm
│   └── checkpoints.db-wal
├── langgraph/           # Source clone + editable install (see above; need not be packaged)
└── .venv/               # Python environment (not packaged; recreate yourself)
```

The main service `server.py` **only depends on** `bocha_search.py`; the two `react_agent*.py` files are historical reference scripts and can be deleted.

---

## 6. Architecture and Core Technologies

### 6.1 Overall Architecture

```
Browser (chat.html)
   │  POST /api/chat  {message, thread_id}
   ▼
FastAPI (server.py)
   │  graph.astream(initial, config, stream_mode=["custom","updates"])
   ▼
LangGraph graph: START → model ⇄ tools → END
   │                  │
   │                  ├─ raw httpx reads LLM's raw SSE → get_stream_writer() pushes events
   │                  └─ AIMessage / ToolMessage written back to state
   ▼
AsyncSqliteSaver → checkpoints.db (persisted by thread_id)
   │
   └─ SSE event stream back to browser: reasoning / tool_start / tool_result / content / usage / limit / done
```

**Key design**: the frontend event contract (SSE event types) has remained unchanged since the original hand-written loop version, so no frontend changes were needed when refactoring to the LangGraph graph structure.

### 6.2 ReAct Loop and Graph Structure

The graph has only two business nodes (four nodes total including START/END):

```python
builder = StateGraph(GraphState)
builder.add_node("model", model_node)
builder.add_node("tools", tools_node)
builder.add_edge(START, "model")
builder.add_conditional_edges("model", route_after_model, {
    "tools": "tools", "__end__": END,
})
builder.add_edge("tools", "model")   # after tools run, return to the model
```

- `model_node`: calls the LLM, streams reasoning/content token by token, assembles tool_calls; writes the complete AIMessage (including reasoning into additional_kwargs) back to state
- `tools_node`: executes tools, pushes tool_result, writes ToolMessage back to state; counts by tool name and refuses execution when the limit is reached
- `route_after_model`: if the model has tool_calls and no forced finish → tools; otherwise END
- **No summarize node**: earlier versions had one; later the "tool-less summary after hitting the limit" was internalized into model_node (when `force_finish` is true, tools are not passed, so the model naturally outputs text), making the graph simpler

### 6.3 State / Reducer / MessagesState

`GraphState` inherits from `MessagesState`:

```python
class GraphState(MessagesState):
    display_round: int        # display round, +1 per model call (not a limit)
    tool_calls_used: dict     # tool name -> number of calls (basis for the hard limit)
    force_finish: bool        # set when the limit is hit, forces the next round to END (prevents loops)
    usage_total: dict         # accumulated token usage
```

- The `messages` field is provided by `MessagesState` with the **`add_messages` reducer**: new messages are **appended** rather than overwritten — this is what allows multi-turn conversation to accumulate naturally
- Other fields are plain fields, **overwritten** on write (each node returns a new value)
- Why not "just accumulate messages without destroying them"? — after switching to the graph structure, state is managed by the framework: each `astream()` starts from `initial` and ends when done; to persist across requests you would have to extract the full state and store it globally, while `astream(updates)` only yields deltas. A checkpointer is actually the least-effort solution (see below)

### 6.4 Checkpoint and Short-Term Memory

- **Checkpointer = thread-level short-term memory**: saves snapshots of the graph's state, accessed by `thread_id`
- Uses `AsyncSqliteSaver`, persisted to `checkpoints.db` in SQLite (two tables: `checkpoints` / `writes`); **history survives service restarts**
- Graph compilation is an **async lazy-loaded singleton** (`get_graph()`): the aiosqlite connection must be created inside an event loop; at module import time there is no event loop, so the graph is built on the first request
- Each user message carries a `thread_id` (saved in the frontend's localStorage; a new UUID is generated for a new conversation)
  - New session: `initial` receives `[SystemMessage, HumanMessage]`
  - Existing session: only `[HumanMessage]` is passed; history is automatically restored and accumulated by the checkpointer
- **Every request resets at the start**: `tool_calls_used={}` / `force_finish=False` / `usage_total={}` / `display_round=0` — so "at most 3 calls per tool" is counted **independently per round**, unrelated to the previous round
- **Pitfalls**:
  - Synchronous `SqliteSaver` does not support `astream()` (NotImplementedError); `AsyncSqliteSaver` is required
  - `from_conn_string` is a context manager that closes the connection on exit; for a long-running graph, hold the connection yourself with `await aiosqlite.connect(DB)`
  - `AsyncSqliteSaver.list()` is a synchronous generator that raises InvalidStateError when called from the main thread — use **`alist()`**
  - Calling `aget_state()` while iterating `alist()` causes a **deadlock** on the same connection; the sessions endpoint iterates `alist()` once and reads messages directly from the snapshot's `channel_values`
  - `StateSnapshot` has no `.checkpoint` attribute; to get a session's time use `checkpointer.alist(config, limit=1)`

### 6.5 Implementing Token-by-Token Reasoning (A Key Decision)

**Problem**: in LangChain / LangGraph message streams, `reasoning_content` (chain of thought) is not mapped to a standard AIMessage field; in `agent.stream(stream_mode="messages")` the AIMessage arrives as a whole block. The step-by-step thinking process cannot be obtained.

**Solution** (a new capability in LangGraph 1.2): in `model_node`, **use raw httpx to read the LLM's raw SSE directly**, parse `delta.reasoning_content` / `delta.content` yourself, and push each chunk as a custom event via `get_stream_writer()`:

```python
if delta.get("reasoning_content"):
    reasoning_parts.append(delta["reasoning_content"])
    writer({"type": "reasoning", "text": delta["reasoning_content"], "round": round_label})
if delta.get("content"):
    content_parts.append(delta["content"])
    writer({"type": "content", "text": delta["content"], "round": round_label})
```

The frontend subscribes with `stream_mode="custom"` and renders token-by-token events in real time. **At the same time**, the complete message (AIMessage with reasoning stored in `additional_kwargs.reasoning_content`) is written back to state for historical replay — so "live" and "history" show the same content.

> This is also why the high-level `create_agent()` API is not used: SSE parsing and event pushing must be controlled inside the node.

### 6.6 Tool: Bocha Web Search

The tool is passed to the model as an **OpenAI tools JSON Schema** (`TOOLS_SCHEMA`); the model decides on its own whether to call it and what arguments to pass:

| Parameter | Description |
| ----------- | ------------------------------------------------------------------ |
| `query` | Search keywords (required) |
| `freshness` | Time range: noLimit/oneDay/oneWeek/oneMonth/oneYear or a specific date; default noLimit |
| `count` | Number of results 1–50, default 10 |

- Underlying `bocha_search.py`: `bocha_web_search()` calls the Bocha API, `extract_pages/images/videos()` parses the three result types, `format_results()` formats them into text with source links
- In `tools_node`, `await do_search(...)` is used (with `asyncio.to_thread` wrapping the synchronous call internally) to avoid blocking the event loop
- The model may return **multiple** tool_calls at once (an array); they are executed one by one in ToolNode style, each answered with a ToolMessage (paired by `tool_call_id`)

### 6.7 Loop and Tool-Call Limits

**Philosophy**: model output is treated as an "untrusted plan"; execution authority lies with the orchestration layer. Deterministic code constrains the flow while the model handles semantics.

Two layers are in place in this project:

1. **Prompt soft constraint**: rule 5 of SYSTEM_PROMPT — "call the same tool at most 3 times per round"
2. **Code hard limit** (`MAX_TOOL_CALLS=3`): `tools_node` counts by tool name; a tool at its limit is **not executed** and a ToolMessage informs the model; meanwhile `force_finish=True` is set, so if the model requests tools again next round, `route_after_model` forces END — preventing an infinite loop when the model ignores the hint

**Graceful degradation**: after the limit is hit, the model receives a ToolMessage saying "please answer directly based on existing results" and produces an honest partial answer (rather than throwing an exception or returning a one-line error). The frontend shows a notice bar when it receives the `limit` event.

**Industry defenses discussed but not all implemented** (for reference):

- `recursion_limit`: a graph-scheduler-level fallback (counts supersteps; one tool round-trip is about 2 steps), default 25 — set explicitly in production
- Repeated-call detection: hash fingerprint of `(tool name, normalized arguments)`; intervene after 2–3 consecutive repeats with no progress; **repetition itself is not wrong — repetition without progress is**
- Wall-clock deadline / token budget: checked **before the next call** (after-the-fact accounting would already have overshot)
- `ModelCallLimitMiddleware` / `ToolCallLimitMiddleware` (official LangChain): limit model calls / tool calls; middleware cannot be used with a custom StateGraph, so implement it yourself in nodes
- Graceful-degradation ladder: tool-less summary call → partial result + explanation → hand off to a human → clean failure

### 6.8 Token Statistics

- `call_llm_raw` reads numbers from the LLM SSE usage chunk (**pitfall**: usage is in the **top level** of the final standalone chunk with empty `choices`; it must be captured before `if not choices: continue`)
- `_accumulate_usage()` accumulates across rounds: `prompt_tokens` / `completion_tokens` / `total_tokens`, plus `cached_tokens` (input cache hits) and `reasoning_tokens` (thinking tokens in the output, also billed)
- `usage_total` is written back to state and returned with the `done` event; the frontend shows at the bottom of the final card: total / input cache hit / input cache miss (= prompt − cached) / output
- In multi-round search, each round's prompt contains the full history so tokens grow quickly; cache hits (`cached_tokens`) save a portion

### 6.9 Date Context Injection

The LLM has no internal clock. This project injects the **current date** into the end of the system prompt on every request (`today_context()`, Beijing time, day-level precision, human-readable Chinese with weekday).

- **Why day-level precision**: a timestamp with seconds differs on every call, which zeroes out the prompt cache (KV Cache) hit rate and makes TTFT spike
- Appended at the **end** of the prompt to keep the prefix fixed and preserve cache-prefix hits
- Windows has no tzdata, so a fixed UTC+8 offset (`timezone(timedelta(hours=8))`) is used instead of `ZoneInfo`

---

## 7. SSE Event Contract

| Method | Path | Description |
| ---- | -------------------------- | ----------------------------------------------------- |
| GET | `/` | Return the frontend page `chat.html` |
| POST | `/api/chat` | Streaming chat, body: `{message, thread_id}`, returns SSE |
| GET | `/api/sessions` | Session list: `{thread_id, title, message_count, updated}` |
| GET | `/api/history/{thread_id}` | Full messages of a session (including reasoning/round/tool results) |

**SSE event types** (`POST /api/chat`):

| event | data | Description |
| ------------- | ----------------------------------------------------------------------------------- | ------------------------------- |
| `session` | `{thread_id}` | Session ID (saved by the frontend) |
| `reasoning` | `{text, round}` | Chain of thought, token by token |
| `content` | `{text, round}` | Answer text, token by token |
| `tool_start` | `{tools, round}` | Tool started (loading) |
| `tool_result` | `{id, name, text}` | Tool result returned |
| `usage` | `{prompt_tokens, completion_tokens, total_tokens, cached_tokens, reasoning_tokens}` | Accumulated token usage |
| `limit` | `{tool, limit, message}` | Tool hit its limit |
| `done` | `{reason, tool_calls, usage}` | Finished |
| `error` | `{message}` | Error |

Example call:

```bash
curl -N -X POST http://127.0.0.1:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What tech news is there today?", "thread_id": "test-1"}'
```

---

## 8. Frontend

`chat.html` is a single-file application with no build step:

- **Session sidebar**: expanded by default and collapsible; lists historical sessions with relative times (today HH:MM / yesterday / the day before yesterday / three days ago / four days ago / older MM-DD HH:MM), with "＋ New conversation" at the top
- **Message display**: grouped by round (Round 1 / Round 2 …), each containing the thinking process (purple) / tool cards (cyan, expandable results) / answer (blue, rendered Markdown including tables)
- **Copy**: hover over a message card to reveal the time + copy icon below the bubble — bottom-right for user messages, bottom-left for answers
- **Token statistics**: shown at the bottom of the final card
- **History replay**: when switching to an old session, messages are fetched from `/api/history` and rendered with the same structure (thinking process and tool results restored)
- **localStorage**: stores the current `thread_id` so refreshing the page continues the current session
- **Note**: access must be through `http://127.0.0.1:8000` (page and API are same-origin). Double-clicking `chat.html` or using a static preview causes `fetch('/api/chat')` to fail (Failed to fetch)

---

## 9. FAQ

**Q: The frontend reports "Failed to fetch"?**  
A: The page comes from the wrong origin. Access it through `http://127.0.0.1:8000`; don't open the local HTML file directly.

**Q: It reports `insufficient_quota` / `Arrearage` / 403?**  
A: The LLM account is out of quota or the key is invalid. Switch keys, top up, or switch to another OpenAI-compatible model (change the three `.env` variables).

**Q: No thinking process is displayed?**  
A: The model does not return the `delta.reasoning_content` field in its streaming response. The server logic is "push the field if present, skip it if absent", so this is a **model/endpoint characteristic, not a code bug**.

**Q: After switching to a model like qwen3-vl-plus, both the reasoning chain and token statistics disappear?**  
A: **Both issues share the same root cause** — these optional fields are not returned by default in DashScope's OpenAI-compatible **streaming mode**, so you must explicitly request them in the request body:

| Issue | Direct cause | Parameter to add to the request body |
|---|---|---|
| No reasoning chain | Streaming returns only `delta.content` by default and does not return `delta.reasoning_content`, so the server never pushes a `reasoning` event | `"enable_thinking": true` |
| No token statistics | Every streaming chunk has `usage: null`, and there is no trailing standalone usage chunk, so the accumulated total stays empty | `"stream_options": {"include_usage": true}` |

In `call_llm_raw()` of `server.py`, the `payload` currently contains only `model/stream/messages/temperature` (around line 136). Add the two items above:

```python
payload = {
    "model": MODEL, "stream": True, "messages": messages, "temperature": 0,
    "enable_thinking": True,                          # want the reasoning chain
    "stream_options": {"include_usage": True},        # want token statistics
}
```

**Caveats**:

1. **`enable_thinking` is not a universal parameter**: it is a DashScope / Qwen-family switch. With DeepSeek, native OpenAI, or other models it may be ignored (harmless) or **rejected with HTTP 400** by strictly validating endpoints. Prefer making it an optional config (e.g. read a JSON string from `.env` and merge it into the payload) instead of hard-coding it; or automatically retry without it when a parameter error occurs
2. **`stream_options.include_usage` is fairly universal**: an official OpenAI field supported by most compatible endpoints (DashScope, DeepSeek, etc.); when unsupported it usually just yields no statistics rather than an error
3. **The frontend degrades gracefully when fields are missing**: no `reasoning` event means no thinking block, no usage means an empty token bar — no errors, just less information
4. **How to verify**: curl `/api/chat` directly and check whether the SSE stream contains `event: reasoning` and `event: usage`

**Conclusion**: these failures after a model switch are expected model differences. Add the parameters above to restore the features; to make it work with any model without code changes, expose these switches as `.env` configuration (consistent with the existing `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` design).

**Q: Old sessions have no thinking process?**  
A: Those sessions were created before the code stored reasoning into checkpoints; only sessions created after that change have full reasoning.

**Q: I changed server.py but nothing happened?**  
A: Restart the server. The frontend `chat.html` is read from disk on each request, so it needs no restart.

**Q: Can checkpoints.db be deleted?**  
A: Deleting it loses all session history. Don't delete it while the service is running (there are also `-wal` / `-shm` companion files).

---

## 10. Design Trade-offs and Pitfalls

<details>

<summary>**Why switch from a hand-written loop to a LangGraph graph?**</summary>

The early `server.py` was a hand-written ReAct loop (maintaining messages itself), later refactored into a graph to adopt LangGraph's state / checkpointer / multi-window capabilities. Trade-offs:

- **Gained**: a complete graph architecture + official memory mechanism (checkpointer), less code, and a foundation for multi-session / time travel / HITL extensions
- **Lost**: state is managed by the framework, making pass-through more "roundabout"; token-by-token reasoning needs unconventional means (raw httpx inside the node + get_stream_writer)

</details>

<details>

<summary>**Why not use the high-level create_agent() API?**</summary>

SSE parsing must be controlled inside the node to obtain token-by-token reasoning and push events; `create_agent()` is too deeply encapsulated to insert that logic. A hand-written StateGraph gives full control.

</details>

<details>

<summary>**Why count rounds and tool calls separately?**</summary>

In one round the model may return multiple tool_calls (one HTTP request, N tool invocations). A "round" is a model call; a "tool call count" is the number of tools actually executed — 5 rounds × 2 = 10 calls. The two have different responsibilities and must be gated separately. `display_round` is display-only; `tool_calls_used` is the basis for the hard limit.

</details>

<details>

<summary>**Why is force_finish necessary?**</summary

Simply replying with a ToolMessage telling the model "limit reached" is not enough — a stubborn model may ignore the hint and keep calling tools, causing an infinite loop. Once the limit is hit, `force_finish` is set and the routing layer forces END: a deterministic fallback for not trusting model output.

</details>

<details>

<summary>**How are time travel / resume-from-breakpoint / HITL categorized?**</summary

LangGraph stop states fall into two categories: **current breakpoint** (the graph pauses at a node and can resume from there) and **historical point** (a historical snapshot in a checkpoint that can be revisited). HITL (human-in-the-loop) is a variant of the former — using `interrupt()` to pause at a node and wait for human input. This project currently uses checkpoint historical replay (multi-session switching + history display), not interrupt/HITL.

</details>

---

## 11. License and Acknowledgments

This project is for learning and demonstration purposes. It depends on open-source / commercial services such as LangGraph, LangChain, FastAPI, and Bocha Search; please comply with their respective license terms when using it.

---

*Document version: 2026-12-10 · Compiled from the project's actual code and development discussions*
