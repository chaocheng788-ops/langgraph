"""工具与技能注册表：系统内置 + 用户端可注册，运行时按岗位动态挂载。

工程约束（延续 harness 的「可注册、可替换、可追溯」）：
1. 岗位编制不写死能力，技能与工具以 id 关联，新增/编辑岗位时按需勾选；
2. 自定义工具支持两类受限处理器：内置能力、编译器 / 代码检查；
3. Skill 按标准规范（SKILL.md）录入，结构化字段与正文一起落库；
4. 安全边界：试运行只做语法编译检查，不执行任意业务代码，不登记外部回调。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import db

ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = ROOT / "data" / "tmp"

# ---------------------------------------------------------------- 处理器目录

BUILTIN_HANDLERS = {
    # 产品研发流程：产出并落盘真实交付物
    "requirements_pool": "需求池：登记需求条目、生成 REQ 编号与验收标准，落盘需求池文档",
    "design_spec": "设计协作：登记页面标注与设计 token，生成设计规范文档并落盘",
    "code_repo": "代码仓库：把源码文件真实写入工作区并做静态语法检查",
    "ci_build": "持续集成：扫描工作区文件、运行静态校验，生成构建报告并落盘",
    "api_contract": "接口文档：根据接口定义生成 OpenAPI 3.0 与契约表并落盘",
    "bug_tracker": "缺陷跟踪：登记缺陷并编号分级，生成缺陷清单与统计并落盘",
    "ask_human_story": "人机澄清：模型自定义问题并传参，本步骤挂起等待人类作答后从快照续跑",
    # 经营分析遗留能力（保留兼容用户自建工具）
    "read_table": "读取组织空间内本期数据表",
    "align_schema": "校验字段口径一致性",
    "compute_yoy": "计算同比 / 环比",
    "reconcile": "核对与财务账目差异",
    "add_citation": "为结论附加来源引用",
    "risk_scan": "扫描敏感与承诺性措辞",
}

COMPILER_HANDLERS = {
    "js": "JavaScript / GS 编译器 · 语法检查（node --check）",
    "python": "Python 编译器 · 语法检查（py_compile）",
    "register_only": "自定义编译器 · 仅登记调用约定，不执行代码",
}

HANDLER_CATALOG = {
    "builtin": {
        "label": "内置能力",
        "hint": "复用平台已有的数据、口径、引用与风险扫描能力，参数规范可自定义。",
        "handlers": BUILTIN_HANDLERS,
    },
    "compiler": {
        "label": "编译器 / 代码工具（自定义工具）",
        "hint": "登记一个编译器类工具（如 GS 编译器）：可录入参数 Schema、调用约定，并试运行语法检查。",
        "handlers": COMPILER_HANDLERS,
    },
}

# Skill 标准规范（对齐 SKILL.md 的 frontmatter + Markdown 正文）
SKILL_SPEC_FIELDS = [
    {"key": "name", "label": "技能名称", "required": True, "hint": "唯一标识，建议小写英文或中文短名"},
    {"key": "description", "label": "描述 / 何时使用", "required": True, "hint": "写清触发条件，Agent 据此判断是否调用"},
    {"key": "version", "label": "版本", "required": False, "hint": "例如 1.0"},
    {"key": "scenario", "label": "适用场景", "required": False, "hint": "哪类任务、哪个岗位会用到"},
    {"key": "inputs", "label": "输入", "required": False, "hint": "需要哪些资料与参数"},
    {"key": "outputs", "label": "输出", "required": False, "hint": "交付什么、什么格式"},
    {"key": "instructions", "label": "执行指令（正文）", "required": True, "hint": "分步骤写清怎么做，即 SKILL.md 正文"},
    {"key": "acceptance", "label": "验收标准", "required": False, "hint": "什么算合格"},
    {"key": "allowed_tools", "label": "允许调用的工具", "required": False, "hint": "勾选已注册工具"},
]

SAMPLE_SKILL_MD = """---
name: 竞品对标分析
description: 当需要对比同类产品并给出可引用结论时使用
version: 1.0
scenario: 市场与竞品简报、投标方案
inputs: 竞品公开资料、本期数据表
outputs: 对比表 + 结论（每处标注来源）
allowed-tools: 读取数据表, 出处标注
---

