"""SQLite 访问层与演示数据初始化。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "mvp.db"
SCHEMA_PATH = ROOT / "schema.sql"

DEFAULT_ORG = "org_demo"
DEFAULT_USER = "user_owner"

# ---------------------------------------------------------------- 技能种子
# 每项：(id, 名称, 描述, 规范字典)。规范字典会被组装成 SKILL.md 的 frontmatter
# + 执行指令正文，落进 skills.spec_json / prompt_template / tool_ids，
# 运行时由 tools_runtime.dispatch("skill_*") 取回给生成 Agent 当作方法书。
SKILL_SPECS = {
    "skill_req_analysis": {
        "scenario": "产品经理接到新需求（常只有一句话），需要通过人机协作把需求收集明白",
        "inputs": "老板原始需求、业务目标、约束条件、上游资料（若有）、人类对澄清问题的回答",
        "outputs": "需求收集卡 RC-01 + 需求池（REQ-xx、优先级、验收标准）+ 范围边界说明",
        "tool_ids": ["tool_ask_story", "tool_requirements"],
        "instructions": """# 执行指令（需求分析与管理）

## 0 参考：需求收集模板 RC-01（检查清单，也是最终成果格式）
- A 事实层：who 谁 / where 在哪 / when 什么时机 / problem 遇到什么问题 /
  workaround 现在怎么解决 / current_cost 现状代价
- B 价值层：emotion 未实现的感受与强度 / coverage 覆盖多少用户 /
  frequency 多久一次 / impact 未实现的影响
- C 差距层：expectation 期望状态 / gap 现实感知与期望的差距 /
  success_criteria 怎么算解决
- D 判别层：input_kind（需求 or 方案）；若为方案，essential_need 背后的本质需求

## 1 建议的提问方式（参考，不是固定题目）
- 优先「讲一段真实经历」的故事式问句，少用逐项打分问卷；通常 3-6 题一张表单。
- 每题给出 default_answer 便于跳过；选项题必须给 options。
- 若原始输入是具体功能/方案（"做个看板""加个导出"），通常先问清
  「不做它会怎样、真正想解决什么」，再收集故事。
- 示例（仅供参考，请按原始需求改写，不要照抄）：
  「最近一次是谁、在什么场合、因为什么卡住了？现在是怎么绕过去的？」
- 每题用 slot 声明它覆盖上面哪些维度，尽量覆盖 A/B/C/D 的关键项。

## 2 何时发起澄清（由你自主判断）
当缺失的信息会影响需求拆分、优先级或验收标准时，建议调用 tool_ask_story，
提交你自行定义的问题（题目、措辞、数量、选项都由你决定）。
信息已足够、或可用合理假设继续时，可以不调用，但成果里必须标注「方案假设」与待核实项。
调用后本步骤暂停，人类作答后答案会以工具回执回到本轮，你再继续工作；
不要自行编造答案，不要在调用后继续生成内容，每个任务最多调用一次。

## 3 收到答案后
按 slot 归档，每个值标注「用户澄清 Q#」；未答项用默认值并标注「默认假设」。
输出需求收集卡 RC-01（含用户故事、现状与差距、需求强度表、派生结论、来源追溯），
再拆成 6-12 条原子需求（模块 / MoSCoW / 可测验收标准），
调用 tool_requirements 提交并逐条引用返回的真实 REQ 编号。
成果末尾写「来源与依据」：需求原文第几句、用户澄清 Q#、工具返回的编号。

> 本节的维度是检查清单，不是固定题目。问什么、怎么问、问几题，由你依据原始需求自行定义。""",
        "acceptance": "需求收集卡覆盖 A/B/C/D 关键维度；需求条目均有编号与可测验收标准；"
                      "范围边界明确；无占位符；已引用工具返回的真实编号与澄清来源",
    },
    "skill_prd": {
        "scenario": "需求清单已确定，需要产出可交给设计/研发的 PRD",
        "inputs": "需求池（REQ 编号与验收标准）、业务目标、约束",
        "outputs": "PRD 文档：背景/目标/用户故事/功能规格/非功能要求/验收口径",
        "tool_ids": ["tool_requirements", "tool_apidoc"],
        "instructions": """# 执行指令（产品方案设计 PRD）
