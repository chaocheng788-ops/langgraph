# 虚拟组织 Agent · MVP（LangGraph 版）

基于 LangGraph 的可运行 MVP：前端 + 后端 + 数据库表 + REST 接口。
按 harness 工程方法落地三件事：**工具与技能可注册（含用户端）、短期记忆留存、三段式任务编排 + 质量守卫**。

> 本地运行、数据落在本机 SQLite；未配置 `.env` 时走本地假数据、不联网，配置后按 `.env` 调用模型服务。

---

## 1. 架构

```
浏览器（单页）
   │ REST
FastAPI 后端
   ├── registry.py   工具 / 技能注册表（系统内置 + 用户端注册）
   ├── memory.py     append-only 上下文事件（短期记忆）
   ├── llm.py        模型调用层（mock / OpenAI 兼容双模式）
   ├── guards.py     质量守卫：格式 / 业务逻辑 / 风险合规
   ├── graph.py      LangGraph 三段式编排
   └── db.py         SQLite（data/mvp.db）

LangGraph 图：
START → 规划 Agent（写「谁等谁」）→ 拓扑分层 → 生成 Agent ⇄（按批次循环）
      → 评估 Agent → 质量守卫
                        ├ 通过 → 输出 → END
                        └ 驳回 → 所有批次整份重做 / 终态驳回 → END

生成 Agent 每一轮执行「一整批」：批内岗位并发，屏障等齐后统一落库，再进下一批。
```

**三段式编排**

| 角色 | 职责 | 落库 |
|---|---|---|
| 规划 Agent | 梳理需求、拆步骤、按岗位分派，并为每步写出 `depends_on`（必须等谁） | `task_steps` |
| 拓扑分层 | 纯规则：依赖已满足的进同一批，批内并行、批间串行（不是模型决定） | `task_steps.layer` |
| 生成 Agent | 一批一次：批内并发产出，运行时按岗位动态挂载已注册的技能与工具，屏障等齐后落库 | `artifacts` |
| 评估 Agent | 独立负责成果验收、漏洞检测、合规审核 | `evaluations` |
| 质量守卫 | 最后关卡：格式校验、业务逻辑校验、风险合规校验；**全部通过才输出，不合格直接驳回** | `gate_checks` |

驳回策略：单次不合格 → 带着驳回原因整份重做（`layer_index` 归零、产出版本号 +1）；
超过 `MAX_RETRY` 上限 → 终态 `rejected`，**不输出任何成果**。上限设为 0 即为「一次不合格立即驳回」。

> 动态调度的完整说明见第 14 节。

---

## 2. 技术栈

| 层 | 选型 | 理由 |
|---|---|---|
| 编排 | LangGraph 1.x（显式 StateGraph + 条件边 + checkpointer） | 拆派催验是有状态流程；interrupt / checkpoint 天然支持人工拍板与恢复 |
| 后端 | FastAPI + Pydantic | 接口清晰、自带类型校验 |
| 数据库 | SQLite | MVP 零配置、单文件、可整体带走（生产可换 Postgres） |
| 前端 | 原生单页 HTML/JS/CSS | 无构建步骤，直接可开 |
| 模型 | 未配置 `.env` 时 mock；配置后走 OpenAI 兼容接口 | 零配置即可验证完整架构 |

---

## 3. 目录

```
virtual-org-mvp/
├── README.md
├── requirements.txt
├── schema.sql                 # 13 张表 + 索引
├── data/mvp.db                # 首次启动自动创建
├── backend/
│   ├── app.py                 # FastAPI 路由 + 静态托管
│   ├── db.py                  # 连接、建表、演示数据
│   ├── models.py              # 请求体
│   ├── registry.py            # 工具/技能注册 + 岗位编制 + 自定义工具试运行
│   ├── auth.py                # 本地账号与会话
│   ├── llm.py                 # 模型调用层
│   ├── memory.py              # 短期记忆
│   ├── guards.py              # 质量守卫
│   └── graph.py               # LangGraph 三段式编排
└── frontend/
    ├── index.html / landing.css / landing.js   # 宣传首页
    ├── workbench.html / workbench.css          # 工作台两栏布局
    ├── app.js                                 # 工作台交互
    └── style.css                              # 基础样式
```

---

## 4. 数据库表（schema.sql）

| 表 | 用途 |
|---|---|
| `organizations` | 组织空间（一家公司一份事实源） |
| `users` | 成员，MVP 两档角色 owner / member |
| `positions` | 岗位编制：职责、交付物、验收标准、边界（可新增 / 编辑 / 停用） |
| `tools` | 可注册工具（内置 + 自定义）；`schema_json` 参数规范、`config_json` 自定义配置 |
| `skills` | 可复用技能包；`spec_json` 保存 Skill 标准规范字段 |
| `position_skills` / `position_tools` | 岗位与技能/工具的挂载关系 |
| `tasks` | 任务主表（状态、当前节点、重试次数、驳回原因、成果） |
| `task_steps` | 规划 Agent 拆出的步骤 |
| `artifacts` | 生成 Agent 产出（含驳回重做的版本） |
| `evaluations` | 评估 Agent 的独立验收结论 |
| `gate_checks` | 质量守卫三项校验结果 |
| `context_events` | **append-only 短期记忆 / 节点轨迹** |
| `knowledge_docs` | P1 预留：知识底座（制度 / 手册，带版本与出处） |

---

## 5. REST 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查、模型模式、重试上限 |
| GET | `/api/bootstrap` | 组织 / 用户 / 岗位 / 工具 / 技能 / 处理器目录 |
| GET | `/api/onboarding/status` | 引导与空态共用：在编岗位数、能力数、是否需要配置 |
| POST | `/api/onboarding/restore-defaults` | 一键启用示例组织（只恢复预置项，需登录） |
| GET | `/api/registry/meta` | 配置页总数据：编制清单 + 可勾选能力 + 处理器目录 + Skill 规范模板与示例 |
| GET / POST | `/api/positions` | 岗位列表 / **新增岗位（勾选技能与工具）** |
| PUT / PATCH | `/api/positions/{id}` | 编辑岗位与挂载关系 / 启用停用 |
| GET / POST | `/api/tools` | 工具列表 / **注册自定义工具（含编译器类）** |
| PUT | `/api/tools/{id}` | **编辑工具**：名称、说明、参数 Schema、处理器、配置整体替换 |
| POST | `/api/tools/test` | 工具试运行：语法编译检查，不执行业务代码 |
| PATCH | `/api/tools/{id}` | 启用 / 停用 |
| GET / POST | `/api/skills` | 技能列表 / **按标准规范录入技能** |
| PUT | `/api/skills/{id}` | **编辑技能**：规范字段、正文、允许工具整体替换 |
| PATCH | `/api/skills/{id}` | 启用 / 停用 |
| GET / POST | `/api/tasks` | 任务列表 / 创建任务并同步执行三段式编排 |
| GET | `/api/tasks/{id}` | 任务详情（含成果与驳回原因） |
| GET | `/api/tasks/{id}/steps` | 规划步骤（含 `depends_on` 依赖数组与 `layer` 执行批次） |
| GET | `/api/tasks/{id}/artifacts` | 各版本产出 |
| GET | `/api/tasks/{id}/evaluations` | 评估结论 |
| GET | `/api/tasks/{id}/gates` | 质量守卫三项结果 |
| GET | `/api/tasks/{id}/context` | 短期记忆事件流 |
| GET | `/api/tasks/{id}/trace` | 节点执行轨迹 |
| POST | `/api/tasks/{id}/accept` | 老板验收通过（人工拍板点） |
| POST | `/api/tasks/{id}/reject` | 老板驳回 |

---

## 6. harness 工程方法如何落地

