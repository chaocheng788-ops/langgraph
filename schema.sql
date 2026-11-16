-- 虚拟组织 Agent MVP · SQLite 表结构
-- 设计原则：组织空间是唯一事实源；上下文事件 append-only；产出、评估、守卫结果全部留痕。

PRAGMA foreign_keys = ON;

-- 组织与成员（MVP 单组织、两档角色）
CREATE TABLE IF NOT EXISTS organizations (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
  id          TEXT PRIMARY KEY,
  org_id      TEXT NOT NULL REFERENCES organizations(id),
  name        TEXT NOT NULL,
  role        TEXT NOT NULL DEFAULT 'member',      -- owner | member
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 岗位编制：职责 / 交付物 / 验收标准 / 边界
CREATE TABLE IF NOT EXISTS positions (
  id                   TEXT PRIMARY KEY,
  org_id               TEXT NOT NULL REFERENCES organizations(id),
  name                 TEXT NOT NULL,
  dept_type            TEXT NOT NULL DEFAULT 'functional',  -- functional | business
  responsibility       TEXT NOT NULL,
  deliverable          TEXT NOT NULL,
  acceptance_criteria  TEXT NOT NULL DEFAULT '[]',          -- JSON 数组
  boundary             TEXT NOT NULL DEFAULT '',
  enabled              INTEGER NOT NULL DEFAULT 1,
  created_by           TEXT NOT NULL DEFAULT 'system',
  created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 可注册工具：系统内置 + 用户端注册
CREATE TABLE IF NOT EXISTS tools (
  id            TEXT PRIMARY KEY,
  org_id        TEXT NOT NULL REFERENCES organizations(id),
  name          TEXT NOT NULL,
  description   TEXT NOT NULL DEFAULT '',
  schema_json   TEXT NOT NULL DEFAULT '{}',                -- 参数 JSON Schema（自定义工具可录入）
  handler_type  TEXT NOT NULL DEFAULT 'builtin',          -- builtin | compiler
  handler_ref   TEXT NOT NULL DEFAULT '',                 -- 必须在对应处理器白名单内
  config_json   TEXT NOT NULL DEFAULT '{}',                -- 自定义配置：语言 / 调用约定 / 超时等
  enabled       INTEGER NOT NULL DEFAULT 1,
  created_by    TEXT NOT NULL DEFAULT 'system',           -- system | user
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 可注册技能：可复用能力，不绑定岗位
CREATE TABLE IF NOT EXISTS skills (
  id               TEXT PRIMARY KEY,
  org_id           TEXT NOT NULL REFERENCES organizations(id),
  name             TEXT NOT NULL,
  description      TEXT NOT NULL DEFAULT '',
  prompt_template  TEXT NOT NULL DEFAULT '',
  tool_ids         TEXT NOT NULL DEFAULT '[]',            -- JSON 数组（allowed-tools）
  spec_json        TEXT NOT NULL DEFAULT '{}',             -- Skill 标准规范字段
  enabled          INTEGER NOT NULL DEFAULT 1,
  created_by       TEXT NOT NULL DEFAULT 'system',       -- system | user
  created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS position_skills (
  position_id TEXT NOT NULL REFERENCES positions(id),
  skill_id    TEXT NOT NULL REFERENCES skills(id),
  PRIMARY KEY (position_id, skill_id)
);

CREATE TABLE IF NOT EXISTS position_tools (
  position_id TEXT NOT NULL REFERENCES positions(id),
  tool_id     TEXT NOT NULL REFERENCES tools(id),
  PRIMARY KEY (position_id, tool_id)
);

-- 任务主表
CREATE TABLE IF NOT EXISTS tasks (
  id             TEXT PRIMARY KEY,
  org_id         TEXT NOT NULL REFERENCES organizations(id),
  title          TEXT NOT NULL,
  requirement    TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'running',  -- running | awaiting_clarification | completed | rejected | accepted
  clarification_rounds INTEGER NOT NULL DEFAULT 0,  -- 已发生的澄清轮次数
  current_node   TEXT NOT NULL DEFAULT 'planner',
  retry_count    INTEGER NOT NULL DEFAULT 0,
  reject_reason  TEXT NOT NULL DEFAULT '',
  result         TEXT NOT NULL DEFAULT '',
  created_by     TEXT,
  created_at     TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 规划 Agent 拆出的步骤
CREATE TABLE IF NOT EXISTS task_steps (
  id           TEXT PRIMARY KEY,
  task_id      TEXT NOT NULL REFERENCES tasks(id),
  seq          INTEGER NOT NULL,
  position_id  TEXT,
  title        TEXT NOT NULL,
  instruction  TEXT NOT NULL DEFAULT '',
  depends_on   TEXT NOT NULL DEFAULT '[]',     -- JSON 数组：本步骤必须等待的步骤 seq
  layer        INTEGER NOT NULL DEFAULT 1,     -- 执行批次：同批并行，跨批串行
  status       TEXT NOT NULL DEFAULT 'pending',
  created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 生成 Agent 产出（含驳回后重做的版本）
CREATE TABLE IF NOT EXISTS artifacts (
  id          TEXT PRIMARY KEY,
  task_id     TEXT NOT NULL REFERENCES tasks(id),
  step_id     TEXT,
  version     INTEGER NOT NULL DEFAULT 1,
  content     TEXT NOT NULL,
  created_by  TEXT NOT NULL DEFAULT 'generator',
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 评估 Agent 的独立验收结论
CREATE TABLE IF NOT EXISTS evaluations (
  id           TEXT PRIMARY KEY,
  task_id      TEXT NOT NULL REFERENCES tasks(id),
  artifact_id  TEXT,
  verdict      TEXT NOT NULL,                  -- pass | fail
  findings     TEXT NOT NULL DEFAULT '[]',   -- JSON 数组
  created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 质量守卫：三项独立校验，全部通过才允许输出
CREATE TABLE IF NOT EXISTS gate_checks (
  id           TEXT PRIMARY KEY,
  task_id      TEXT NOT NULL REFERENCES tasks(id),
  artifact_id  TEXT,
  check_type   TEXT NOT NULL,                -- format | business | compliance
  passed       INTEGER NOT NULL,
  detail       TEXT NOT NULL DEFAULT '',
  created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 短期记忆：append-only 上下文事件（模型可见事实 + 节点轨迹）
CREATE TABLE IF NOT EXISTS context_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT NOT NULL,
  event_type  TEXT NOT NULL,   -- user/message | plan/step | assistant/message | tool/result | node/transition | gate/result
  source      TEXT NOT NULL DEFAULT '',
  content     TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- P1 预留：知识底座（制度 / 操作手册，带版本与出处）
CREATE TABLE IF NOT EXISTS knowledge_docs (
  id              TEXT PRIMARY KEY,
  org_id          TEXT NOT NULL REFERENCES organizations(id),
  title           TEXT NOT NULL,
  version         TEXT NOT NULL DEFAULT 'v1',
  effective_date  TEXT,
  source_ref      TEXT NOT NULL DEFAULT '',
  content         TEXT NOT NULL DEFAULT '',
  enabled         INTEGER NOT NULL DEFAULT 1,
  created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_tasks_org ON tasks(org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_task ON context_events(task_id, id);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id, version);
CREATE INDEX IF NOT EXISTS idx_gate_task ON gate_checks(task_id, check_type);

-- 注册登录（本地账号 + 会话，密码用 PBKDF2 哈希，不存明文）
CREATE TABLE IF NOT EXISTS auth_accounts (
  id             TEXT PRIMARY KEY,
  email          TEXT NOT NULL UNIQUE,
  password_hash  TEXT NOT NULL,
  salt           TEXT NOT NULL,
  display_name   TEXT NOT NULL DEFAULT '',
  created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS auth_sessions (
  token       TEXT PRIMARY KEY,
  account_id  TEXT NOT NULL REFERENCES auth_accounts(id),
  expires_at  TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sessions_account ON auth_sessions(account_id);

-- 同一个对话窗口的第二轮及以后：每轮的输入、识别出的意图与结构化决策留痕。
-- decision_json 存规范化后的路由决策（不含提示词全文，避免日志膨胀）。
CREATE TABLE IF NOT EXISTS conversation_messages (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  round         INTEGER NOT NULL DEFAULT 1,
  role          TEXT NOT NULL,                        -- user | assistant | router
  content       TEXT NOT NULL DEFAULT '',
  intent        TEXT,
  decision_json TEXT NOT NULL DEFAULT '{}',
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_conv_task ON conversation_messages(task_id, round);

-- 人机协作：编排中由模型自主发起的需求澄清（与成果完成后的第二轮对话分开）
-- 一轮 = 一次挂起 + 一张问题表单；messages 快照存完整一轮上下文，供同轮续跑。
CREATE TABLE IF NOT EXISTS clarification_rounds (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  round         INTEGER NOT NULL DEFAULT 1,
  status        TEXT NOT NULL DEFAULT 'pending',  -- pending | answered | skipped
  input_kind    TEXT NOT NULL DEFAULT '',          -- 模型判别：requirement | solution
  inferred_need TEXT NOT NULL DEFAULT '',          -- 方案输入时模型推测的本质需求
  step_id       TEXT,                             -- 发起澄清的步骤
  step_seq      INTEGER,
  position_name TEXT NOT NULL DEFAULT '',
  tool_call_id  TEXT NOT NULL DEFAULT '',         -- 对应的 tool_calls id，恢复时构造回执
  context_json  TEXT NOT NULL DEFAULT '[]',       -- 完整 messages 快照（含同轮其他工具回执）
  agent_run_id  TEXT,                             -- multi：发起澄清的 Agent run
  answered_by   TEXT,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  answered_at   TEXT
);

CREATE TABLE IF NOT EXISTS clarification_items (
  id              TEXT PRIMARY KEY,
  round_id        TEXT NOT NULL REFERENCES clarification_rounds(id),
  seq             INTEGER NOT NULL,
  qid             TEXT NOT NULL,                  -- 模型定义的题号 Q1/Q2…
  question        TEXT NOT NULL,
  why             TEXT NOT NULL DEFAULT '',
  qtype           TEXT NOT NULL DEFAULT 'text',  -- text | single | multi | scale
  options_json    TEXT NOT NULL DEFAULT '[]',
  placeholder     TEXT NOT NULL DEFAULT '',
  slot_json       TEXT NOT NULL DEFAULT '[]',     -- 该题覆盖的模板槽位
  default_answer  TEXT NOT NULL DEFAULT '',
  required        INTEGER NOT NULL DEFAULT 1,
  affects         TEXT NOT NULL DEFAULT '',
  answer          TEXT NOT NULL DEFAULT '',
  source          TEXT NOT NULL DEFAULT ''        -- 用户澄清 Q# | 默认假设 | 跳过
);

CREATE INDEX IF NOT EXISTS idx_clar_round_task ON clarification_rounds(task_id, round);
CREATE INDEX IF NOT EXISTS idx_clar_item_round ON clarification_items(round_id, seq);

-- 真多 Agent：每个岗位 Agent 一次独立执行（独立 system / state / 决策循环）
CREATE TABLE IF NOT EXISTS agent_runs (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  step_id       TEXT,
  seq           INTEGER,
  position_id   TEXT,
  position_name TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL DEFAULT 'running',  -- running | completed | awaiting_clarification | failed
  system_prompt TEXT NOT NULL DEFAULT '',          -- 该 Agent 的独立 system（可回放）
  messages_json TEXT NOT NULL DEFAULT '[]',        -- 该 Agent 独立会话上下文
  decision_log  TEXT NOT NULL DEFAULT '[]',        -- 决策循环逐轮留痕
  iterations    INTEGER NOT NULL DEFAULT 0,
  artifact_id   TEXT,
  summary       TEXT NOT NULL DEFAULT '',
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at   TEXT
);

-- Agent 之间的结构化交接：产出 / 验收 / 待确认项（替代裸文本注入）
CREATE TABLE IF NOT EXISTS handoffs (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  from_run_id   TEXT,
  from_step     INTEGER,
  to_run_id     TEXT,
  to_step       INTEGER,
  artifact_id   TEXT,
  summary       TEXT NOT NULL DEFAULT '',
  acceptance    TEXT NOT NULL DEFAULT '',
  open_questions TEXT NOT NULL DEFAULT '[]',
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_agent_run_task ON agent_runs(task_id, seq);
CREATE INDEX IF NOT EXISTS idx_handoff_task ON handoffs(task_id, to_step);