1. 开篇写「背景与目标」：用 2-3 句复述业务目标，并标注哪些是需求原文给出的、哪些是本次方案假设。
2. 按需求池的 REQ 编号逐条展开为功能规格：每个功能写「入口 / 操作流 / 结果 / 异常分支」四段，字段用真实命名。
3. 写 3-5 条用户故事，格式「作为<角色>，我希望<能力>，以便<价值>」，并关联 REQ 编号。
4. 写非功能要求：性能（给出可测指标写法，如首屏加载目标）、权限、兼容、可用性，不要编造已发生的实测数字。
5. 写验收口径：把每个 REQ 的验收标准映射到可执行的检查项。
6. 调用 tool_requirements 提交/核对需求条目，引用工具返回的真实 REQ 编号；如涉及接口字段，调用 tool_apidoc 记录术语表。
7. 末尾写「来源与依据」：上游需求池编号、工具返回、需求原文。""",
        "acceptance": "功能规格逐条对应 REQ 编号；用户故事与验收口径可追溯；无占位符；已引用工具真实编号",
    },
    "skill_ux": {
        "scenario": "有了 PRD，需要梳理页面结构、流程与信息架构",
        "inputs": "PRD 功能规格、需求池、用户故事",
        "outputs": "页面清单 + 信息架构 + 关键流程图（文字版）+ 线框说明",
        "tool_ids": ["tool_design"],
        "instructions": """# 执行指令（交互与信息架构）
1. 列出全部页面/视图，逐页写：路由或页面名、主要区块、核心组件、数据来源（对应哪个 REQ / 接口）。
2. 画关键任务流程（用编号步骤的文字版，如「1 进入看板 → 2 新建任务 → 3 保存 → 4 列表刷新」），覆盖主流程与至少一个异常分支。
3. 写信息层级：导航结构、全局状态（登录态/当前项目）、跨页共享数据的传递方式。
4. 为每个页面标注交互状态：加载、空、有数据、错误、无权限，共 5 态，不要遗漏错误态。
5. 调用 tool_design 提交 pages（name/layout/components/states），把工具返回的设计稿编号与文件清单写回成果。
6. 末尾写「来源与依据」：PRD 的 REQ 编号、上游步骤产出、设计工具返回。""",
        "acceptance": "页面清单完整且每页有 5 态说明；流程覆盖异常分支；已引用设计工具返回的真实编号",
    },
    "skill_visual_design": {
        "scenario": "信息架构确定后，产出高保真视觉规范与组件库",
        "inputs": "页面清单、线框说明、品牌约束（若有）",
        "outputs": "视觉 token（色板/字号/间距/圆角）+ 组件规格 + 页面标注",
        "tool_ids": ["tool_design"],
        "instructions": """# 执行指令（UI 视觉设计）
1. 定义设计 token 并给出具体值：主色/辅色/语义色（成功 警告 错误 信息）的 HEX、字号阶梯（如 12/14/16/20/28）、间距基线（4/8/12/16/24/32）、圆角与阴影层级。这些是本次方案的设计决策，不是编造的事实数据，必须给出具体值。
2. 逐个定义基础组件：按钮、输入框、卡片、标签、弹窗、表格、空状态，每个写「尺寸 / 状态（默认 hover disabled focus error）/ 使用规则」。
3. 为关键页面写标注：栅格列数、区块宽高策略、响应式断点（给出具体 px 断点）。
4. 写可访问性要求：对比度目标、焦点可见、键盘操作。
5. 调用 tool_design 提交 pages 与 tokens，把工具返回的组件清单与设计稿文件写回成果。
6. 末尾写「来源与依据」：上游信息架构、设计工具返回。""",
        "acceptance": "token 有具体取值；组件覆盖 5 态；响应式断点明确；已引用设计工具返回的真实文件",
    },
    "skill_frontend_dev": {
        "scenario": "设计稿与接口契约就绪，实现前端页面与组件",
        "inputs": "设计标注与组件规格、接口契约、PRD 功能规格",
        "outputs": "可运行的前端源码文件（组件/页面/样式/接口层）+ 自测说明",
        "tool_ids": ["tool_repo", "tool_ci"],
        "instructions": """# 执行指令（前端开发）