**① 工具 / 技能可注册，用户端也能注册**
`registry.py` 与 `tools` / `skills` 表构成注册表；`POST /api/tools`、`POST /api/skills` 即用户端注册入口，前端「工具与技能」页有表单。生成 Agent 每个步骤都从注册表按岗位动态读取当前启用的技能与工具，不需要改代码。
- **自定义工具**：两类受限处理器 —— `builtin`（内置能力）与 `compiler`（编译器 / 代码工具，如 GS 编译器）。可录入参数 JSON Schema、调用约定、语言与超时；编译器类能试跑语法编译检查。
- **Skill 标准规范**：按 SKILL.md 的 frontmatter + 正文录入（name / description / version / scenario / inputs / outputs / allowed-tools / 执行指令 / 验收标准），支持粘贴现成 SKILL.md 自动解析并预览生成结果。
- **安全边界**：处理器必须在白名单内；试运行只做语法检查（`node --check`、Python `compile`），**不执行业务代码**、不登记外部 HTTP 回调。

**② 短期记忆留存**
两层：`InMemorySaver` 作为 LangGraph checkpointer，按 `thread_id = task_id` 保存图状态；`context_events` 表以 append-only 方式持久记录模型可见事实与节点轨迹（`user/message`、`plan/step`、`assistant/message`、`tool/result`、`gate/result`、`node/transition`）。前端「记忆与轨迹」页可查。
这一步刻意对齐 harness 的「模型可见 ⇔ 已记录」：所有进入模型的内容都留痕，可复盘、可交接。生产环境把 checkpointer 换成 SqliteSaver / PostgresSaver 即可。

**③ 任务编排**
`graph.py` 用显式 `StateGraph`：节点与条件边完全可见，不是提示词里的隐式流程。规划 Agent 拆步骤 → 生成 Agent 循环完成各步 → 评估 Agent 独立验收 → 质量守卫终审 → 通过才 `finalize` 写成果。所有分支都是代码里的条件边，可测试、可回放。

---

## 7. 启动

```bash
cd virtual-org-mvp
python -m pip install -r requirements.txt
python -m uvicorn backend.app:app --reload --port 8000
```

打开 `http://127.0.0.1:8000`。首次启动自动建库并写入演示数据（1 个组织、6 个产品研发岗位、10 个技能、6 个工具）。

**接真实模型**：在项目根目录建 `.env`（已被 `.gitignore` 排除，**不要提交、不要写进文档**），服务启动时自动加载；系统环境变量优先级更高。

```dotenv
LLM_MODE=openai
LLM_BASE_URL=https://<你的百炼兼容地址>/compatible-mode/v1
LLM_API_KEY=<你的 API Key>
LLM_MODEL=<模型名>
MAX_RETRY=1
```

- 不建 `.env`、或 `LLM_MODE=mock` 时零配置跑通全链路（本地假数据，不联网）。
- 百炼 OpenAI 兼容接口：`POST {LLM_BASE_URL}/chat/completions`，`Authorization: Bearer <key>`；可用 `GET {LLM_BASE_URL}/models` 查可用模型名。
- **失败不再静默**：真实模型调用失败或返回无法解析时仍回退 mock 保证流程不中断，但会把原因写进 `GET /api/health` 的 `llm_last_error`、往 `context_events` 写一条 `system/notice`，并在交付物开头加「【降级提示】」——不会把演示数据伪装成真实成果。
- `GET /api/health` 只返回 `llm_mode / llm_configured / llm_last_error`，**不返回密钥**；前端界面也不展示模型信息（见第 13 节）。

> 当前已接入阿里云百炼 OpenAI 兼容接口，模型 `deepseek-v4.1-flash`，已实测真实生成（成果由模型产出，非 mock）。`deepseek-v4-flash-0731` 会返回 `403 AllocationQuota.FreeTierOnly`（免费额度用尽），切回该模型需充值或关闭「仅使用免费额度」模式。真实模型一次任务约 1–3 分钟（岗位数决定调用次数），前端在等待超过 2.5 秒后会显示「模型生成中」提示。

---

## 8. 两条验证路径

| 路径 | 操作 | 预期 |
|---|---|---|
| 正常通过 | 直接点「启动编排」 | 多步规划（覆盖全部产品研发岗位）、评估 pass、质量守卫三项全通过、`status=completed`、输出可验收交付物 |
| 质量守卫驳回 | 需求里加入 `【演示驳回】` | 生成内容含承诺性措辞 → 合规校验失败 → 驳回重做 → 达上限后 `status=rejected`、`result` 为空、驳回原因可见 |

也可以调用接口验证：

```bash
curl -X POST http://127.0.0.1:8000/api/tasks -H "Content-Type: application/json" -d "{\"title\":\"测试\",\"requirement\":\"汇总经营数据【演示驳回】\"}"
curl http://127.0.0.1:8000/api/tasks/{id}/gates
```

---

## 9. MVP 边界与后续

**已做**：1 个组织空间、1 类任务、6 个预置岗位（产品研发团队：产品经理 / UI 设计师 / 前端工程师 / 后端工程师 / 技术经理 / 测试工程师，可新增/编辑）、自定义工具与标准技能注册、三段式编排、**动态串并行调度**、**内置工具/技能的原生 function calling 回调**、质量守卫、短期记忆、注册登录与人工验收。

**明确不做**：多租户隔离（当前为单组织，本地账号不等于租户隔离）、知识底座/RAG（`knowledge_docs` 仅建表预留）、对外动作（只出草稿，不发送）、自定义流程设计器、插件市场、自动学习、按岗位拆独立子图与独立上下文（V2 再考虑）、取消广播（当前无中途取消入口）、**接入真实业务数据文件**、**编译器类工具在编排中执行代码**、**外部 HTTP 工具回调**。

**下一版**：知识底座带版本与出处（从跑过的任务里沉淀）、多租户与按岗位授权、把 checkpointer 换成持久化实现、行业岗位包。

**数据承诺**：所有数据落在本机 `data/mvp.db`，可整体导出或删除；默认不联网、不上传、不用于其他组织。

---

## 10. 宣传首页与注册登录（v0.2）

**产品决策：宣传页不放真正的「启动编排」。** 访客在首页输入框输入需求后，播放一段**模拟编排动效**（规划 → 生成 → 评估 → 质量守卫依次点亮 + 打字机输出），停在「注册后即可真实运行并保存」的转化点；登录后「试试看」才真正调用 `POST /api/tasks` 跑编排，并可一键进入工作台。这样未鉴权不会消耗模型、也不会产生无归属的数据。

**页面**

| 路径 | 文件 | 说明 |
|---|---|---|
| `/` | `index.html` + `landing.css` + `landing.js` | 宣传首页、大输入框、模拟演示、登录注册模态 |
| `/workbench.html` | `workbench.html` + `app.js` + `style.css` | 原工作台；未登录显示提示条，写操作 401 时提示登录 |

**动效**（纯 CSS / Canvas / JS，不依赖外部图片或 CDN，离线也能动）
Canvas 粒子网络（随鼠标高亮连线）、三团渐变光晕漂移、网格扫描光、渐变文字流光、输入框聚焦发光与按钮光泽扫过、placeholder 轮播、四节点依次点亮 + 流动连线 + 打字机终端、卡片 hover 悬浮与 SVG 图标摆动、滚动淡入、数字滚动、登录注册模态滑入与 tab 墨水条。全部尊重 `prefers-reduced-motion`。

**注册登录**

- 新增表：`auth_accounts`（PBKDF2-HMAC-SHA256 + 每账号随机盐，不存明文）、`auth_sessions`（随机 token + 过期时间）。
- 会话通过 **HttpOnly Cookie** `vo_session` 传递，服务端可随时失效，7 天过期；上 HTTPS 后把 `auth.set_cookie` 的 `secure` 改为 `True`。
- 接口：`GET /api/auth/me`、`POST /api/auth/register`（注册后自动登录）、`POST /api/auth/login`、`POST /api/auth/logout`。
- **写操作全部需要登录**：创建任务、注册工具/技能、启停、岗位创建、验收/驳回；只读接口保持开放以便访客预览。
- 密码至少 8 位；错误密码返回 401，重复邮箱返回 400。

