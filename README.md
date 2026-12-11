# ReAct Agent · 流式联网搜索聊天应用

一个基于 **FastAPI + LangGraph 1.2 + &#x20;**&#x7684;流式聊    天应用。浏览器端实时展示模型的**思维链（reasoning）**、**工具调用过程**、**工具返回结果**和**最终回答**；后端用 LangGraph 图结构管理 ReAct 循环，用 SQLite checkpointer 持久化多会话历史。

---

## 目录

- [1. 功能特性](#1-功能特性)
- [2. 快速开始](#2-快速开始)
- [3. 依赖说明](#3-依赖说明)
- [4. 配置指南](#4-配置指南)
  - [4.1 博查搜索](#41-博查搜索工具必需)
  - [4.2 LLM 模型](#42-llm模型必需)
  - [4.3 可选参数](#43-可选参数)
  - [4.4 如何配置工具](#44-如何配置工具给模型增加修改工具)
  - [4.5 如何配置提示词](#45-如何配置提示词)
- [5. 项目结构](#5-项目结构)
- [6. 架构与核心技术](#6-架构与核心技术)
  - [6.1 整体架构](#61-整体架构)
  - [6.2 ReAct 循环与图结构](#62-react-循环与图结构)
  - [6.3 State / Reducer / MessagesState](#63-state--reducer--messagesstate)
  - [6.4 Checkpoint 与短期记忆](#64-checkpoint-与短期记忆)
  - [6.5 逐字思维链的实现（关键决策）](#65-逐字思维链的实现关键决策)
  - [6.6 工具：博查联网搜索](#66-工具博查联网搜索)
  - [6.7 循环与工具调用次数防护](#67-循环与工具调用次数防护)
  - [6.8 Token 统计](#68-token-统计)
  - [6.9 日期上下文注入](#69-日期上下文注入)
- [7. SSE 事件契约](#7-sse-事件契约)
- [8. API 接口](#8-api-接口)
- [9. 前端说明](#9-前端说明)
- [10. 设计取舍与踩坑记录](#10-架构取舍与踩坑记录)
- [11. 常见问题](#11-常见问题)

---

## 1. 功能特性

- **逐字流式输出**：思维链、正文逐字推送到浏览器；工具调用有 loading 状态，结果可展开/收起
- **按轮展示**：模型每次请求算一轮，思维链/工具/回答归属到对应轮次
- **对话上下文**：同一会话自动携带历史消息（system 常驻 + 全部历史），多轮追问能理解「它」「刚才」等指代；新会话彼此隔离
- **ReAct 自主决策**：模型自行判断是否联网搜索、搜几次、何时停止（不靠硬编码轮数）
- **联网搜索**：博查（Bocha）Web Search（需要去申请key) 
- **工具调用硬上限**：按工具名计数，单个工具一轮最多 3 次，超限拒绝执行并让模型基于已有信息收敛（防死循环）
- **Checkpoint 持久化**：用 SQLite 保存会话 state 快照，刷新页面、重启服务后历史仍在；支持按 thread_id 切换多个会话
- **多会话管理**：左侧会话列表、新建/切换/删除历史、历史消息完整回显（含思维链与工具结果）
- **Markdown 渲染**：标题、粗体、链接、列表、表格
- **Token 统计**：最终卡片显示本轮总计 / 输入命中 / 输入未命中 / 输出 token
- **优雅降级**：撞到工具上限时，模型基于已有结果直接给出诚实的部分答案，而不是报错

---

## 2. 快速开始

### 2.1 环境要求

- Python 3.10+（开发验证用 3.13）
- Windows / macOS / Linux 均可

### 2.2 安装依赖

```bash
# 1) 创建虚拟环境
python -m venv .venv

# 2) 激活（Windows）
.venv\Scripts\activate
#    macOS / Linux: source .venv/bin/activate

# 3) 安装依赖（见下方依赖说明）
pip install fastapi uvicorn httpx aiosqlite langgraph langgraph-checkpoint-sqlite langchain-core
```

### 2.3 配置

```bash
cp .env.example .env
```

编辑 `.env`，填入三个必需项（详见 [第 4 节](#4-配置指南)）：

```ini
BOCHA_API_KEY=你的博查Key
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen3.7-plus
LLM_API_KEY=你的百炼Key
```

### 2.4 启动

```bash
python server.py
```

浏览器打开 **<http://127.0.0.1:8000>** 即可使用。

> ⚠️ **注意**：必须通过 `http://127.0.0.1:8000` 访问页面，不要在编辑器里直接双击打开 `chat.html`。  
> 页面的 `fetch('/api/chat')` 是相对路径，只有从后端服务访问时才会命中正确的接口；直接打开本地文件会报 `Failed to fetch`。

---

## 3. 依赖说明

运行所需 Python 包（本项目验证过的版本）：

| 包                                     | 作用                                                     |
| ------------------------------------- | ------------------------------------------------------ |
| `fastapi` (0.165.2)                   | Web 框架，提供 `/api/chat` SSE 接口与静态页面                      |
| `uvicorn` (0.56.0)                    | ASGI 服务器                                               |
| `httpx` (0.29.0)                      | 异步 HTTP 客户端，直连 LLM 原始 SSE（逐字思维链的关键）                    |
| `langgraph` (1.2.25)                  | 图编排框架，StateGraph / get_stream_writer / astream         |
| `langgraph-checkpoint-sqlite` (3.1.3) | SQLite checkpointer（`AsyncSqliteSaver`），会话持久化          |
| `aiosqlite` (0.22.1)                  | 异步 SQLite 驱动                                           |
| `langchain-core` (1.9.1)              | 消息类型（HumanMessage/AIMessage/ToolMessage/SystemMessage） |
| `langchain-openai` (1.8.7)            | `react_agent.py` 旧版脚本用                                 |
| `langchain` (1.5.2)                   | `react_agent.py` 旧版脚本用（create_agent/middleware）        |
| `sse-starlette` (3.7.1)               | SSE 支持（当前主服务实际用 FastAPI 原生 StreamingResponse）          |

安装示例：

```bash
python -m venv .venv
# Windows
.\.venv\Scripts\pip install fastapi uvicorn httpx langgraph langgraph-checkpoint-sqlite aiosqlite langchain-core langchain-openai langchain
# macOS / Linux
source .venv/bin/activate
pip install fastapi uvicorn httpx langgraph langgraph-checkpoint-sqlite aiosqlite langchain-core langchain-openai langchain
```

### 关于 langgraph 目录（重要）

本工作区里的 `langgraph/` 是**源码克隆目录**（langchain-ai/langgraph），并且 `.venv` 里有一个 editable 安装指针 `_editable_impl_langgraph.pth` 指向 `./langgraph/libs/langgraph`。也就是说**当前服务实际运行的是这份源码，不是 pip 发布的 wheel**。

- 打包给别人时，如果你希望对方用**pip 官方版本**（1.2.25），可以**不带这个 `langgraph/` 目录**，只要对方环境 `pip install langgraph>=1.2` 即可——项目代码只用到标准 API（StateGraph / MessagesState / get_stream_writer / AsyncSqliteSaver），官方 wheel 均包含。
- 如果你选择连 `langgraph/` 一起打包，则必须保留 `.venv` 中的 editable 指针，且路径要匹配——否则会加载出错。**推荐前者：不带 langgraph/，让对方 pip 安装。**

---

## 4. 配置指南

复制 `.env.example` 为 `.env`，填入三类密钥相关配置：

### 4.1 博查搜索（工具，必需）

- 注册：<https://open.bochaai.com>
- 填入 `BOCHA_API_KEY`
- API：`POST https://api.bochaai.com/v1/web-search`，Bearer Token
- **坑点**：实际响应比官网文档多一层 `data` 包装（`{code, msg, data: {webPages: {value: [...]}}}`），`bocha_search.py` 的 `_body()` / `extract_pages()` 已兼容
- 返回三类结果：网页 `webPages`、图片 `images`、视频 `videos`（视频常为 null，代码已兼容）

### 4.2 LLM（模型，必需）

项目用 OpenAI 兼容协议调 LLM，三个变量：

```env
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen3.7-plus
LLM_API_KEY=sk-xxxx
```

- 当前配置是**阿里云百炼（DashScope）兼容模式 + qwen3.7-plus**
- 换成任何 OpenAI 兼容服务（DeepSeek、OpenAI、其他百炼模型）**只改这三个变量，代码零改动**
- 百炼新用户有免费额度（每模型约 100 万 token，90 天，需实名认证，仅华北 2 北京地域）；额度耗尽会返回 `insufficient_quota` / `Arrearage`，换 Key 或充值即可
- **模型要求**：需要支持 `delta.reasoning_content` 流式字段才有思维链展示；没有该字段的模型也能用，只是没有思考过程显示

### 4.3 可选参数

- `BOCHA_API_ENDPOINT`：自定义搜索端点
- `MAX_TOOL_CALLS`（写在 `server.py` 顶部，默认 3）：单个工具在一次用户提问内的调用硬上限

### 4.4 如何配置工具（给模型增加/修改工具）

工具用 **OpenAI tools JSON Schema** 定义，集中在 `server.py` 的 `TOOLS_SCHEMA` 常量里（约第 76 行）。要让模型多一个工具，分三步：

**第一步：在 `TOOLS_SCHEMA` 里声明工具**（模型靠这段描述决定何时调用）

```python
TOOLS_SCHEMA = [
    # 已有的搜索工具
    {"type": "function", "function": {...}},
    # 新增一个"获取天气"工具
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询指定城市的当前天气。当用户问天气、气温、是否下雨时必须调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如'北京'"},
                },
                "required": ["city"],
            },
        },
    },
]
```

> 要点：`description` 写得越清楚，模型调用越准；`required` 列出必填参数；参数要有 `type` 和 `description`。

**第二步：在 `tools_node` 里实现执行逻辑**（约第 325 行）

```python
for tc in last.tool_calls:
    name = tc["name"]
    if name == "bocha_search":
        text = await do_search(...)
    elif name == "get_weather":
        text = await get_weather(tc["args"]["city"])   # 你的实现
    ...
    results.append(ToolMessage(content=text, tool_call_id=tc["id"], name=name))
```

> 要点：每个 tool_call 都要回一条带 `tool_call_id` 的 `ToolMessage`，否则模型会认为工具没结果。同步函数用 `await asyncio.to_thread(...)` 包一下，避免阻塞事件循环。

**第三步：在提示词里说明何时用**（见 4.5）

改完 `server.py` **需重启服务**才生效。

**已内置工具的参数**：`bocha_search` 支持 `query`（必填）、`freshness`（时间范围）、`count`（条数 1–50）。

### 4.5 如何配置提示词

系统提示词在 `server.py` 顶部的 `SYSTEM_PROMPT` 常量（约第 53 行），是**一整段字符串拼接**。改这里就能改变模型的行为准则：

```python
SYSTEM_PROMPT = (
    "你是一个配备联网搜索能力的助手。……"     # 角色定义
    "\n决定调用 bocha_search 时，需要注意以下几点：\n"
    "1、状态评估：……\n"
    "2、策略制定：……\n"
    "3、循环终止：……\n"
    "4、整合报告：……\n"
    "5、针对一轮对话同一个工具最多调用3次，……"   # ← 工具次数软约束
)
```

**配置要点**：

1. **工具使用规则**：明确告诉模型「什么情况必须调用工具、什么情况直接回答」（当前：时效性问题必须搜，寒暄/纯逻辑直接答）
2. **次数约束**：提示词里的「最多 N 次」是**软约束**，模型无法精确自数；真正兜底靠 `MAX_TOOL_CALLS` 硬上限（见 4.3）。**两者要改成一致**，否则会出现「模型按提示词发 3 个调用、代码只放行 2 个」的错位
3. **日期不用写**：当前日期由 `today_context()` 自动追加到提示词尾部（见 6.9），别在 `SYSTEM_PROMPT` 里硬编码日期
4. **前缀稳定性**：`today_context()` 拼在**尾部**，就是为了保持固定前缀、保住 prompt 缓存（KV Cache）命中率

**同步提示词的三处**：项目里 `server.py`、`react_agent.py`、`react_agent_manual.py` 各有一份 `SYSTEM_PROMPT`。如果改了提示词且想让旧版参考脚本保持一致，三处都要改；只用主服务的话改 `server.py` 一处即可。

> 小技巧：改完提示词想快速验证，发一个会触发工具的问题，看 SSE 事件里模型是否按新规则调用（如是否带 `freshness` 参数、一轮发了几个 tool_calls）。

---

## 5. 项目结构

```
项目根目录/
├── server.py            # 主服务：FastAPI + LangGraph 图 + SSE（核心）
├── chat.html            # 前端单页：会话侧栏 + 流式消息渲染
├── bocha_search.py      # 博查搜索封装 + .env 读取 + 结果格式化
├── react_agent.py       # 旧版：高层 create_agent 版 ReAct（参考用，主服务不依赖）
├── react_agent_manual.py# 旧版：手写 StateGraph 版 ReAct（参考用，主服务不依赖）
├── .env                 # 你的密钥（不打包）
├── .env.example         # 配置样例
├── .gitignore
├── checkpoints.db       # SQLite 会话历史（运行时生成，可不打包）
│   ├── checkpoints.db-shm
│   └── checkpoints.db-wal
├── langgraph/           # 源码克隆 + editable 安装（见上文说明，可不打包）
└── .venv/               # Python 环境（不打包，对方自己建）
```

主服务 `server.py` **只依赖** `bocha_search.py`；两个 `react_agent*.py` 是历史参考脚本，可删。

---

## 6. 架构与核心技术

### 6.1 整体架构

```
浏览器 (chat.html)
   │  POST /api/chat  {message, thread_id}
   ▼
FastAPI (server.py)
   │  graph.astream(initial, config, stream_mode=["custom","updates"])
   ▼
LangGraph 图: START → model ⇄ tools → END
   │                  │
   │                  ├─ 裸 httpx 读 LLM 原始 SSE → get_stream_writer() 推事件
   │                  └─ AIMessage / ToolMessage 写回 state
   ▼
AsyncSqliteSaver → checkpoints.db（按 thread_id 持久化）
   │
   └─ SSE 事件流回浏览器：reasoning / tool_start / tool_result / content / usage / limit / done
```

**关键设计**：前端事件契约（SSE 事件类型）从项目最初的手写循环版本一直保持不变，后续重构为 LangGraph 图结构时前端无需改动。

### 6.2 ReAct 循环与图结构

图只有两个业务节点（加 START/END 共 4 个节点）：

```python
builder = StateGraph(GraphState)
builder.add_node("model", model_node)
builder.add_node("tools", tools_node)
builder.add_edge(START, "model")
builder.add_conditional_edges("model", route_after_model, {
    "tools": "tools", "__end__": END,
})
builder.add_edge("tools", "model")   # 工具执行完回到模型
```

- `model_node`：调 LLM，逐字推 reasoning/content，拼 tool_calls；把完整 AIMessage（含 reasoning 到 additional_kwargs）写回 state
- `tools_node`：执行工具，推 tool_result，把 ToolMessage 写回 state；按工具名计数，超限拒绝执行
- `route_after_model`：模型有 tool_calls 且未强制收尾 → tools；否则 END
- **没有 summarize 节点**：早期版本有，后来把「撞限后无工具总结」内化进 model_node（当 `force_finish` 为真时不传 tools，模型自然输出文本），图更简洁

### 6.3 State / Reducer / MessagesState

`GraphState` 继承 `MessagesState`：

```python
class GraphState(MessagesState):
    display_round: int        # 展示轮次，每调一次模型 +1（不做上限）
    tool_calls_used: dict     # 工具名 → 已调用次数（硬上限依据）
    force_finish: bool        # 超限后置位，强制下一轮 END（防死循环）
    usage_total: dict         # token 累计
```

- `messages` 字段由 `MessagesState` 提供，自带 **`add_messages` reducer**：新消息是**追加**而非覆盖，这是多轮对话能自然累积的前提
- 其他字段是普通字段，**覆盖写回**（每次节点返回新值）
- 为什么不用「messages 直接累加、不销毁」？—— 因为换了图结构后，state 归框架管，每次 `astream()` 从 initial 开始、跑完就结束；要跨请求保留得自己捞完整 state 存全局，而 `astream(updates)` 只给增量。用 checkpointer 反而是最省事的方案（见下）

### 6.4 Checkpoint 与短期记忆

- **Checkpointer = 线程级短期记忆**：保存图的 state 快照，按 `thread_id` 访问
- 用 `AsyncSqliteSaver`，SQLite 落盘到 `checkpoints.db`（`checkpoints`/`writes` 两张表），**服务重启后历史仍在**
- 图的编译是**异步懒加载单例**（`get_graph()`）：aiosqlite 连接必须在事件循环里创建；模块 import 时没有事件循环，所以第一次请求时才构建
- 每个用户提问带 `thread_id`（前端 localStorage 保存，新建对话生成新 UUID）
  - 新会话：initial 传 `[SystemMessage, HumanMessage]`
  - 老会话：只传 `[HumanMessage]`，历史由 checkpointer 自动恢复并累加
- **每轮请求开头重置** `tool_calls_used={}` / `force_finish=False` / `usage_total={}` / `display_round=0`——所以「同一工具最多 3 次」是**每轮独立计数**，与上一轮无关
- **踩坑**：
  - 同步 `SqliteSaver` 不支持 `astream()`（NotImplementedError），必须 `AsyncSqliteSaver`
  - `from_conn_string` 是上下文管理器、退出即关连接，图长期运行要自己 `await aiosqlite.connect(DB)` 持有连接
  - `AsyncSqliteSaver.list()` 是同步 generator，主线程调用抛 InvalidStateError，要用 **`alist()`**
  - `alist()` 遍历时若再调 `aget_state()`，同一连接并发查询会**死锁**；列表接口只遍历一次 alist，直接从快照 `channel_values` 取消息
  - `StateSnapshot` 没有 `.checkpoint` 属性；取会话时间用 `checkpointer.alist(config, limit=1)`

### 6.5 逐字思维链的实现（关键决策）

**问题**：LangChain / LangGraph 的消息流里，`reasoning_content`（思维链）不会被映射成 AIMessage 的标准字段；`agent.stream(stream_mode="messages")` 里 AIMessage 是整块到达的。拿不到逐字思考过程。

**方案**（LangGraph 1.2 的新能力）：在 `model_node` 里**用裸 httpx 直接读 LLM 原始 SSE**，自己解析 `delta.reasoning_content` / `delta.content`，每来一块就用 `get_stream_writer()` 推成 custom 事件：

```python
if delta.get("reasoning_content"):
    reasoning_parts.append(delta["reasoning_content"])
    writer({"type": "reasoning", "text": delta["reasoning_content"], "round": round_label})
if delta.get("content"):
    content_parts.append(delta["content"])
    writer({"type": "content", "text": delta["content"], "round": round_label})
```

前端订阅 `stream_mode="custom"`，拿到逐字事件实时渲染。**同时**把完整消息（AIMessage 含 reasoning 到 `additional_kwargs.reasoning_content`）写回 state，供历史回显——这样「实时」和「历史」看到的内容一致。

> 这也是为什么不用 `create_agent()` 高层 API：需要节点内自己控制 SSE 解析与事件推送。

### 6.6 工具：博查联网搜索

工具以 **OpenAI tools JSON Schema** 形式传给模型（`TOOLS_SCHEMA`），模型自主决定是否调用、传什么参数：

| 参数          | 说明                                                            |
| ----------- | ------------------------------------------------------------- |
| `query`     | 搜索关键词（必填）                                                     |
| `freshness` | 时间范围，noLimit/oneDay/oneWeek/oneMonth/oneYear 或具体日期，默认 noLimit |
| `count`     | 结果条数 1–50，默认 10                                               |

- 底层 `bocha_search.py`：`bocha_web_search()` 调博查 API，`extract_pages/images/videos()` 解析三类结果，`format_results()` 格式化成带来源链接的文本
- `tools_node` 里用 `await do_search(...)`（内部 `asyncio.to_thread` 包同步调用）避免阻塞事件循环
- 模型一次可返回**多个** tool_calls（数组），ToolNode 风格逐个执行并各回一条 ToolMessage（`tool_call_id` 配对）


### 6.7 循环与工具调用次数防护

**理念**：模型输出视为「不可信计划」，执行权在编排层。用确定性代码约束流程，模型负责语义。

本项目已有两层：

1. **提示词软约束**：SYSTEM_PROMPT 第 5 条「一轮对话同一个工具最多 3 次」
2. **代码硬上限**（`MAX_TOOL_CALLS=3`）：`tools_node` 按工具名计数，达到上限的工具**不执行**，回 ToolMessage 告知模型已达上限；同时置 `force_finish=True`，下一轮若模型还请求工具，`route_after_model` 强制 END —— 防止模型无视提示导致无限循环

**优雅降级**：超限后模型收到「请基于已有结果直接作答」的 ToolMessage，会生成诚实的部分答案（而非硬抛异常或返回一句错误提示）。前端收到 `limit` 事件显示提示条。

**讨论过但未全部实施的业界防线**（供参考）：

- `recursion_limit`：图调度层兜底（数超级步，一次工具往返约 2 步），默认 25，生产建议显式设置
- 重复调用检测：对 `(工具名, 规范化参数)` 做哈希指纹，连续 2~3 次且无进展就干预；**重复本身不是错，重复且无进展才是**
- 墙钟 deadline / token 预算：在**下一次调用前**检查（事后记账会突破）
- `ModelCallLimitMiddleware` / `ToolCallLimitMiddleware`（LangChain 官方）：限模型调用次数 / 工具调用次数；自定义 StateGraph 用不了 middleware，需自己在节点里实现
- 优雅降级阶梯：无工具总结调用 → 部分结果+说明 → 转人工 → 干净失败

### 6.8 Token 统计

- `call_llm_raw` 从 LLM SSE 的 usage chunk 取数（**坑**：usage 在最后一个独立 chunk 的**顶层**且 `choices` 为空，必须在 `if not choices: continue` 之前捕获）
- `_accumulate_usage()` 跨轮累加：`prompt_tokens` / `completion_tokens` / `total_tokens`，以及 `cached_tokens`（输入缓存命中）和 `reasoning_tokens`（输出中的思考链，也计费）
- `usage_total` 写回 state 并随 `done` 事件回传；前端在最终卡片底部显示：总计 / 输入命中 / 输入未命中（= prompt − cached）/ 输出
- 多轮搜索时每轮 prompt 含完整历史，token 增长很快；缓存命中（cached_tokens）能省一部分

### 6.9 日期上下文

LLM 没有内部时钟。本项目在每次请求把**当前日期**注入到 system prompt 尾部（`today_context()`，北京时间、精确到天、中文人话+星期）。

- **为什么精确到天**：带秒的时间戳每次都不同，会让 prompt 缓存（KV Cache）命中率归零、TTFT 暴涨
- 拼在 prompt **尾部**，保持固定前缀不变，保住缓存前缀
- Windows 无 tzdata，用固定 UTC+8 偏移（`timezone(timedelta(hours=8))`）而非 `ZoneInfo`

---

## 7. API 接口

| 方法   | 路径                         | 说明                                                |
| ---- | -------------------------- | ------------------------------------------------- |
| GET  | `/`                        | 返回前端页面 `chat.html`                                |
| POST | `/api/chat`                | 流式对话，body: `{message, thread_id}`，返回 SSE          |
| GET  | `/api/sessions`            | 会话列表：`{thread_id, title, message_count, updated}` |
| GET  | `/api/history/{thread_id}` | 指定会话的完整消息（含 reasoning/round/tool 结果）              |

**SSE 事件类型**（`POST /api/chat`）：

| event         | data                                                                                | 说明            |
| ------------- | ----------------------------------------------------------------------------------- | ------------- |
| `session`     | `{thread_id}`                                                                       | 会话 ID（前端保存）   |
| `reasoning`   | `{text, round}`                                                                     | 思维链逐字         |
| `content`     | `{text, round}`                                                                     | 正文逐字          |
| `tool_start`  | `{tools, round}`                                                                    | 工具开始（loading） |
| `tool_result` | `{id, name, text}`                                                                  | 工具返回结果        |
| `usage`       | `{prompt_tokens, completion_tokens, total_tokens, cached_tokens, reasoning_tokens}` | token 累计      |
| `limit`       | `{tool, limit, message}`                                                            | 工具撞上限         |
| `done`        | `{reason, tool_calls, usage}`                                                       | 结束            |
| `error`       | `{message}`                                                                         | 错误            |

调用示例：

```bash
curl -N -X POST http://127.0.0.1:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "今天有什么科技新闻？", "thread_id": "test-1"}'
```

---

## 8. 前端说明

`chat.html` 是单文件应用，无构建步骤：

- **会话侧栏**：默认展开可折叠，列出历史会话（相对时间显示：今天 HH:MM / 昨天 / 前天 / 三天前 / 四天前 / 更早 MM-DD HH:MM），顶部「＋ 新建对话」
- **消息展示**：按轮分组（第 1 轮 / 第 2 轮…），每轮含思考过程（紫）/ 工具卡片（青，可展开结果）/ 回答（蓝，Markdown 渲染含表格）
- **复制**：鼠标悬停消息卡片，气泡下方出现时间 + 复制图标；用户消息右下角、回答左下角
- **token 统计**：最终卡片底部显示
- **历史回显**：切换到旧会话时，从 `/api/history` 拉取并按相同结构渲染（思考过程、工具结果都还原）
- **localStorage**：保存当前 `thread_id`，刷新页面继续当前会话
- **注意**：必须通过 `http://127.0.0.1:8000` 访问（页面和 API 同源）。直接双击打开 `chat.html` 或用静态预览会导致 `fetch('/api/chat')` 失败（Failed to fetch）

---

## 9. 常见问题

**Q：前端报 "Failed to fetch"？**  
A：页面来源不对。必须通过 `http://127.0.0.1:8000` 访问，不要直接打开本地 HTML 文件。

**Q：报 `insufficient_quota` / `Arrearage` / 403？**  
A：LLM 账户额度不足或 Key 无效。换 Key、充值，或换其他 OpenAI 兼容模型（改 `.env` 三个变量）。

**Q：没有思考过程显示？**  
A：模型在流式响应里没返回 `delta.reasoning_content` 字段。服务端逻辑是「有字段就推、没有就不推」，所以这是**模型/端点特性问题，不是代码 bug**。

**Q：换成 qwen3-vl-plus 等模型后，思考链和 Token 统计都没了？**  
A：**两个问题根因相同**——都是 DashScope OpenAI 兼容**流式模式**下这些可选字段默认不返回，需在请求体里显式要求：

| 问题 | 直接原因 | 请求体加的参数 |
|---|---|---|
| 思考链不显示 | 流式默认只有 `delta.content`，不返回 `delta.reasoning_content`，服务端因此不推 `reasoning` 事件 | `"enable_thinking": true` |
| 没有 Token 统计 | 流式每个 chunk 的 `usage` 都是 `null`，末尾也没有独立 usage chunk，累计始终为空 | `"stream_options": {"include_usage": true}` |

在 `server.py` 的 `call_llm_raw()` 里，`payload` 目前只有 `model/stream/messages/temperature`（约第 136 行）。按上面两项补进去即可：

```python
payload = {
    "model": MODEL, "stream": True, "messages": messages, "temperature": 0,
    "enable_thinking": True,                          # 要思考链
    "stream_options": {"include_usage": True},        # 要 token 统计
}
```

**注意事项**：

1. **`enable_thinking` 不是通用参数**：它是 DashScope / 通义系的开关。换成 DeepSeek、OpenAI 原生等模型时，该参数可能被忽略（无妨）或被严格校验的端点**拒绝并返回 400**。建议把它做成可选配置（如从 `.env` 读入 JSON 字符串 merge 进 payload），而不是写死；或在收到参数错误时自动去掉重试一次
2. **`stream_options.include_usage` 相对通用**：属于 OpenAI 官方字段，DashScope / DeepSeek 等大多支持；不被支持时通常只是没有统计，不会报错
3. **字段缺失时前端会自然降级**：没有 `reasoning` 事件就不显示思维链块，没有 usage 就 token 栏为空——不会出现报错，只是少了信息
4. **验证方法**：直接 curl 打 `/api/chat`，看 SSE 里是否出现 `event: reasoning` 和 `event: usage`

**结论**：换模型后这两个功能失效是预期内的模型差异。按上表加参数即可恢复；若要「换任何模型都不用改代码」，建议把这两个开关做成 `.env` 配置项（与现有 `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` 的设计一致）。

**Q：历史会话没有思考过程？**  
A：早期会话创建时代码还没把 reasoning 存进 checkpoint，只有改造后新建的会话才有完整思考过程。

**Q：改了 server.py 但没生效？**  
A：需要重启服务。前端 `chat.html` 每次请求从磁盘读，无需重启。

**Q：checkpoints.db 能删吗？**  
A：删除会丢失所有会话历史。服务运行时不要删（还有 `-wal`/`-shm` 伴随文件）。

---

## 10. 架构取舍与踩坑记录

<details>

<summary>**为什么从手写循环改成 LangGraph 图？**</summary>

早期 `server.py` 是手写 ReAct 循环（自己维护 messages），后来为接入 LangGraph 的 state / checkpointer / 多窗口能力重构为图结构。取舍：

- **得**：图架构 + 官方记忆机制（checkpointer）能力完整，代码量小，多会话/时间旅行/HITL 等扩展有基础
- **失**：state 归框架管，透传机制变「绕」；逐字 reasoning 需要非常规手段（节点内裸 httpx + get_stream_writer）

</details>

<details>

<summary>**为什么不用 create_agent() 高层 API？**</summary>

需要在节点内自己解析 LLM 原始 SSE 来拿逐字 reasoning 并推事件，`create_agent()` 封装太深、无法插入这段逻辑。手写 StateGraph 才能完全控制。

</details>

<details>

<summary>**轮次（round）与工具调用次数为什么要分开计数？**</summary>

模型一轮可返回多个 tool_calls（一次 HTTP 请求，N 个工具调用）。「轮次」是模型调用次数，「工具次数」是实际执行的工具数，5 轮 × 2 个 = 10 次。两者职责不同，必须分别设闸。`display_round` 只做展示，`tool_calls_used` 才是硬上限依据。

</details>

<details>

<summary>**为什么 force_finish 是必需的？**</summary>

只回 ToolMessage 告诉模型「已达上限」不够——顽固模型可能无视提示继续调工具，导致无限循环。`force_finish` 一旦超限就置位，路由层强制 END，这是对模型输出不信任的确定性兜底。

</details>

<details>

<summary>**时间旅行 / 断点续跑 / HITL 怎么归类？**</summary>

LangGraph 的停止状态分两类：**当前断点**（图停在某个节点，可从此继续）和**历史点**（checkpoint 里的历史快照，可回溯）。HITL（人在回路）属于前者的变体——用 `interrupt()` 在某节点暂停等人工输入。本项目目前用到的是 checkpointer 的历史回放（多会话切换 + 历史回显），未用 interrupt/HITL。

</details>

---

## 11. 许可证与致谢

本项目为学习/演示用途。依赖 LangGraph、LangChain、FastAPI、博查搜索等开源/商业服务，使用时请遵守各自的许可条款。

---

*文档版本：2026-12-10 · 基于项目实际代码与开发讨论整理*