1. 先按接口契约里的真实路径与字段，写一个 api 层模块（如 api/client.js），把每个 endpoint 映射成具名函数，不要编造接口路径。
2. 按组件规格实现 2-4 个核心组件与 1-2 个页面，代码要完整可粘贴：包含 import、props、状态、事件处理、加载/空/错误三态渲染。
3. 样式以设计 token 为准，用 CSS 变量集中定义，不要散落魔法值。
4. 调用 tool_repo 提交 files（每个含 path/language/content），工具会真正写盘并做语法检查；把工具返回的文件清单与语法检查结果逐条写回成果。若 ok=false，按 error 修正后重提一次。
5. 调用 tool_ci 提交构建检查，引用它返回的真实检查结论。
6. 写自测说明：列出关键路径用例与预期结果；末尾写「来源与依据」：设计工具返回、接口契约、仓库与 CI 工具返回。""",
        "acceptance": "提交了真实源码文件且语法检查通过；接口调用与契约一致；已引用仓库/CI 工具返回的真实结果",
    },
    "skill_backend_dev": {
        "scenario": "PRD 与数据模型确定后，实现后端服务与接口",
        "inputs": "PRD 功能规格、接口与数据建模结论、技术评审意见",
        "outputs": "后端源码（路由/控制器/数据访问）+ 数据模型 DDL + 接口实现说明",
        "tool_ids": ["tool_repo", "tool_apidoc"],
        "instructions": """# 执行指令（后端开发）
1. 按已定接口契约逐条实现 handler：写清路径、方法、入参校验、返回结构、错误码，代码完整可粘贴。
2. 把数据模型落成 DDL（CREATE TABLE，含主键、索引、外键、字段类型与注释），与接口字段一一对应。
3. 写数据访问层：至少包含列表查询、单条查询、新增、更新四个方法，说明事务与并发处理方式。
4. 补输入校验与权限校验的具体规则，不要只写「需校验」。
5. 调用 tool_apidoc 提交 service 与 endpoints（method/path/summary/request/response），工具会生成 OpenAPI 文档；引用它返回的真实文件与接口数。
6. 调用 tool_repo 提交 files，引用语法检查结果；末尾写「来源与依据」：接口契约、PRD、工具返回。""",
        "acceptance": "DDL 与接口字段一致；提交了真实源码且语法检查通过；已引用 OpenAPI/仓库工具返回的真实文件",
    },
    "skill_api_db": {
        "scenario": "需求明确后设计接口契约与数据库表结构",
        "inputs": "PRD 功能规格、需求池、非功能要求",
        "outputs": "RESTful 接口契约表 + 数据模型（表/字段/关系/索引）+ 错误码约定",
        "tool_ids": ["tool_apidoc"],
        "instructions": """# 执行指令（接口与数据建模）