**已验证的转化链路**：匿名创建任务 401 → 注册拿到 Cookie → `me` 返回账号 → 带 Cookie 创建任务 `completed`（`created_by` 为账号 id）→ 错误密码 401 → 登出后 `me` 为 null；宣传页 / 工作台 / CSS / JS 全部 200。

---

## 11. 工作台改版（两栏 + 极简操作）

**布局：左 + 中两栏，不设右侧栏。**

| 区域 | 内容 |
|---|---|
| 左侧 | 品牌 / 登录状态、「新建任务」大按钮、历史任务（可搜索）、底部「组织配置」分组：岗位编制 / 工具与技能 / 记忆与轨迹 |
| 中间 | 永远只做一件事：大输入框派任务 → 四节点过程动画 → 交付物与验收 |

岗位编制等低频配置点击后在中间展开面板，不占主舞台；不设第三栏，避免用户不知道该看哪。

**「不用想就会用」的设计**

- 一进页面只有一句话输入框 + 3 个示例 chip，点一下即填入；`Ctrl + Enter` 也能派任务。
- **未登录也能点「派给虚拟组织」**：页面内弹登录 / 注册框（不跳转、不丢输入），登录成功自动把刚才那句话继续派出去。
- 提交后四节点依次点亮 + 流动连线 + 终端日志；完成后直接给交付物与「验收通过 / 驳回 / 查看完整过程」。
- 左侧点历史任务即回看结果，不需要重新运行。
- 沿用宣传页视觉语言（粒子网络、渐变光晕、玻璃卡片、流光按钮、卡片悬浮），尊重 `prefers-reduced-motion`；窄屏自动改单列。

**文件**：`frontend/workbench.html` + `frontend/workbench.css` + 重写的 `frontend/app.js`；后端接口不变。
**验证**：`node --check` 通过；DOM id 与 JS 引用零缺失；页面 / CSS / JS 全部 200；带登录态的完整派任务链路复验通过（守卫三项通过、历史任务可查）。

---

## 12. 岗位编制与能力注册（v0.4）

**产品逻辑**：岗位是组织的最小单元，编制就是能力边界 —— 岗位勾选了哪些技能与工具，生成 Agent 在那一步就只能看到哪些。新增/编辑不改动任何编排代码。

**① 岗位编制页**

- 「＋ 新增岗位」打开表单：名称、部门类型（职能 / 业务）、职责、交付物、边界、合格标准（一行一条），以及**两组勾选芯片：已注册技能 / 已注册工具**。
- 支持编辑已有岗位（改挂载关系会整体替换）、停用 / 启用；停用的岗位不进入规划。
- 卡片直接显示这个岗位挂了哪些能力；顶部统计在编岗位、可挂载能力与平均挂载数。
- 新增岗位会进入规划拆解（mock 规划最多容纳 8 个岗位），并在生成步骤里带上它的能力清单。

**② 创建入口与编辑：先二选一。** 工具与技能页顶部是「＋ 新建能力」与两张选择卡（创建工具 / 创建技能）；选中后只展开对应表单，表单顶部分段控件可随时在两类之间切换，「收起」回到只显示已注册清单。原先两个并排表单已改为单表单，避免一次面对十几项输入。

**已注册清单里每一项都有「编辑」**：点开后自动展开对应表单并回填全部字段（含参数 Schema、编译器配置、Skill 规范字段与允许工具），按钮变为「保存修改」，正在编辑的卡片会高亮；另有「取消编辑」回到新建模式。编辑走 `PUT`，与新建共用同一套校验（处理器白名单、名称非空、规范必填、工具引用存在），`created_by` / `enabled` 保持不变，非法请求返回 400 且不会污染原记录。保存后岗位编制立即读到新内容，无需重建岗位。

**③ 自定义工具**

| 处理器类型 | 可选处理器 | 用途 |
|---|---|---|
| `builtin` | read_table / align_schema / compute_yoy / reconcile / add_citation / risk_scan | 复用平台能力，参数规范可自定义 |
| `compiler` | `js`（JS / GS，`node --check`）、`python`（`py_compile`）、`register_only`（仅登记调用约定） | 登记编译器类工具，如 GS 编译器 |

表单可填名称、说明、参数 JSON Schema、调用约定、语言、超时；「编译检查」按钮试运行语法校验，结果直接显示在终端框里。

**④ Skill 标准规范录入**

按 SKILL.md 结构录入，字段为 `name / description（何时使用）/ version / scenario / inputs / outputs / allowed-tools / 执行指令正文 / 验收标准`；允许调用的工具从已注册工具里勾选。可粘贴现成 SKILL.md 自动解析（含 `# 验收标准` 段落），并实时预览生成的规范文本；服务端保存结构化 `spec_json` 与正文，返回渲染好的 SKILL.md。

**新增 / 改动文件**：`schema.sql`（`tools.config_json`、`skills.spec_json`）、`backend/db.py`（旧库自动迁移补列）、`backend/models.py`、`backend/registry.py`、`backend/app.py`、`backend/graph.py`、`backend/llm.py`、`frontend/workbench.html`、`frontend/workbench.css`、`frontend/app.js`。

**安全边界**：处理器白名单 + 固定 argv + 超时 + 不执行业务代码；写操作全部需登录，未登录点击会在页面内弹登录框，登录成功后自动接着保存。
**附带防御**：`app.py` 的 `reject_bad_path` 中间件会拦截路径里 Windows 非法字符（如误把 Markdown 的 `**` 复制进地址栏），返回 404 引导页而不是 500 Internal Server Error。

**已验证**：匿名写操作 401 → 登录后注册 GS 编译器（合法脚本通过 / 错误脚本报错 / Python 语法报错 / 非法处理器 400）→ 按规范录入技能（返回 SKILL.md，缺规范字段 400）→ 新增岗位并勾选 → 编辑改名与替换挂载 → 停用/启用 → 引用不存在的工具 400 → 跑任务 `completed`、成果含能力配置、上下文留痕、守卫三项全通过。

---

## 13. 新用户引导、空态与模型策略（v0.5）

### ① 引导：不挡主路径，可跳过、可重开

**引导不是「先配置才能用」的门槛**（第一版的核心结论是零配置也能跑完第一个任务），所以它是非阻塞的右下角分步卡片，不铺遮罩、不写库、不强制填任何东西。

| 步骤 | 讲什么 | 可做的动作 |
|---|---|---|
| 1 认识它 | 一句话说清「虚拟组织」是什么 | 下一步 / 上一步 / 跳过 |
| 2 派任务 | 从输入框开始，不用先配置 | 「给我填个例子」一键填入示例需求 |
| 3 岗位编制 | 岗位决定谁来做 | 「去看岗位编制」直接跳配置页 |
| 4 工具与技能 | 能力决定能做什么 | 「去看工具与技能」直接跳配置页 |

- 首次进入自动弹出（延迟 650ms，页面先渲染完）；「跳过引导」写入浏览器 `localStorage`，之后不再自动弹。
- 右上角常驻「? 新手指引」，点击**从第 1 步重新完整引导**，与是否已跳过无关。
- 右上角 `×` 是「稍后再看」：不写完成标记，下次进来还会自动弹；「跳过引导」才是「不再自动弹」。
- 引导只负责带路，真正的数据仍由正常表单保存，所以随时重开不会破坏已有配置。

### ② 空态派任务：不拦截、不弹窗、三层兜底

先区分两种情况：**用户没自己配过 ≠ 真的空**。预置 5 岗 / 10 技能 / 6 工具本来就是产品的一部分，这种「没自己配」不该提醒（一提醒反而让人以为漏了什么）；只有在编岗位数为 0 才需要处理。

1. **事前**：输入框下方出现内联提示条（不是模态），给「一键启用示例组织」「去配置编制」「知道了」三个动作；用户完全不点也能直接派。
2. **事中**：`POST /api/tasks` 检测到无在编岗位时照常跑，写一条 `system/notice` 事件，成果前面加「【通用模式】」说明，明确告知本次没有岗位分工。前端首次派发时给一条不阻断的 toast。
3. **事后**：`POST /api/onboarding/restore-defaults` 一键恢复预置项，**只启用预置记录、补齐挂载关系，不动任何用户自建或已改名的记录**；恢复后同一句话立刻变成多岗位协同。