# 执行指令
1. 读取本期资料，按统一口径整理对比维度。
2. 逐项给出差异，并为每个结论标注出处。
3. 输出对比表与结论，不编造未提供的数字。

# 验收标准
- 每处结论都能追溯到输入材料
- 不出现对外承诺性措辞
"""


def _loads(value, fallback):
    try:
        return json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def _dumps(value) -> str:
    return json.dumps(value or {}, ensure_ascii=False)


# ---------------------------------------------------------------- 读取

def get_tools(org_id: str, enabled_only: bool = True):
    sql = "SELECT * FROM tools WHERE org_id = ?"
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY created_at, id"
    rows = db.fetch_all(sql, (org_id,))
    for r in rows:
        r["schema_json"] = _loads(r.get("schema_json"), {})
        r["config"] = _loads(r.get("config_json"), {})
        r.pop("config_json", None)
    return rows


def get_skills(org_id: str, enabled_only: bool = True):
    sql = "SELECT * FROM skills WHERE org_id = ?"
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY created_at, id"
    rows = db.fetch_all(sql, (org_id,))
    for r in rows:
        r["tool_ids"] = _loads(r.get("tool_ids"), [])
        r["spec"] = _loads(r.get("spec_json"), {})
        r.pop("spec_json", None)
    return rows


def get_positions(org_id: str, enabled_only: bool = True):
    sql = "SELECT * FROM positions WHERE org_id = ?"
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY created_at, id"
    rows = db.fetch_all(sql, (org_id,))
    for r in rows:
        _hydrate_position(r)
    return rows


def _hydrate_position(r):
    r["acceptance_criteria"] = _loads(r.get("acceptance_criteria"), [])
    r["skill_ids"] = [
        x["skill_id"] for x in db.fetch_all(
            "SELECT skill_id FROM position_skills WHERE position_id = ?", (r["id"],)
        )
    ]
    r["tool_ids"] = [
        x["tool_id"] for x in db.fetch_all(
            "SELECT tool_id FROM position_tools WHERE position_id = ?", (r["id"],)
        )
    ]
    return r


def get_position(position_id: str):
    r = db.fetch_one("SELECT * FROM positions WHERE id = ?", (position_id,))
    return _hydrate_position(r) if r else None


def registry_meta(org_id: str):
    """配置页一次性拿到：编制清单、可勾选能力、处理器目录、Skill 规范模板。"""
    return {
        "positions": get_positions(org_id, enabled_only=False),
        "tools": get_tools(org_id, enabled_only=False),
        "skills": get_skills(org_id, enabled_only=False),
        "handler_catalog": HANDLER_CATALOG,
        "skill_spec_fields": SKILL_SPEC_FIELDS,
        "sample_skill_md": SAMPLE_SKILL_MD,
    }


def onboarding_status(org_id: str):
    """只以「在编岗位」判断是否需要引导：技能与工具是岗位的可选增强，不阻塞派任务。"""
    positions = get_positions(org_id)
    skills = get_skills(org_id)
    tools = get_tools(org_id)
    return {
        "position_count": len(positions),
        "skill_count": len(skills),
        "tool_count": len(tools),
        "needs_setup": len(positions) == 0,
        "has_capabilities": bool(skills or tools),
    }


def restore_defaults(org_id: str):
    """一键启用示例组织：只恢复预置项与其挂载关系，不动任何用户自建或已改名的记录。"""
    conn = db.connect()
    try:
        for sid, *_ in db.SKILLS:
            conn.execute("UPDATE skills SET enabled=1 WHERE id=? AND org_id=?", (sid, org_id))
        for tid, *_ in db.TOOLS:
            conn.execute("UPDATE tools SET enabled=1 WHERE id=? AND org_id=?", (tid, org_id))
        for pid, *_ in db.POSITIONS:
            conn.execute("UPDATE positions SET enabled=1 WHERE id=? AND org_id=?", (pid, org_id))
        db._seed(conn)  # INSERT OR IGNORE：补回缺失的预置记录与岗位挂载关系
        conn.commit()
    finally:
        conn.close()
    return onboarding_status(org_id)


# ---------------------------------------------------------------- 自定义工具

def _validate_refs(org_id: str, skill_ids, tool_ids):
    known_skills = {r["id"] for r in db.fetch_all(
        "SELECT id FROM skills WHERE org_id = ?", (org_id,))}
    known_tools = {r["id"] for r in db.fetch_all(
        "SELECT id FROM tools WHERE org_id = ?", (org_id,))}
    bad_s = [x for x in skill_ids if x not in known_skills]
    bad_t = [x for x in tool_ids if x not in known_tools]
    if bad_s or bad_t:
        raise ValueError("引用了不存在的技能或工具：" + "、".join(bad_s + bad_t))


def _normalize_tool(payload):
    """新建与编辑共用同一套校验，避免两条路径的规则漂移。"""
    name = (payload.name or "").strip()
    if not name:
        raise ValueError("工具名称不能为空")
    if payload.handler_type not in HANDLER_CATALOG:
        raise ValueError("不支持的处理器类型")
    catalog = HANDLER_CATALOG[payload.handler_type]
    if payload.handler_ref not in catalog["handlers"]:
        raise ValueError("handler_ref 必须在白名单内：" + "、".join(catalog["handlers"]))
    schema = payload.schema_json if isinstance(payload.schema_json, dict) else {}
    if schema.get("type") not in (None, "object"):
        raise ValueError("参数规范的顶层 type 必须是 object")
    config = payload.config if isinstance(payload.config, dict) else {}
    try:
        timeout = max(1, min(30, int(config.get("timeout", 8))))
    except (TypeError, ValueError):
        timeout = 8
    config = {
        "timeout": timeout,
        "language": str(config.get("language", "")),
        "invocation": str(config.get("invocation", ""))[:500],
        "note": str(config.get("note", ""))[:500],
    }
    return {
        "name": name,
        "description": payload.description,
        "schema_json": _dumps(schema),
        "handler_type": payload.handler_type,
        "handler_ref": payload.handler_ref,
        "config_json": _dumps(config),
    }


def register_tool(org_id: str, payload, user_id: str):
    d = _normalize_tool(payload)
    tool_id = "tool_usr_" + uuid.uuid4().hex[:10]
    db.execute(
        "INSERT INTO tools(id, org_id, name, description, schema_json, handler_type, "
        "handler_ref, config_json, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (tool_id, org_id, d["name"], d["description"], d["schema_json"],
         d["handler_type"], d["handler_ref"], d["config_json"], user_id),
    )
    return db.fetch_one("SELECT * FROM tools WHERE id = ?", (tool_id,))


def update_tool(tool_id: str, payload):
    """编辑已注册工具：created_by / enabled 保持不变，注册表其余字段整体替换。"""
    if not db.fetch_one("SELECT id FROM tools WHERE id = ?", (tool_id,)):
        raise ValueError("工具不存在")
    d = _normalize_tool(payload)
    db.execute(
        "UPDATE tools SET name=?, description=?, schema_json=?, handler_type=?, "
        "handler_ref=?, config_json=? WHERE id=?",
        (d["name"], d["description"], d["schema_json"], d["handler_type"],
         d["handler_ref"], d["config_json"], tool_id),
    )
    return db.fetch_one("SELECT * FROM tools WHERE id = ?", (tool_id,))


def test_tool(payload):
    """试运行：编译器类只做语法编译检查，不执行代码；内置能力只展示定义。"""
    code = payload.code or ""
    if len(code) > 20000:
        raise ValueError("代码过长（上限 20000 字符）")
    if payload.handler_type == "builtin":
        desc = BUILTIN_HANDLERS.get(payload.handler_ref, "")
        return {"ok": bool(desc), "output":
                f"内置能力「{payload.handler_ref}」：{desc}\n真实任务中由生成 Agent 按参数规范调用。"}
    if payload.handler_type != "compiler":
        raise ValueError("不支持的处理器类型")
    ref = payload.handler_ref
    if ref not in COMPILER_HANDLERS:
        raise ValueError("编译器处理器必须在白名单内")
    if ref == "register_only":
        note = (payload.config or {}).get("invocation") or "未填写调用约定"
        return {"ok": True, "output": f"自定义编译器已登记（不执行代码）\n调用约定：{note}"}
    if not code.strip():
        raise ValueError("请先填入要检查的代码")

    if ref == "python":
        try:
            compile(code, "<custom-tool>", "exec")
            return {"ok": True, "output": "Python 语法编译通过（py_compile，未执行代码）"}
        except SyntaxError as exc:
            return {"ok": False, "output": f"语法错误：第 {exc.lineno} 行 · {exc.msg}"}

    # js / GS：写临时文件后调用 node --check，固定 argv、无 shell、限时
    try:
        timeout = max(1, min(30, int((payload.config or {}).get("timeout", 8))))
    except (TypeError, ValueError):
        timeout = 8
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".js", dir=str(TMP_DIR),
                                    encoding="utf-8", delete=False) as fh:
        fh.write(code)
        path = fh.name
    try:
        proc = subprocess.run(
            ["node", "--check", path], capture_output=True, text=True,
            timeout=timeout, shell=False,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return {"ok": proc.returncode == 0,
                "output": out.strip() or ("JS / GS 语法编译通过" if proc.returncode == 0 else "编译失败")}
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return {"ok": False, "output": f"无法完成编译检查：{type(exc).__name__}: {exc}"}
    finally:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- Skill 标准规范

def build_skill_md(spec: dict, body: str = "") -> str:
    """把结构化规范渲染成标准 SKILL.md（frontmatter + 正文）。"""
    lines = ["---"]
    for key in ("name", "description", "version", "scenario", "inputs", "outputs"):
        val = str(spec.get(key, "") or "").strip()
        if val:
            lines.append(f"{key}: {val}")
    tools = spec.get("allowed_tools_label") or []
    if tools:
        lines.append("allowed-tools: " + ", ".join(tools))
    lines.append("---")
    if body.strip():
        lines.append("")
        lines.append(body.strip())
    acceptance = str(spec.get("acceptance", "") or "").strip()
    if acceptance:
        lines += ["", "# 验收标准", acceptance]
    return "\n".join(lines) + "\n"


def _normalize_skill(org_id: str, payload):
    name = (payload.name or "").strip()
    if not name:
        raise ValueError("技能名称不能为空")
    tool_ids = list(dict.fromkeys(payload.tool_ids or []))
    _validate_refs(org_id, [], tool_ids)
    spec = payload.spec if isinstance(payload.spec, dict) else {}
    spec = dict(spec)
    spec.setdefault("name", name)
    spec.setdefault("description", payload.description)
    spec.setdefault("version", "1.0")
    spec["instructions"] = str(spec.get("instructions", "") or payload.prompt_template or "")
    if not str(spec.get("description", "")).strip():
        raise ValueError("按 Skill 规范，description（何时使用）不能为空")
    if not str(spec["instructions"]).strip():
        raise ValueError("按 Skill 规范，执行指令正文不能为空")
    tool_names = [r["name"] for r in db.fetch_all(
        "SELECT name FROM tools WHERE org_id = ? AND id IN (%s)" % ",".join("?" * len(tool_ids)),
        [org_id] + tool_ids)] if tool_ids else []
    spec["allowed_tools_label"] = tool_names
    body = payload.prompt_template or str(spec["instructions"])
    return {
        "name": name,
        "description": payload.description,
        "prompt_template": body,
        "tool_ids_json": json.dumps(tool_ids, ensure_ascii=False),
        "spec_json": _dumps(spec),
        "skill_md": build_skill_md(spec, body),
    }


def register_skill(org_id: str, payload, user_id: str):
    d = _normalize_skill(org_id, payload)
    skill_id = "skill_usr_" + uuid.uuid4().hex[:10]
    db.execute(
        "INSERT INTO skills(id, org_id, name, description, prompt_template, tool_ids, "
        "spec_json, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (skill_id, org_id, d["name"], d["description"], d["prompt_template"],
         d["tool_ids_json"], d["spec_json"], user_id),
    )
    row = db.fetch_one("SELECT * FROM skills WHERE id = ?", (skill_id,))
    row["skill_md"] = d["skill_md"]
    return row


def update_skill(skill_id: str, payload, org_id: str):
    """编辑已注册技能：规范字段、正文与允许工具整体替换，created_by / enabled 不变。"""
    if not db.fetch_one("SELECT id FROM skills WHERE id = ?", (skill_id,)):
        raise ValueError("技能不存在")
    d = _normalize_skill(org_id, payload)
    db.execute(
        "UPDATE skills SET name=?, description=?, prompt_template=?, tool_ids=?, "
        "spec_json=? WHERE id=?",
        (d["name"], d["description"], d["prompt_template"], d["tool_ids_json"],
         d["spec_json"], skill_id),
    )
    row = db.fetch_one("SELECT * FROM skills WHERE id = ?", (skill_id,))
    row["skill_md"] = d["skill_md"]
    return row


# ---------------------------------------------------------------- 岗位编制

def create_position(org_id: str, payload, user_id: str):
    name = (payload.name or "").strip()
    if not name:
        raise ValueError("岗位名称不能为空")
    if payload.dept_type not in ("functional", "business"):
        raise ValueError("部门类型只能是 functional / business")
    skill_ids = list(dict.fromkeys(payload.skill_ids or []))
    tool_ids = list(dict.fromkeys(payload.tool_ids or []))
    _validate_refs(org_id, skill_ids, tool_ids)
    pid = "pos_usr_" + uuid.uuid4().hex[:10]
    db.execute(
        "INSERT INTO positions(id, org_id, name, dept_type, responsibility, deliverable, "
        "acceptance_criteria, boundary, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (pid, org_id, name, payload.dept_type, payload.responsibility,
         payload.deliverable, json.dumps(payload.acceptance_criteria, ensure_ascii=False),
         payload.boundary, user_id),
    )
    _replace_refs(pid, skill_ids, tool_ids)
    return get_position(pid)


def update_position(position_id: str, payload, org_id: str):
    if not get_position(position_id):
        raise ValueError("岗位不存在")
    name = (payload.name or "").strip()
    if not name:
        raise ValueError("岗位名称不能为空")
    if payload.dept_type not in ("functional", "business"):
        raise ValueError("部门类型只能是 functional / business")
    skill_ids = list(dict.fromkeys(payload.skill_ids or []))
    tool_ids = list(dict.fromkeys(payload.tool_ids or []))
    _validate_refs(org_id, skill_ids, tool_ids)
    db.execute(
        "UPDATE positions SET name=?, dept_type=?, responsibility=?, deliverable=?, "
        "acceptance_criteria=?, boundary=? WHERE id=?",
        (name, payload.dept_type, payload.responsibility, payload.deliverable,
         json.dumps(payload.acceptance_criteria, ensure_ascii=False),
         payload.boundary, position_id),
    )
    _replace_refs(position_id, skill_ids, tool_ids)
    return get_position(position_id)


def _replace_refs(position_id: str, skill_ids, tool_ids):
    db.execute("DELETE FROM position_skills WHERE position_id = ?", (position_id,))
    db.execute("DELETE FROM position_tools WHERE position_id = ?", (position_id,))
    for sid in skill_ids:
        db.execute("INSERT OR IGNORE INTO position_skills(position_id, skill_id) VALUES (?, ?)",
                   (position_id, sid))
    for tid in tool_ids:
        db.execute("INSERT OR IGNORE INTO position_tools(position_id, tool_id) VALUES (?, ?)",
                   (position_id, tid))


def set_enabled(table: str, item_id: str, enabled: bool):
    if table not in ("tools", "skills", "positions"):
        raise ValueError("不支持的表")
    db.execute(f"UPDATE {table} SET enabled = ? WHERE id = ?", (1 if enabled else 0, item_id))
    return db.fetch_one(f"SELECT * FROM {table} WHERE id = ?", (item_id,))