1. 按资源归纳接口，逐条给出：method、path（真实路径如 /api/projects/{id}/tasks）、summary、请求参数（名/类型/必填/校验）、响应结构（字段名与类型）、错误码。
2. 为列表接口写分页与排序参数、过滤条件；为写接口写幂等或唯一约束说明。
3. 设计数据表：逐表列字段（名/类型/约束/说明）、主键、索引、外键关系，并说明与接口的映射。
4. 写错误码表：码值、含义、HTTP 状态、客户端处理建议。
5. 调用 tool_apidoc 提交 service 与 endpoints，工具会生成 OpenAPI 与契约表文件；把返回的真实文件清单与接口数写回成果。
6. 末尾写「来源与依据」：PRD 的 REQ 编号、接口文档工具返回。""",
        "acceptance": "接口与表结构字段一一对应；错误码完整；已引用 OpenAPI 工具返回的真实文件与接口数",
    },
    "skill_arch_review": {
        "scenario": "各岗方案产出后做技术评审、任务拆解与质量把关",
        "inputs": "PRD、接口契约、前后端实现、测试计划",
        "outputs": "架构评审意见（结论/风险/整改项）+ 任务拆解与排期 + 质量门禁清单",
        "tool_ids": ["tool_repo", "tool_ci"],
        "instructions": """# 执行指令（技术方案与架构评审）
1. 按「可行性 / 性能 / 安全 / 可维护性 / 成本」五个维度逐项评审，每项写「现状（引用上游步骤编号与具体事实）→ 问题 → 结论 → 整改建议」，不要写泛泛的方法论。
2. 列出必须整改项（Blocker）与建议优化项（Nice-to-have），各给责任岗位与验收方式。
3. 写任务拆解与排期：按依赖关系列任务、前置、责任岗位、相对工作量（用 T 恤尺码 S/M/L，不编造真实人日）。
4. 写质量门禁清单：列出进入下一阶段前必须满足的可检查条件。
5. 调用 tool_ci 提交构建/门禁检查，引用返回的真实结论；调用 tool_repo 记录评审记录文件。
6. 末尾写「来源与依据」：各上游步骤编号、CI 与仓库工具返回。""",
        "acceptance": "评审逐维度引用上游具体事实；整改项有责任岗位与验收方式；已引用 CI 工具真实结论",
    },
    "skill_test_design": {
        "scenario": "需求与实现就绪，设计测试用例",
        "inputs": "PRD 验收标准、接口契约、前端交互 5 态说明",
        "outputs": "测试用例集（编号/前置/步骤/预期）+ 覆盖矩阵",
        "tool_ids": ["tool_bugtrack"],
        "instructions": """# 执行指令（测试用例设计）
1. 按 REQ 编号逐条设计用例，每条写：用例编号 TC-xx、关联 REQ、前置条件、操作步骤（编号列出）、预期结果（可观测）、优先级。
2. 覆盖四类：功能主流程、边界值、异常/错误分支、权限与兼容；每类至少 2 条，总计不少于 12 条。
3. 为接口补用例：状态码、字段校验、分页边界；为前端补空/加载/错误三态用例。
4. 写覆盖矩阵：REQ 编号 × 用例编号，标出未覆盖项并说明原因（用完整句子，禁止占位符）。
5. 调用 tool_bugtrack 提交 defects（可为空列表表示设计阶段暂无缺陷），并引用工具返回；若设计阶段发现疑似缺陷，按 severity/steps/expected/actual 提交。
6. 末尾写「来源与依据」：PRD 的 REQ 编号、接口契约、缺陷工具返回。""",
        "acceptance": "用例不少于 12 条且覆盖四类；每条关联 REQ；覆盖矩阵无遗漏未说明项；已引用工具返回",
    },
    "skill_test_exec": {
        "scenario": "用例就绪，执行测试、登记缺陷并出结论",
        "inputs": "测试用例集、各岗实现、接口契约、构建结果",
        "outputs": "测试执行记录 + 缺陷清单（编号/等级/复现）+ 测试报告与放行结论",
        "tool_ids": ["tool_bugtrack", "tool_ci"],
        "instructions": """# 执行指令（测试执行与缺陷管理）