`GET /api/onboarding/status` 是引导与空态共用的判定源，`needs_setup` 只看在编岗位数——技能与工具是岗位的可选增强，不作为阻塞条件。

### ③ 模型：MVP 第一期隐藏，不提供切换

- **决定**：对外隐藏，不暴露模型选择、不显示 `mock` 字眼，界面状态只写「服务正常」。内部仍用 `LLM_MODE` / `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` 环境变量，由我们自己切换。
- 理由：目标客户是一人公司 / 小公司老板，模型选择对他是无意义的 technical detail，只会制造「我是不是选错了」的焦虑，并把注意力从「交付物能不能用」引到「哪个模型更聪明」；我们的价值主张是组织协同，不是模型能力。多模型还意味着各厂商 API 格式、上下文窗口、失败回退与成本差异，MVP 阶段成本远大于收益。定价按「组织空间 + 任务量」而非 token，隐藏模型才自洽。
- 不欺骗：不谎称自研模型，对外只说「内置智能引擎」；模型降级或调用失败必须如实落到轨迹里，不能静默。
- 什么时候开放：出现「客户自带 API Key」「私有化部署要求」「成本敏感要切便宜模型」三个信号之一，且只放在管理员设置页，不进普通用户主路径。

**改动文件**：`backend/registry.py`（`onboarding_status` / `restore_defaults`）、`backend/app.py`（两个接口 + 通用模式留痕与成果标记）、`frontend/workbench.html`、`workbench.css`、`app.js`。静态资源版本 `?v=6`。

**已验证**：初始 `needs_setup=false` → 匿名恢复 401 → 停用全部岗位后 `needs_setup=true` → 空态派任务 `completed` 且成果带通用模式标记、上下文有 `system/notice` → 一键恢复后预置 5 岗启用、用户自建岗位仍在 → 恢复后任务无通用标记且含能力配置 → 页面 / CSS / JS 全 200；引导状态机用 DOM 桩验证「首次打开 / 下一步 / 完成 / 重新打开 / 跳过 / 跳转动作」全部正确。

---

## 14. 动态调度：按需求自动安排岗位串并行（v0.6）

**一句话**：模型只负责写「这一步要等谁」，系统用确定性规则把这句话算成执行批次；同批岗位真的同时开工，跨批按依赖排队。代码里的顺序不是写死的，需求变了排法就变。

### 数据结构

规划 Agent 现在返回的每个步骤多两栏（`backend/llm.py` 的 `systems["plan"]` 约束格式）：

```json
{"steps":[
  {"seq":1,"position_id":"pos_research","title":"查公开资料","instruction":"…","depends_on":[]},
  {"seq":2,"position_id":"pos_template","title":"整理合作模板","instruction":"…","depends_on":[]},
  {"seq":3,"position_id":"pos_analysis","title":"综合判断","instruction":"…","depends_on":[1,2]},
  {"seq":4,"position_id":"pos_document","title":"成稿","instruction":"…","depends_on":[3]}
]}
```

系统算出 `layers = [[1,2],[3],[4]]`：第 1 批两岗并行 → 屏障等齐 → 第 2 批 → 第 3 批。另一句需求若被判成一环扣一环，就是 `[[1],[2],[3],[4]]` 全串行。**同一套代码，两种排法。**

### 分工边界

| 谁 | 做什么 | 不做什么 |
|---|---|---|
| 规划 Agent（模型） | 读懂需求，写出 `depends_on` | 不决定「第几步并行」、不排班、不执行 |
| `_build_layers()`（纯规则） | 校验 + 拓扑分层 + 并发封顶 | 不调模型、不临场发挥 |
| `generator_node` | 一批一次：线程池并发调模型 → 屏障等齐 → 顺序落库 | 不让并行分支同时写同一个 state 字段 |

评估 Agent 只拿各岗产出的**结构化摘要**（每岗前 420 字 + 字数），不做全文逐条审计；全文交给规则守卫与人工验收。原因是同一模型「自己审自己」时容易对 2 万字做跨步骤编号审计而过度驳回，而深度一致性复核本就属于人工签字环节。

### 五条硬约束

1. **没写依赖 = 全串行**。任一步缺 `depends_on`、引用不存在的 seq、自依赖、成环（只允许依赖更早的步骤），整份规划退回「一步一批」，并写进 `plan/layers` 事件说明原因。最坏只是慢，不会错。
2. **每批封顶 3 岗**（`MAX_PARALLEL`，可配 1–6），避免一次发起过多模型请求。
3. **屏障等齐**。线程池只做网络调用、不碰 SQLite；结果由主线程顺序写 `artifacts` / `task_steps` / `context_events`，等齐才进下一批。
4. **上下文按依赖裁剪**。每步只看「需求 + 本岗位编制 + `depends_on` 指向的上游产出（单份截断 1500 字）」，不再是全量最近 30 条事件；同批分支互不可见，需要互通就说明它们其实该排队。
5. **并行不绕过质量守卫**。任一分岗失败写「【执行失败】」标记，评估 Agent 判 fail、守卫 `business` 校验不通过 → 整份驳回重做（`layer_index` 归零），不做部分交付。

### 数据库与接口

`task_steps` 新增 `depends_on TEXT DEFAULT '[]'`、`layer INTEGER DEFAULT 1`，旧库由 `db._migrate()` 自动 `ALTER TABLE`。`GET /api/tasks/{id}/steps` 把 `depends_on` 解析成数组返回。前端「查看完整过程 → 规划步骤」按批分组显示「同时开工 / 单独执行 / 等待 步骤 X」。

新增事件类型：`plan/layers`（本次排法与原因）、`layer/done`（每批屏障等齐）、`system/notice`（分岗失败）。

### 配置

`MAX_PARALLEL=3`（默认）、`MAX_RETRY=1`、`UPSTREAM_CHARS=1500`。真实模型下并行会明显缩短耗时；mock 模式下 `_mock_plan` 也会输出依赖（前两岗并行、其后按链排队），方便零配置演示。

**改动文件**：`backend/llm.py`（规划提示词 + mock 依赖 + 生成/评估提示词）、`backend/graph.py`（`_normalize_steps` / `_build_layers` / `OrgState` 新增 `layers` `layer_index` / `generator_node` 改按批并发 / `after_generator` 改判批次 / 驳回重置层游标）、`backend/guards.py`（失败标记不允许部分交付）、`backend/app.py`（steps 接口解析）、`schema.sql`、`backend/db.py`（迁移）、`frontend/app.js` + `workbench.css`（分组显示）、`frontend/workbench.html`（`?v=8`）。

**验证**

- 分层单测 6 组：正常依赖 `[[1,2],[3],[4]]`；缺依赖 / 成环 / 非法引用 → 全串行；6 步全无依赖 → 按封顶切成 `[[1,2,3],[4,5,6]]`；seq 不连续自动映射。
- mock 端到端：6 步分 5 批、第 1 批 2 岗、并发峰值 2（真同时开工）、步骤 3 拿到步骤 1+2 产出、守卫三项通过；驳回重做产生 10 条屏障事件，证明批次游标归零。
- 真实模型（`deepseek-v4.1-flash`）**同一套代码、两种排法**：
  - 「Q3 经营分析报告」→ 模型自己写出 `步骤3 等[1,2]`、`步骤4 等[1,2,3]`、`步骤6 等[4,5]` → 6 步分 6 批全串行；实测 `completed`、成果 25305 字、守卫三项全通过。
  - 「远山科技合作评估」→ 模型把「查公开资料」与「整理合作模板」写成互不依赖 → **第 1 批 2 岗并行**，综合判断 `等[1,2]`，定稿 `等[3,4]`；实测 `completed`、成果 18256 字、评估 pass、守卫三项全通过、无降级提示。
- 真实模型还暴露并修掉两个旧问题：评估 Agent 返回的 `findings` 是对象数组，旧代码 `";".join()` 抛 `TypeError` 导致编排异常；`PLACEHOLDERS` 把正文里「无占位符」这句话误判为占位符。同时把评估口径收敛为四类硬性检查，避免模型做跨步骤编号审计而过度驳回。

**未做**：按岗位拆独立子图 / 独立上下文、按任务类型预设依赖模板、取消广播、并行分支写入冲突的完整 reducer 方案 —— 这些是 V2 范围，触发信号见第 13 节讨论。

---

## 15. 工具 / 技能回调（v0.7）

此前 `skills` / `tools` 只是拼进提示词的「能力声明」，模型不能真正调用。现在补上了完整回路。

**链路**（`backend/tools_runtime.py` + `backend/llm.py` + `backend/graph.py`）：

1. `build_specs(step)` 把本步骤挂载的能力转成 OpenAI `tools` 数组：`tool_<id>` 来自 `builtin` 工具（参数用 `schema_json`），`skill_<id>` 对应技能（调用后返回该技能的 SKILL.md 指令正文）。**编译器类工具不注册**，不能在编排中执行代码。
2. `complete(kind="generate", tools=…, dispatcher=…)` 请求体带 `tools` / `tool_choice: auto`；模型返回 `tool_calls` 时，把 `assistant(tool_calls)` 与逐条 `role: tool` 结果回灌 `messages`，再请求一轮。
3. `dispatch()` 按 `handler_ref` 白名单执行（`read_table / align_schema / compute_yoy / reconcile / add_citation / risk_scan`），只能调用本步骤挂载的能力；技能调用返回指令文本；异常一律转成结构化错误，不抛给编排。
4. 最后一轮撤掉 `tools` 并追加收口指令，保证一定返回 `{"content":"…"}`，不会因模型反复调工具而空转；`MAX_TOOL_ROUNDS=3`。
5. `_tool_trace` 由 `generator_node` 取出，逐次写成 `tool/call` 与 `tool/result` 事件；原来的「本步挂载…」改成 `capability/mount`，评估结果改成 `evaluation/result`，不再冒用 `tool/result` 这个名字。

**边界**：当前没有真实业务数据文件，`read_table` 等处理器返回的是「字段清单 + 未接入状态」，明确标注禁止编造数值；不起子进程、不访问网络、不执行任意代码；`compute_yoy` 缺参数时直接返回失败而不推算。

**实测**（真实模型 `deepseek-v4.1-flash`，案例步骤 1「收集远山科技公开资料」）：2 轮请求、一次返回 7 个 `tool_calls`（4 个 skill + 3 个 tool）、7 条真实回调留痕、最终 `content` 4051 字、`LAST_ERROR` 为空、无 mock 回退。mock 模式下 `complete()` 仍走单轮原逻辑，端到端回归通过。完整报文在 `data/tool_call_trace.json`（该文件不入库、不交付）。

---

## 16. 可观测运行

`backend/llm.py` 里每次真实调用都会把用量写进模块级 `USAGE_LOG`：`kind / 耗时 / prompt_tokens / completion_tokens / total_tokens / finish_reason / tool_call_count / 请求与返回字符数`。字段来自百炼 OpenAI 兼容响应的 `usage`（实测含三类 token 及明细）。

```bash
python -m backend.observe_run "这里写需求原文"
```

`backend/observe_run.py` 用 `GRAPH.stream(..., stream_mode=["updates","values"])` 跑完整编排，同时挂钩 `_chat`，产出：

- `data/observable_run.json`：**完整原始数据** —— 统一时间线（每次模型请求 / 返回 / 每个节点写回 / 每步 state 快照）、`usage_log`、最终任务行、`task_steps` / `evaluations` / `gate_checks` / `context_events`；
- `data/observable_run.html`：可离线打开的报告 —— 概览卡片（总耗时、调用次数、三类 token、最终状态、成果字数）+ 时间线表格，每行可展开请求、返回与精简 state 快照。

`state` 快照里 `artifacts` 带成果全文，所以 JSON 体积较大；HTML 中长文本只显示长度与开头，完整值以 JSON 为准。两个文件都在 `data/` 下，已被 `.gitignore` 排除。mock 模式下 `LLM_MODE=mock python -m backend.observe_run …` 可秒级冒烟验证。

### 16.1 真实运行记录、模型切换与报告改造（2026-11-10）

**模型切换**：`deepseek-v4.1-flash` 别名免费额度已耗尽（403 `AllocationQuota.FreeTierOnly`）。改用同系列快照 **`deepseek-v4.1-flash-1017`** —— 实测 200、支持原生 `tools`、能稳定返回严格 JSON；`.env` 里只改 `LLM_MODEL` 一行，原额度恢复后可原样切回。另有 `deepseek-v4-pro-0813` 可用，其余候选（`deepseek-v4-flash-0731`、`qwen-*`、`vanchin/*` 等）均 403/404/429。

**正式交付**：`data/observable_run.html`（可视化）、`data/observable_run.json`（全量加工数据）、`data/observable_run_summary.md`（一页摘要）；未加工原始在 `observable_run_raw.json/.html`。旧运行留档为 `observable_run_prev.*`（加工版）与 `observable_run_rejected.json/.html`（原始版）。

用真实 key 跑完的最新一次完整运行（`task_observe_59f838f3ec`，`deepseek-v4.1-flash-1017`，**产品研发团队场景**）：

| 项 | 值 |
|---|---|
| 需求 | 团队项目协作看板 Web 应用：PRD → UI 设计 → 后端接口 → 前端实现 → 技术评审 → 测试，最后整合成项目说明文档 |
| 总耗时 / 模型调用 | 614.44 s / 35 次（零降级、零调用失败） |
| token | prompt 128,417 + completion 110,401 = **238,818** |
| 节点事件 / state 快照 | 18 / 19 |
| 岗位覆盖 | 产品经理、UI 设计师、后端工程师、前端工程师、技术经理（评审+）、测试工程师 全部真实跑通 |
| 评估 / 守卫 | 2 轮评估均 `pass`；`format` 守卫首轮因「TBD」占位符不通过、重试后通过，`business` / `compliance` 始终通过 |
| 最终状态 | **`completed`**（重试 1 次后定稿，成果 55,214 字） |

逐节点：规划 40.35s / 8,141 tok；生成按批次累计 33s→64s（单批 2–5 次调用、8k–29k tok）；评估 2 轮分别 3.64s / 2,806 tok、4.32s / 2,866 tok；守卫与 finalize 均为纯规则、0 tok。完整报告见 `data/observable_run.html`。

> 本次运行前发现并修复一个真实隐患：`backend/llm.py` 的 `_chat` 原把 `urlopen` 超时写死 90s，深度思考模型的大生成调用（几万字输出）偶发超时被判失败、连锁触发 format 守卫驳回整轮。已放宽到 300s 并对网络超时做 2 次指数退避重试；同场景下重跑即一次过（仅首轮 format 守卫因个别 `TBD` 占位符驳回、重试后通过）。

**报告改造（本次新增）**

- **请求 / 返回完整展示，不再做长度截取** — 早期版本把请求与返回各截前 6000 字符。真实模型会把数万字符写进 `reasoning_content`（规划那次 26,048 字符），真正的结构化结果（867 字符计划 JSON）排在最后，于是报告里的「返回」断在思考过程中段、结论根本看不到。现在全部不截断，展开后按「① 最终返回 content → ② 工具调用 tool_calls → ③ 思考过程（折叠）→ ④ 请求原文 → ⑤ 完整原始 message」分层展示；15/15 次调用的 `content` 均验证完整写入。
- 完整时间线**按绝对时间 `HH:MM:SS.mmm` 升序记录与展示**，JSON 的 `timeline` 也已排序（并发调用在 append 顺序里会交错）。
- 每次模型调用标注**具体岗位 Agent**：`规划 Agent` / `评估 Agent` / `生成 Agent · 岗位名（步骤 N）`；展开可见 `position_id`、步骤号、批次、任务标题，以及请求与返回原文。
- 岗位上下文由 `llm.complete()` 写入线程本地 `_local`，`_chat` 的 `USAGE_LOG` 与观测钩子同步记录；`graph._enrich_step()` 补 `position_name`。旧记录可用 `finalize_observation.backfill_agents()` 从请求体里的 `step` 离线还原并按注册表补岗位名。
- 摘要新增「模型调用按 Agent / 岗位」统计表。