1. 逐条执行用例，写执行记录：TC 编号、执行方式（静态核对/接口调用/代码走查）、实际结果、判定（通过/不通过/阻塞）。本环境不接真实运行环境，必须如实说明执行方式是「静态核对」，不得声称已真实跑过浏览器或线上环境。
2. 对不通过项登记缺陷：编号、等级（Blocker/Major/Minor）、复现步骤、期望、实际、责任岗位、状态。
3. 调用 tool_bugtrack 提交 defects，工具会编号并落盘；把返回的真实缺陷编号与统计写回成果。
4. 调用 tool_ci 引用构建检查结论，作为「是否具备提测条件」的依据。
5. 写覆盖统计与遗留风险，给出明确的放行结论（通过 / 有条件通过 / 不通过）及理由。
6. 末尾写「来源与依据」：用例集、缺陷工具返回、CI 工具返回。""",
        "acceptance": "执行方式与判定如实；缺陷有编号等级与复现；结论明确；已引用缺陷/CI 工具真实返回",
    },
}

SKILLS = [
    ("skill_req_analysis", "需求分析与管理", "拆解用户与业务诉求，输出需求清单、优先级与验收标准"),
    ("skill_prd", "产品方案设计（PRD）", "编写 PRD、用户故事与功能规格"),
    ("skill_ux", "交互与信息架构", "梳理页面流程、信息架构与线框图"),
    ("skill_visual_design", "UI 视觉设计", "输出高保真设计稿、视觉规范与组件库"),
    ("skill_frontend_dev", "前端开发", "按设计稿实现页面、组件与交互逻辑"),
    ("skill_backend_dev", "后端开发", "实现接口、业务逻辑与数据访问"),
    ("skill_api_db", "接口与数据建模", "设计 RESTful/GraphQL 接口契约与数据库表结构"),
    ("skill_arch_review", "技术方案与架构评审", "评估可行性、性能、安全与技术方案"),
    ("skill_test_design", "测试用例设计", "编写功能、边界与回归测试用例"),
    ("skill_test_exec", "测试执行与缺陷管理", "执行测试、提交与回归缺陷、出具测试报告"),
]

# ---------------------------------------------------------------- 工具种子
# 需求收集模板的槽位白名单：模型出题时用 slot 声明每题覆盖哪些维度，
# 运行时据此做覆盖度校验（只校验维度齐不齐，不校验题干措辞）。
CLARIFICATION_SLOTS = (
    "who", "where", "when", "problem", "workaround", "current_cost",
    "emotion", "intensity", "coverage", "frequency", "impact",
    "expectation", "gap", "success_criteria", "essential_need",
)
# 覆盖度检查的核心维度（缺了就回灌让模型补题，二次仍缺则放行并标注假设）
CORE_CLARIFICATION_SLOTS = (
    "who", "where", "when", "problem", "workaround",
    "emotion", "coverage", "frequency", "impact",
    "expectation", "gap", "success_criteria",
)

# 每项：(id, 名称, 描述, handler_ref, 参数 JSON Schema)。
# handler_ref 全部是真实内置处理器（tools_runtime._builtin 里的白名单），
# 不再使用 register_only —— 那样模型调用只会拿到「不在白名单」的错误。
def _obj(props, required=()):
    return {"type": "object", "properties": props,
            "required": list(required), "additionalProperties": False}


def _arr(item_schema):
    return {"type": "array", "items": item_schema}


TOOLS = [
    ("tool_requirements", "需求池", "登记需求条目、生成 REQ 编号与验收标准，落盘需求池文档",
     "requirements_pool", _obj({
         "project": {"type": "string", "description": "项目/产品名"},
         "items": _arr(_obj({
             "title": {"type": "string", "description": "需求一句话描述"},
             "module": {"type": "string", "description": "所属模块"},
             "priority": {"type": "string", "enum": ["Must", "Should", "Could", "Won't"],
                          "description": "MoSCoW 优先级"},
             "acceptance": {"type": "string", "description": "可验证的验收标准"},
         }, ("title", "priority", "acceptance"))),
     }, ("project", "items"))),

    ("tool_design", "设计协作（Figma/蓝湖）", "登记页面标注与设计 token，生成设计规范文档并落盘",
     "design_spec", _obj({
         "pages": _arr(_obj({
             "name": {"type": "string", "description": "页面或视图名"},
             "layout": {"type": "string", "description": "栅格与区块布局说明"},
             "components": {"type": "string", "description": "使用的组件清单"},
             "states": {"type": "string", "description": "加载/空/有数据/错误/无权限 五态说明"},
         }, ("name",))),
         "tokens": {"type": "object", "description": "色板/字号/间距/圆角等设计 token，键值对"},
     }, ("pages",))),

    ("tool_repo", "代码仓库（Git）", "把源码文件真实写入工作区并做语法检查，返回文件清单",
     "code_repo", _obj({
         "commit_message": {"type": "string", "description": "本次提交说明"},
         "files": _arr(_obj({
             "path": {"type": "string", "description": "相对路径，如 src/api/client.js"},
             "language": {"type": "string", "description": "js | python | css | html | json | sql | markdown"},
             "content": {"type": "string", "description": "文件完整内容"},
         }, ("path", "content"))),
     }, ("files",))),

    ("tool_ci", "持续集成/构建", "检查工作区文件完整性、运行语法校验，生成构建报告并落盘",
     "ci_build", _obj({
         "stage": {"type": "string", "description": "构建阶段，如 build / test / gate"},
         "checks": {"type": "array", "items": {"type": "string"},
                    "description": "要执行的检查项名称"},
     }, ("stage",))),

    ("tool_apidoc", "接口文档（Swagger）", "根据接口定义生成 OpenAPI 3.0 与契约表并落盘",
     "api_contract", _obj({
         "service": {"type": "string", "description": "服务名"},
         "endpoints": _arr(_obj({
             "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
             "path": {"type": "string", "description": "接口路径，如 /api/projects/{id}/tasks"},
             "summary": {"type": "string", "description": "接口用途"},
             "request": {"type": "string", "description": "请求参数与结构说明"},
             "response": {"type": "string", "description": "响应结构说明"},
         }, ("method", "path", "summary"))),
     }, ("service", "endpoints"))),

    ("tool_bugtrack", "缺陷跟踪", "登记缺陷并编号、分级，生成缺陷清单与统计并落盘",
     "bug_tracker", _obj({
         "defects": _arr(_obj({
             "title": {"type": "string", "description": "缺陷标题"},
             "severity": {"type": "string", "enum": ["Blocker", "Major", "Minor"]},
             "steps": {"type": "string", "description": "复现步骤"},
             "expected": {"type": "string", "description": "期望结果"},
             "actual": {"type": "string", "description": "实际结果"},
         }, ("title", "severity"))),
     }, ("defects",))),

    # 人机协作：题目由模型自行定义并通过参数提交；框架只约束结构，不提供任何题干。
    ("tool_ask_story", "收集用户故事（人机澄清）",
     "向人类发起一次需求澄清：提交你自行定义的问题，本步骤暂停等待人类作答，"
     "答案以工具回执返回本轮后你再继续；不要自行编造答案，不要与其他工具同轮调用",
     "ask_human_story", _obj({
         "input_kind": {"type": "string", "enum": ["requirement", "solution"],
                        "description": "你判断原始输入是需求还是方案"},
         "inferred_need": {"type": "string", "description": "若为方案，你推测的本质需求"},
         "questions": _arr(_obj({
             "id": {"type": "string", "description": "题号，如 Q1"},
             "slot": {"type": "array", "items": {"type": "string",
                      "enum": list(CLARIFICATION_SLOTS)},
                      "description": "本题覆盖的模板维度，可多选"},
             "question": {"type": "string", "description": "面向人类的题干，由你撰写"},
             "why": {"type": "string", "description": "为什么问这个"},
             "type": {"type": "string", "enum": ["text", "single", "multi", "scale"],
                      "description": "题目类型"},
             "options": {"type": "array", "items": {"type": "string"},
                         "description": "single / multi / scale 必填"},
             "placeholder": {"type": "string", "description": "text 题的填写引导"},
             "default_answer": {"type": "string", "description": "必填；跳过或超时时采用"},
             "required": {"type": "boolean", "description": "是否必答"},
             "affects": {"type": "string", "description": "影响哪部分交付物"},
         }, ("id", "question", "type", "default_answer"))),
     }, ("questions",))),
]

# 六个产品研发岗位：职责 / 交付物 / 验收标准 / 边界 / 技能 / 工具
POSITIONS = [
    ("pos_pm", "产品经理", "business",
     "负责需求分析与管理：梳理用户与业务诉求，定义产品目标、范围与优先级，对齐各方预期",
     "产品需求文档（PRD）+ 需求清单与验收标准",
     ["需求与业务目标一致", "范围与优先级清晰", "验收标准可测", "不做出技术可行性误判"],
     "不替代技术决策、不写代码、不擅自承诺上线时间",
     ["skill_req_analysis", "skill_prd"],
     ["tool_requirements", "tool_ask_story"]),
    ("pos_ui", "UI 设计师", "functional",
     "负责产品视觉与交互设计：基于需求产出信息架构、线框图与高保真设计稿，沉淀设计规范与组件库",
     "交互线框 + 高保真设计稿 + 设计规范/组件库",
     ["覆盖核心页面与关键流程", "视觉风格统一且可用", "标注清晰、开发可直接还原", "与需求一致"],
     "不写前端代码、不做后端逻辑、不决定技术方案",
     ["skill_ux", "skill_visual_design"],
     ["tool_design"]),
    ("pos_fe", "前端工程师", "functional",
     "按设计稿与接口契约实现前端页面、组件与交互逻辑，保障性能与兼容",
     "可运行的前端代码 + 自测说明",
     ["与设计稿一致", "接口联调通过", "关键路径自测通过", "无明显性能与兼容问题"],
     "不改后端接口定义（如需变更走评审）、不做产品决策",
     ["skill_frontend_dev", "skill_ux"],
     ["tool_repo", "tool_ci"]),
    ("pos_be", "后端工程师", "functional",
     "负责接口、业务逻辑与数据访问实现，设计数据模型与接口契约，保障稳定性与性能",
     "后端服务代码 + 接口实现 + 数据模型",
     ["接口符合契约", "核心逻辑有自测", "数据模型合理", "无明显安全与性能隐患"],
     "不擅自改产品需求、不做 UI 设计",
     ["skill_backend_dev", "skill_api_db"],
     ["tool_repo", "tool_apidoc"]),
    ("pos_tm", "技术经理", "functional",
     "负责技术方案与架构评审、任务拆解与排期、跨岗位协调与质量把关",
     "技术方案/架构评审意见 + 排期与分工",
     ["方案可行且风险可控", "任务拆解与依赖清晰", "关键决策有据可依", "质量门禁被执行"],
     "不直接替代各岗位交付、不对产品范围做最终拍板（与 PM 对齐）",
     ["skill_arch_review", "skill_api_db", "skill_backend_dev"],
     ["tool_repo", "tool_ci"]),
    ("pos_qa", "测试工程师", "functional",
     "负责测试设计与执行：覆盖功能、边界与回归，管理缺陷直至闭环，出具测试结论",
     "测试用例集 + 测试报告 + 缺陷清单",
     ["覆盖需求与关键路径", "缺陷有复现与等级", "回归通过方可放行", "结论明确（通过/不通过）"],
     "不修改业务代码、不决定需求范围",
     ["skill_test_design", "skill_test_exec"],
     ["tool_bugtrack"]),
]


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def fetch_all(sql: str, params=()):
    conn = connect()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def fetch_one(sql: str, params=()):
    conn = connect()
    try:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def execute(sql: str, params=()):
    conn = connect()
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(conn)
        _seed(conn)
        conn.commit()
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    """为早期创建的库补齐新增列（CREATE TABLE IF NOT EXISTS 不会改旧表）。"""
    additions = {
        "tools": {"config_json": "TEXT NOT NULL DEFAULT '{}'"},
        "skills": {"spec_json": "TEXT NOT NULL DEFAULT '{}'"},
        "task_steps": {
            "depends_on": "TEXT NOT NULL DEFAULT '[]'",
            "layer": "INTEGER NOT NULL DEFAULT 1",
        },
        "tasks": {"clarification_rounds": "INTEGER NOT NULL DEFAULT 0"},
        "clarification_rounds": {"agent_run_id": "TEXT"},
    }
    for table, cols in additions.items():
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in cols.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO organizations(id, name) VALUES (?, ?)",
        (DEFAULT_ORG, "演示小公司"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO users(id, org_id, name, role) VALUES (?, ?, ?, ?)",
        (DEFAULT_USER, DEFAULT_ORG, "老板", "owner"),
    )
    tool_names = {tid: name for tid, name, *_ in TOOLS}
    # 预置技能：把 SKILL.md 规范（frontmatter + 正文）、允许工具一并落库。
    # 用 UPSERT 而非 INSERT OR IGNORE，便于日后补充/修订预置内容时刷新字段，
    # 同时保留 enabled / created_by 等用户状态，不需要删库。
    for sid, name, desc in SKILLS:
        s = SKILL_SPECS[sid]
        allowed = [tool_names[t] for t in s["tool_ids"] if t in tool_names]
        spec = {
            "name": name, "description": desc, "version": "1.0",
            "scenario": s["scenario"], "inputs": s["inputs"], "outputs": s["outputs"],
            "instructions": s["instructions"], "acceptance": s["acceptance"],
            "allowed_tools_label": allowed,
        }
        conn.execute(
            "INSERT INTO skills(id, org_id, name, description, prompt_template, tool_ids, "
            "spec_json, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, 'system') "
            "ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, description=excluded.description, "
            "prompt_template=excluded.prompt_template, tool_ids=excluded.tool_ids, "
            "spec_json=excluded.spec_json",
            (sid, DEFAULT_ORG, name, desc, s["instructions"],
             json.dumps(s["tool_ids"], ensure_ascii=False),
             json.dumps(spec, ensure_ascii=False)),
        )
    # 预置工具：真实 builtin 处理器 + 参数 JSON Schema（register_only 已废弃）
    for tid, name, desc, ref, schema in TOOLS:
        conn.execute(
            "INSERT INTO tools(id, org_id, name, description, schema_json, handler_type, "
            "handler_ref, config_json, created_by) "
            "VALUES (?, ?, ?, ?, ?, 'builtin', ?, '{}', 'system') "
            "ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, description=excluded.description, "
            "schema_json=excluded.schema_json, handler_type='builtin', "
            "handler_ref=excluded.handler_ref",
            (tid, DEFAULT_ORG, name, desc,
             json.dumps(schema, ensure_ascii=False), ref),
        )
    for pid, name, dept, resp, deliver, criteria, boundary, skills, tools in POSITIONS:
        conn.execute(
            "INSERT OR IGNORE INTO positions(id, org_id, name, dept_type, responsibility, "
            "deliverable, acceptance_criteria, boundary) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, DEFAULT_ORG, name, dept, resp, deliver,
             json.dumps(criteria, ensure_ascii=False), boundary),
        )
        for sid in skills:
            conn.execute(
                "INSERT OR IGNORE INTO position_skills(position_id, skill_id) VALUES (?, ?)",
                (pid, sid),
            )
        for tid in tools:
            conn.execute(
                "INSERT OR IGNORE INTO position_tools(position_id, tool_id) VALUES (?, ?)",
                (pid, tid),
            )