**此前修掉的三个问题**（都已验证）

1. **静默 mock 回退污染成果** — 步骤 4 的「模型返回非 JSON → 用本地模板顶替」写出「基于本期数据表完成…」，被评估 Agent 判为编造既定事实，导致两次驳回。现在工具回路对非 JSON 返回**采用模型原文**（`_recovered`），不再顶替；单轮路径失败时给成果加「【降级提示】」并在 `context_events` 留痕。
2. **额度耗尽仍报 `completed`** — 早先一次运行有 16/31 次调用返回 403 却仍输出 2009 字假成果。现在 `_is_quota_error()` 识别额度/鉴权失败并直接抛错，`run_task` 把任务置 `rejected`、成果为空；模拟 403 实测通过（`QUOTA_GUARD_OK`）。该次运行判定为**无效记录，未纳入交付**。
3. **每步耗时算成 0ms** — `values` 与 `updates` 事件成对发出，早期按「相邻事件」取边界导致互相抵消。现在按同类事件的绝对时间戳计算（`observe_run.py`），并用 `finalize_observation.py` 对已有记录离线重算，state 快照耗时全部非零。

**复跑**：`python -m backend.observe_run` 生成原始记录 → 备份为 `observable_run_raw.json` → `python -m backend.finalize_observation --src data/observable_run_raw.json` 生成正式报告。当前模型额度可用；若换模型只需改 `.env` 的 `LLM_MODEL`。

---

## 17. 对话入口意图路由（第二轮及以后）

同一个对话窗口的第二句话，不该一律从头跑一遍。这里引入**图外的意图路由**：先判断这轮想干什么，再决定要不要进 LangGraph 图。路由发生在 `app.py`，问答分支完全不进图、不建任务行。

### 17.1 预设标签体系（有限枚举，`backend/router.py`）

| id | 名称 | 判定 | 目标步骤 | 动作 |
|---|---|---|---|---|
| `qa` | 问答查证 | 只询问/查证/解释上一轮成果，不要求改动 | 不需要 | `answer` |
| `revise` | 局部修订 | 针对已有成果某部分提出缩短/补充/改写/删除 | **必须** | `revise` |
| `extend` | 范围扩展 | 增加新章节/新岗位/新交付物，复用已有产出 | 不需要 | `extend` |
| `new_task` | 全新任务 | 换主题、要求重做，或拿不准/信息不足 | 不需要 | `new_task` |

`new_task` 同时是**最安全的兜底标签**：拿不准就新建任务，绝不误改已签字成果。

### 17.2 结构化提示词封装

用户要求「预设标签、用户输入任务指令规范化封装」，实现上按格式各用其所长：

- **system（XML 区块）**：`<role>` / `<intent_set>`（4 个 `<intent>`，每个带 `when` 与 `examples`）/ `<rule_set>`（6 条硬规则）/ `<output_schema>`。XML 只做区块分隔，不是数据交换格式。
- **user（JSON）**：固定 7 键的规范化封装 —— `schema_version / envelope_type / allowed_intents / conversation / user_message{text, ui_context} / existing_steps / deliverable_excerpt`。上一轮成果只取前 1200 字，步骤带岗位名。
- **输出（严格 JSON）**：`{"intent":"qa|revise|extend|new_task","target_step_ids":[…],"reason":"一句话","confidence":0.0}`。全链路走现有 `_parse_json()`，不新增 XML 解析器。

`llm.complete()` 新增 `payload` / `system_override` 两个可选参数，让路由与问答复用同一条调用链（含 `USAGE_LOG`、错误留痕）；`agent_label()` 增加「路由 Agent · 意图识别」「问答 Agent · 不进编排图」，`_mock()` 也有安全默认值。

真实报文样例（system 共 1334 字符，含 4 个 XML 区块）：

```json
{"schema_version":"1.0","envelope_type":"intent_classification_request",
 "allowed_intents":[{"id":"qa","label":"问答查证","needs_target":false}, …],
 "conversation":{"task_id":"task_observe_ad832f815c","status":"completed","has_result":true},
 "user_message":{"text":"这个数字哪来的？","ui_context":"result_panel"},
 "existing_steps":[{"seq":1,"title":"需求拆解与 PRD","position_name":"产品经理","layer":1}, …],
 "deliverable_excerpt":"…上一轮成果前 1200 字…"}
```

模型返回：`{"intent":"qa","target_step_ids":[],"reason":"用户在结果面板追问数字来源，属查证不要求改动","confidence":0.95}`

### 17.3 规范化与兜底

`router.normalize()` 对所有返回做校验：标签白名单、`target_step_ids` 只保留 `existing_steps` 里真实存在的 `seq`、置信度裁剪到 0–1、`reason` 截断。`revise` 若没有有效目标步骤 → 降级 `new_task`；解析失败 / 非法标签 / `_fallback` → 降级 `new_task` 并标记 `fallback=true` 与原因。

界面可一键修正模型判断：`intent_override`、`target_step_ids_override`（后者只接受真实存在的 seq）。`ui_context` 预留给「新建任务入口」等 UI 强信号，以后可让界面定大类、模型只做窄歧义判断。

### 17.4 接口与分发状态

| 接口 | 作用 |
|---|---|
| GET `/api/intents` | 标签体系与提示词格式 |
| POST `/api/intent/classify` | 只识别不执行，返回完整结构化报文（system XML / user JSON / 模型原始返回） |
| GET/POST `/api/conversations/{task_id}/messages` | 会话轮次列表 / 第二轮入口 |

分发结果：`qa` → `answered`（真实回答，写 `conversation_messages`，不建 task）；`revise` / `extend` → **`not_executed`**（明确说明执行流程尚未接入，不假装改了成果）；`new_task` → `redirect`（建议 `POST /api/tasks`）。新增 `conversation_messages` 表按 `task_id + round` append-only 留痕。

### 17.5 真实模型实测（`deepseek-v4.1-flash-1017`）

| 输入 | 识别 | 目标 | 置信度 |
|---|---|---|---|
| 这个数字哪来的？ | `qa` | — | 0.95 |
| 第三部分再短点 | `revise` | `[3]` | 0.72 |
| 再补一份竞品对比 | `extend` | — | 0.88 |
| 顺便看看 B 客户，重新开始 | `new_task` | — | 0.95 |
| 呃（信息不足） | `new_task` | — | 0.55 |

5/5 正确、无降级。qa 分支真实回答会如实说明「交付物中没有给出任何具体数字，因此不存在可追溯来源的数值」——因为上一轮成果确实标注了数据未接入。

### 17.6 明确边界

- **局部修订 / 范围扩展的执行流程尚未接入**（V2），当前只完成识别与留痕，返回 `not_executed`。
- `target_step_ids` 靠语义推断（例如「第三部分」被映射到步骤 3），不保证与文档章节精确对应，需人工确认或后续做章节锚点。
- 会话表只记录输入 / 决策 / 回答，**不改动 `tasks` 表与已签字成果**；LangGraph 那张图一行未改。
- 第一版按用户要求「全交给模型判断」，但已预留 `ui_context` 与 override，可平滑切到「UI 定大类 + 模型判窄歧义」。

---

## 18. 技能 / 工具补齐与产品开发真实交付（2026-11-11）

### 18.1 问题

岗位换成产品研发团队后，能力层仍是空壳：`tools.handler_ref` 全是 `register_only`（`dispatch` 白名单里没有它，模型一调用就报错）、没有参数 `schema_json`；10 个技能的 `spec_json` / `prompt_template` 为空，`skill_*` 调用只回一句「该技能未录入执行指令正文」。同时生成提示词仍是经营分析口径（「不得编造数字、交付待补资料清单」），会把模型推向空泛文本，而不是 PRD / 接口 / 代码 / 用例这类真实交付物。

### 18.2 补齐内容

- **技能**（`db.py` 的 `SKILL_SPECS`）：10 份完整 SKILL.md —— `scenario / inputs / outputs / instructions / acceptance / allowed_tools`，每条指令 350–420 字，写清「做什么、输出什么格式、调用哪个工具、怎么引用返回的编号」。`_seed` 改为 UPSERT，刷新预置内容时不删库、不丢账号与任务。
- **工具**（`db.py` 的 `TOOLS` + `tools_runtime.py`）：6 个工具全部改为 `builtin` + 真实 `handler_ref`，并各自带参数 JSON Schema：

| 工具 | 处理器 | 真实产出 |
|---|---|---|
| 需求池 | `requirements_pool` | 编号 REQ-xx 的需求池文档（优先级 / 验收标准 / 状态） |
| 设计协作 | `design_spec` | PAGE-xx 页面标注 + 设计 token 规范 |
| 代码仓库 | `code_repo` | 真实写盘源码 + `py_compile` / `node --check` 静态校验 + manifest |
| 持续集成 | `ci_build` | 扫描工作区真实文件、跑静态校验、出构建报告 |
| 接口文档 | `api_contract` | OpenAPI 3.0 YAML + 接口契约表 |
| 缺陷跟踪 | `bug_tracker` | DEF-xx 缺陷清单 + 分级统计 |

  产物落到 `data/workspace/<task_id>/step<seq>_<岗位>/`，按步骤隔离，同批并行不互相覆盖。工具返回给模型的只有**编号、清单、文件路径与统计**（完整内容已落盘），避免逐轮重发大数组撑爆 token。

- **提示词**（`llm.py`）：generate / evaluate 改为产品开发口径，要求具体字段名、接口路径、组件名、用例编号；技能指令一次性注入 system（模型不必再花一轮 `skill_*` 取回，单岗位通常 2 轮完成）；工具超时降级时重置为干净单轮由模型直出真实成果，不再掉进本地 mock。

### 18.3 本次真实运行（`task_observe_dcb7351835`）

| 项 | 值 |
|---|---|
| 模型 | `deepseek-v4-pro-0813`（原 `deepseek-v4.1-flash-1017` 免费额度耗尽后切换） |
| 岗位 | 7 步全部真实产出（产品经理 / UI 设计师 / 后端 / 前端 / 技术经理×2 / 测试） |
| 成果 | **20,169 字**，终态 `completed` |
| 工具调用 | 11 次，**全部 `ok=true`**；20 个文件、39,404 字节真实落盘 |
| 评估 / 守卫 | 评估 Agent `pass`（零 findings）；format / business / compliance 三项全通过 |

交付文件覆盖全链路：`requirements_pool.md`、`design_spec.md`、`openapi.yaml` + `api_contract.md`、`sql/schema.sql` + `handlers.py` + `dal.py`、`client.js` + `Board.jsx` + `tokens.css`、`arch_review_step5.md` + `ci_report.md`、`defects.md`、`PROJECT_HANDBOOK.md` + `QUALITY_GATE.md`。

汇总文档：`data/deliverables/产品交付包.md`（索引 + 7 岗成果全文）、`data/deliverables/运行记录.md`。

### 18.4 过程中修掉的真实缺陷

1. `_is_quota_error()` 把裸 `HTTP 403: Forbidden`（并发大请求限流）当成额度耗尽直接抛异常 → 整个岗位「执行失败」。改为只识别明确的额度 / 鉴权文本。
2. 大源码生成超 180s → 降级链一路掉到 mock 假数据。超时恢复 300s，并让工具通道失败时重置 messages 由模型单轮直出真实成果。
3. `format_check` 大小写不敏感匹配 `TODO`，把看板状态枚举 `todo/doing/done` 误判为占位符 → 英文占位标记改为大小写敏感。
4. 模型返回 `{"content":"..."}` 但内部转义不合法时被当纯文本采用，成果带一层 JSON 外壳 → 加 `_recover_content_text()` 剥壳。
5. `dispatch` 的函数名反推只支持去前缀形式 → 兼容完整函数名与去前缀两种写法。

### 18.5 边界

- **本次完整可观测时间线未落盘**：`observe_run` 进程在第 7 批生成后、finalize 前主动中止（旧进程已加载误判的守卫，继续只会被驳回重做整轮）。收尾由独立脚本以真实成果重新执行修好的守卫、调用真实评估 Agent 并写入 finalize。可核验数据在 `artifacts` / `context_events` / `evaluations` / `gate_checks` / `data/workspace/`。`data/observable_run.html` 对应的是另一次运行，请勿混淆。
- 源码是方案设计产物，已做静态语法校验，但**未接入真实运行环境**（无浏览器 / 数据库 / 服务端部署）；测试岗如实标注执行方式为「静态核对」，未声称跑过真实环境。
- 配额类失败仍会让任务显式 `rejected`，不用本地假数据顶替。

---

## 19. 人机协作澄清：模型自主触发（2026-11-12）

### 19.1 设计取舍：三层软硬分离

一句话需求往往信息不足，需要向人类提问再继续。关键结论是**「自主触发」与「自主定义问题」可以解耦**：模型负责判断要不要问、问什么；框架只负责结构契约与安全挂起。讨论中先后否掉了两个方案 ——

- 把提问做成图外固定判定节点：只能在开工前问一次，且决策权不在模型；
- 把问题标题写死在程序里、模型零参数调用：简单但不贴上下文。

最终落地：

| 层 | 性质 | 内容 |
|---|---|---|
| `skill_req_analysis` 的 SKILL.md 正文 | **软建议** | 需求收集模板 RC-01（A 事实层 / B 价值层 / C 差距层 / D 判别层共 15 个槽位）、故事式提问风格、示例问句（明确「仅供参考，请自行改写」）、触发建议 |
| `tool_ask_story` 的参数 schema | **硬结构** | `questions[]` 字段、`slot` 白名单、`type` 枚举、题数上限、默认值必填；**不提供任何题干** |
| 运行时 | **硬行为** | 校验 → 不回灌 → 落库挂起 → 存 messages 快照 → 答案回执 → 同轮续跑 |

触发条件唯一来源是 SKILL.md 第 2 节的建议，工具描述只写「调用后暂停、答案以回执返回、不要自己编答案、不要与其他工具同轮调用」，避免两套规则打架。**LangGraph 六个节点一行不改，不新增判定节点。**

### 19.2 数据流

1. 生成 Agent 读到注入 system 的技能正文 → 对照 RC-01 模板自主判断信息是否足够；不足则自行定义 3–6 道题（题干、类型、选项、默认值、`slot`）调用 `tool_ask_story`
2. `tools_runtime._clarify()` 只校验结构与覆盖度：
   - 字段非法 / 题干含占位符 / 选项题缺 options → `ok:false` 回灌，模型修正重提（复用现有工具回路，不挂起）
   - 首次核心槽位覆盖不足 → `ok:false` + `missing_slots`，让模型补题；二次仍缺则放行并在成果标注「默认假设」
   - 通过 → `action:"need_clarification"`
3. `llm.complete()` 在 `dispatcher()` 之后、追加 `role:tool` 之前识别该动作 → **不回灌、不 continue、不进末轮收口**，返回 `_clarification` + `_messages_snapshot` + `_resume_step`
4. `generator_node` 在屏障后、落库前检测到挂起 → 整批不落库、不写失败标记 → 主线程落库 `clarification_rounds` / `clarification_items`（含 state 与完整 messages 快照）→ 抛 `ClarificationRequired`
5. `run_task` 捕获后写 `status=awaiting_clarification`，`POST /api/tasks` **立即返回**，不需要前端轮询
6. 人类在前端表单作答 → `POST /api/tasks/{id}/clarifications` → 答案 append-only 落库 + 构造成 `role:tool` 回执 → `llm.resume_generate()` 以快照为初始上下文**接着同一轮**生成 → `graph.resume_task()` 按图的节点顺序驱动剩余批次 → 评估 → 守卫 → 定稿

恢复阶段不依赖持久化 checkpointer（当前仍是 `InMemorySaver`）：挂起时已把完整 `OrgState` 序列化进 `context_json`，续跑时按图的原有节点顺序推进，不新增节点、不改拓扑；`RESUME_NO_CLARIFY` 会临时把澄清工具从 functions 里过滤掉，防止二次挂起。

### 19.3 新增内容

- `schema.sql`：`tasks.status` 增加 `awaiting_clarification`、`clarification_rounds` 计数列；新增 `clarification_rounds`（含 `context_json` 快照、`tool_call_id`、`input_kind`）与 `clarification_items` 两表
- `db.py`：`SKILL_SPECS['skill_req_analysis']` 换成软建议版正文（1103 字）；新增 `tool_ask_story`（`builtin / ask_human_story`）；`CLARIFICATION_SLOTS` / `CORE_CLARIFICATION_SLOTS`；挂到 `pos_pm` 与 `skill_req_analysis`
- `tools_runtime.py`：`_clarify()` + `dispatch(..., attempt)`；`BUILTIN_REFS` 加白名单
- `llm.py`：工具回路拦截点；`resume_generate()` 快照续跑入口
- `graph.py`：`ClarificationRequired`、`_persist_clarification()`、`_apply()`、`resume_task()`；`work()` 放行挂起信号；`run_task` 识别正常停机
- `app.py`：`GET /api/tasks/{id}/clarifications`、`POST .../clarifications`、`POST .../clarifications/skip`（幂等 + 鉴权 + `answered_by`）
- 前端：`#clarify-box` 表单，按 `type` 渲染文本 / 单选 / 多选 / 强度四种控件，展示原始需求原文与每题默认值；任务列表「待你澄清」状态；资源 `?v=11`

### 19.4 真实模型实测

用一句话方案型需求「做个团队协作看板，能拖拽任务」验证（`task_bf8156c2e912`）：模型自主判别 `input_kind=solution`、给出推测的本质需求，**自行定义 5 道题**（贴着看板/拖拽上下文，混合 `text/single/multi`，每题带 `slot` 与 `default_answer`），首次覆盖度即通过并挂起；`POST /api/tasks` 立即返回 `awaiting_clarification`。

提交 5 条答案后，轮次置 `answered`，从快照续跑并驱动剩余批次 → 评估 `pass`（零 findings）→ 守卫 `format/business/compliance` 三项全通过 → **终态 `completed`、成果 17,600 字**。成果含「需求收集卡 RC-01」「用户故事」「REQ-」「来源与依据」，逐条标注「用户澄清 Q1…Q5」，且人类回答原话（如「周一早会前…」）被真实引用进交付物。

离线单元验证覆盖：空 `questions` 拒绝、首次覆盖度不足回灌补题、二次仍缺放行、全槽位首次即挂起、占位符/选项校验、拦截点停机（快照含 `system/user/assistant`、无 `content`）；`LLM_MODE=mock` 端到端不挂起、终态 `completed`、零澄清轮次，原链路无回归。

### 19.5 边界

- 每任务最多 `MAX_CLARIFICATION_ROUNDS=2` 轮；每题必须有 `default_answer`，`skip` 时用默认值继续并标注「默认假设」
- 澄清工具**只挂 `skill_req_analysis` 与 `pos_pm`**；其他岗位技能正文没有触发建议，挂上去会误调
- 同一任务只允许一个 pending 轮次；重复提交幂等返回当前任务；非 `awaiting_clarification` 拒绝；答案记 `answered_by`
- 快照必须含本轮全部 `tool_calls` 的回执，因此运行时要求澄清工具**单独调用**（同轮多个调用会回灌校验失败让模型重提）
- 问题/答案/跳过原因全部写入 `context_events` 可追溯；**不改动已签字成果**
- 与第 17 节的「继续对话」是两套语义：那是成果签字后的 qa/revise，这是编排中的事实收集，表结构也分开（`conversation_messages` vs `clarification_*`）


---

## 20. 真多 Agent 架构（2026-11-12）

### 20.1 与上一版的区别

第 18 节是「单 generator 节点 + 岗位角色参数化」，岗位不是独立 Agent。本节把它升级为**真多 Agent**：每岗有独立的 system、状态、决策循环和结构化交接。

| 维度 | legacy（第 18 节） | multi（本节） |
|---|---|---|
| 图节点 | 1 个 `generator` 承载全部岗位 | `supervisor` ⇄ `agent` 节点，每岗一次独立执行 |
| system | 全岗共用一份 `systems["generate"]` | `agents.build_agent_system()` 按岗位编制生成（职责/交付物/验收/边界/技能/工具），每岗不同 |
| 状态与记忆 | 一个 `OrgState` + 全局 `context_events` | `agent_runs` 每岗一行：`messages_json` 独立会话、`decision_log` 逐轮决策 |
| 决策循环 | 外部按批调度，统一 `MAX_TOOL_ROUNDS` | Agent 自己 think → tool → observe → done，自主决定何时收口 |
| 岗位间传递 | `upstream_results` 读上游产出裸文本（800 字截断） | `handoffs` 结构化交接：`summary / acceptance / open_questions` |
| 澄清 | 挂到全局 generator 上下文 | 挂到发起澄清的那个 Agent 的 `agent_run_id`，恢复时回到它的 messages |

### 20.2 拓扑

`START → planner → supervisor → agent → supervisor → … → evaluator → quality_gate → finalize/rejected`

- `supervisor_node` 只做派发：按 `depends_on` 找下一个可执行 step，不替 Agent 决定怎么干；全部派完转评估；带派发次数上限防御死循环
- `agent_node` 调 `agents.run_agent()` 跑完一个岗位的完整决策循环，产出写 `artifacts` + `handoffs`，再回 supervisor
- 质量守卫驳回时清空 `done_steps`，由 supervisor 重新派发全部 Agent（`feedback` 注入各自 system 上下文）

### 20.3 配置与兼容

`.env` 的 `AGENT_MODE` 控制：`multi`（默认，真多 Agent）或 `legacy`（原 generator 路径）。两张图都常驻编译：`GRAPH` / `GRAPH_MULTI`，随时切回，历史任务数据不受影响。每轮任务的首条 `context_events` 会记录实际使用的模式。

### 20.4 新增表与接口

- `agent_runs`：`position_name / status / system_prompt / messages_json / decision_log / iterations / artifact_id / summary`
- `handoffs`：`from_step / to_step / artifact_id / summary / acceptance / open_questions`
- `clarification_rounds.agent_run_id`：multi 模式下挂起记录关联到具体 Agent
- `GET /api/tasks/{id}/agents`：返回每岗运行轨迹与交接记录（前端「Agent 轨迹与交接」区块，`?v=12`）

### 20.5 已修的真实缺陷

改造中 mock 端到端暴露了一个死循环：`done_steps` 是普通 list（非 `operator.add` reducer），`agent_node` 只返回当前一步，LangGraph 整体覆盖后 supervisor 反复派发同一步（跑到 390 条 `agent_runs`）。已改为返回累积后的完整列表，并在 supervisor 加派发次数上限防御。

### 20.6 边界

- `MAX_PARALLEL` 在 multi 模式下不生效：supervisor 按依赖逐个派发，天然串行；同批并行属于 V3
- Agent 的「独立决策循环」仍复用 `llm.complete` 的工具回路（`MAX_TOOL_ROUNDS=3`），不是无限自主循环；有总量与轮次约束
- `handoff` 的 `open_questions` 是 Agent 自己上报的待确认项，**不自动流转给人**，需要 supervisor/后续 Agent 消费；这属于 V3
- legacy 路径继续保留，用于对照与回退；`observe_run` 仍走 legacy 图