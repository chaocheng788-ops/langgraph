"""FastAPI 后端：REST 接口 + 注册登录 + 静态前端托管。"""
from __future__ import annotations

import json
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.responses import HTMLResponse

from . import auth, db, graph, llm, memory, models, registry, router
from .db import DEFAULT_ORG, DEFAULT_USER

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="虚拟组织 Agent MVP", version="0.2.0", lifespan=lifespan)

# Windows 文件名非法字符。地址栏若误粘贴了 Markdown 的 ** 等字符，
# StaticFiles 会直接抛 OSError 变成 500；这里提前拦成友好的 404 引导页。
_BAD_PATH = re.compile(r'[*?"<>|]')


@app.middleware("http")
async def reject_bad_path(request: Request, call_next):
    if _BAD_PATH.search(request.scope.get("path", "")):
        return HTMLResponse(
            "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
            "<title>地址不合法</title>"
            "<body style='font:15px/1.8 -apple-system,Segoe UI,Microsoft YaHei,sans-serif;"
            "background:#f7f8fc;color:#1d1b2e;padding:60px 24px;text-align:center'>"
            "<div style='max-width:520px;margin:auto;background:#fff;border:1px solid #e6e6f0;"
            "border-radius:16px;padding:28px;box-shadow:0 14px 40px rgba(70,60,140,.10)'>"
            "<h2 style='margin:0 0 8px'>这个地址里有多余字符</h2>"
            "<p style='color:#6b6a7d;margin:0 0 18px'>常见原因：复制时把 Markdown 的 "
            "<code>**</code> 或括号里的说明一起带进来了。请只保留网址本身。</p>"
            "<a href='/workbench.html' style='display:inline-block;padding:10px 18px;border-radius:10px;"
            "background:linear-gradient(100deg,#6b4df0,#2f7df6);color:#fff;text-decoration:none'>"
            "打开工作台</a> &nbsp; <a href='/' style='color:#6b4df0'>返回首页</a>"
            "</div></body></html>",
            status_code=404,
        )
    return await call_next(request)


def _task(task_id: str):
    row = db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not row:
        raise HTTPException(status_code=404, detail="任务不存在")
    return row


@app.get("/api/health")
def health():
    """开发排查用；不返回任何密钥内容，前端也不展示这些字段。"""
    return {
        "ok": True,
        "llm_mode": llm.LLM_MODE,
        "llm_configured": llm.model_configured(),
        "llm_last_error": llm.LAST_ERROR,
        "max_retry": graph.MAX_RETRY,
    }


# ---------------------------------------------------------------- 注册登录

@app.get("/api/auth/me")
def auth_me(request: Request):
    return {"account": auth.current_account(request)}


@app.post("/api/auth/register")
def auth_register(payload: models.AuthIn, response: Response):
    try:
        account = auth.register(payload.email, payload.password, payload.display_name)
        token = auth.login(payload.email, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    auth.set_cookie(response, token)
    return {"account": account, "authenticated": True}


@app.post("/api/auth/login")
def auth_login(payload: models.AuthIn, response: Response):
    try:
        token = auth.login(payload.email, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    auth.set_cookie(response, token)
    account = auth.account_by_token(token)
    return {"account": account, "authenticated": True}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    auth.logout(request.cookies.get(auth.COOKIE_NAME, ""))
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return {"ok": True}


# ---------------------------------------------------------------- 只读信息（访客可看）

@app.get("/api/bootstrap")
def bootstrap():
    return {
        "org_id": DEFAULT_ORG,
        "user": db.fetch_one("SELECT * FROM users WHERE id = ?", (DEFAULT_USER,)),
        "positions": registry.get_positions(DEFAULT_ORG),
        "tools": registry.get_tools(DEFAULT_ORG),
        "skills": registry.get_skills(DEFAULT_ORG),
        "builtin_handlers": registry.BUILTIN_HANDLERS,
        "handler_catalog": registry.HANDLER_CATALOG,
    }


@app.get("/api/registry/meta")
def registry_meta():
    """配置页总数据：编制、可勾选技能工具、处理器目录、Skill 规范模板。"""
    return registry.registry_meta(DEFAULT_ORG)


@app.get("/api/positions")
def list_positions():
    return registry.get_positions(DEFAULT_ORG)


@app.get("/api/tools")
def list_tools():
    return registry.get_tools(DEFAULT_ORG, enabled_only=False)


@app.get("/api/skills")
def list_skills():
    return registry.get_skills(DEFAULT_ORG, enabled_only=False)


@app.get("/api/tasks")
def list_tasks():
    return db.fetch_all(
        "SELECT id, title, requirement, status, current_node, retry_count, "
        "reject_reason, created_at FROM tasks WHERE org_id = ? ORDER BY created_at DESC LIMIT 50",
        (DEFAULT_ORG,),
    )


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    return _task(task_id)


@app.get("/api/tasks/{task_id}/steps")
def task_steps(task_id: str):
    _task(task_id)
    rows = db.fetch_all("SELECT * FROM task_steps WHERE task_id = ? ORDER BY seq", (task_id,))
    # 没有 plan/layers 事件的是动态调度之前创建的老任务，按「一步一批」展示
    legacy = not db.fetch_one(
        "SELECT 1 AS x FROM context_events WHERE task_id = ? AND event_type = 'plan/layers' LIMIT 1",
        (task_id,),
    )
    for r in rows:
        try:
            r["depends_on"] = json.loads(r.get("depends_on") or "[]")
        except (TypeError, ValueError):
            r["depends_on"] = []
        r["layer"] = r["seq"] if legacy else int(r.get("layer") or r["seq"])
    return rows


@app.get("/api/tasks/{task_id}/artifacts")
def task_artifacts(task_id: str):
    _task(task_id)
    return db.fetch_all(
        "SELECT * FROM artifacts WHERE task_id = ? ORDER BY version, rowid", (task_id,)
    )


@app.get("/api/tasks/{task_id}/evaluations")
def task_evaluations(task_id: str):
    _task(task_id)
    rows = db.fetch_all("SELECT * FROM evaluations WHERE task_id = ? ORDER BY rowid", (task_id,))
    for r in rows:
        r["findings"] = json.loads(r.get("findings") or "[]")
    return rows


@app.get("/api/tasks/{task_id}/agents")
def task_agents(task_id: str, account: dict = Depends(auth.require_account)):
    """真多 Agent：每岗一次独立执行的轨迹（独立 system / 决策 / 交接）。"""
    runs = db.fetch_all(
        "SELECT id, seq, position_id, position_name, status, system_prompt, "
        "decision_log, iterations, summary, artifact_id, created_at, finished_at "
        "FROM agent_runs WHERE task_id=? ORDER BY seq, created_at", (task_id,))
    for r in runs:
        r["decision_log"] = json.loads(r.get("decision_log") or "[]")
    handoffs = db.fetch_all(
        "SELECT id, from_step, to_step, from_run_id, summary, acceptance, "
        "open_questions, artifact_id, created_at FROM handoffs WHERE task_id=? "
        "ORDER BY from_step, created_at", (task_id,))
    for h in handoffs:
        h["open_questions"] = json.loads(h.get("open_questions") or "[]")
    return {"mode": "multi" if runs else "legacy", "runs": runs, "handoffs": handoffs}


@app.get("/api/tasks/{task_id}/gates")
def task_gates(task_id: str):
    _task(task_id)
    return db.fetch_all("SELECT * FROM gate_checks WHERE task_id = ? ORDER BY rowid", (task_id,))


@app.get("/api/tasks/{task_id}/context")
def task_context(task_id: str):
    _task(task_id)
    return memory.get_events(task_id)


@app.get("/api/tasks/{task_id}/trace")
def task_trace(task_id: str):
    _task(task_id)
    return memory.transitions(task_id)


# ---------------------------------------------------------------- 写操作（需登录）

@app.post("/api/positions")
def create_position(payload: models.PositionIn, account: dict = Depends(auth.require_account)):
    try:
        return registry.create_position(DEFAULT_ORG, payload, account["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/positions/{position_id}")
def update_position(position_id: str, payload: models.PositionIn,
                    account: dict = Depends(auth.require_account)):
    try:
        return registry.update_position(position_id, payload, DEFAULT_ORG)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/positions/{position_id}")
def toggle_position(position_id: str, body: dict,
                    account: dict = Depends(auth.require_account)):
    return registry.set_enabled("positions", position_id, bool(body.get("enabled", True)))


@app.post("/api/tools")
def create_tool(payload: models.ToolIn, account: dict = Depends(auth.require_account)):
    try:
        return registry.register_tool(DEFAULT_ORG, payload, account["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/tools/{tool_id}")
def update_tool(tool_id: str, payload: models.ToolIn,
                account: dict = Depends(auth.require_account)):
    try:
        return registry.update_tool(tool_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tools/test")
def test_tool(payload: models.ToolTestIn, account: dict = Depends(auth.require_account)):
    """自定义工具试运行：只做语法编译检查，不执行业务代码。"""
    try:
        return registry.test_tool(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/tools/{tool_id}")
def toggle_tool(tool_id: str, body: dict, account: dict = Depends(auth.require_account)):
    return registry.set_enabled("tools", tool_id, bool(body.get("enabled", True)))


@app.post("/api/skills")
def create_skill(payload: models.SkillIn, account: dict = Depends(auth.require_account)):
    try:
        return registry.register_skill(DEFAULT_ORG, payload, account["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/skills/{skill_id}")
def update_skill(skill_id: str, payload: models.SkillIn,
                 account: dict = Depends(auth.require_account)):
    try:
        return registry.update_skill(skill_id, payload, DEFAULT_ORG)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/skills/{skill_id}")
def toggle_skill(skill_id: str, body: dict, account: dict = Depends(auth.require_account)):
    return registry.set_enabled("skills", skill_id, bool(body.get("enabled", True)))


@app.get("/api/onboarding/status")
def onboarding_status():
    """只读：新用户引导与空态提示共用，判断是否还有在编岗位。"""
    return registry.onboarding_status(DEFAULT_ORG)


@app.post("/api/onboarding/restore-defaults")
def restore_defaults(account: dict = Depends(auth.require_account)):
    """一键启用示例组织：只恢复预置项，不覆盖用户自建内容。"""
    return registry.restore_defaults(DEFAULT_ORG)


@app.post("/api/tasks")
def create_task(payload: models.TaskIn, account: dict = Depends(auth.require_account)):
    task_id = "task_" + uuid.uuid4().hex[:12]
    generic_mode = not registry.get_positions(DEFAULT_ORG)
    db.execute(
        "INSERT INTO tasks(id, org_id, title, requirement, status, created_by) "
        "VALUES (?, ?, ?, ?, 'running', ?)",
        (task_id, DEFAULT_ORG, payload.title, payload.requirement, account["id"]),
    )
    llm.LAST_ERROR = ""  # 每次任务重新记录，避免读到上一次的残留错误
    notices = []
    if generic_mode:
        memory.append(task_id, "system/notice", "onboarding",
                      "本次没有在编岗位，使用通用模式完成；未做岗位分工与能力挂载。")
        notices.append("【通用模式】当前没有在编岗位，本次由通用 Agent 完成，"
                       "未做岗位分工与能力挂载。配置岗位编制后可获得多岗位协同的交付物。")
    result = graph.run_task(task_id, DEFAULT_ORG, payload.requirement)
    if llm.LAST_ERROR:
        memory.append(task_id, "system/notice", "llm",
                      "真实模型调用失败，本次产出为本地 mock 回退：" + llm.LAST_ERROR[:200])
        notices.append("【降级提示】本次模型调用未成功，以下为本地演示数据，不可作为真实交付物。"
                       "原因：" + llm.LAST_ERROR[:160])
    if notices and result.get("status") == "completed" and result.get("result"):
        db.execute("UPDATE tasks SET result = ? WHERE id = ?",
                   ("\n\n".join(notices) + "\n\n" + result["result"], task_id))
        result = db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    return result


# ---------------------------------------------------------------- 人机澄清接口


def _pending_clarification(task_id: str):
    return db.fetch_one(
        "SELECT * FROM clarification_rounds WHERE task_id=? AND status='pending' "
        "ORDER BY round DESC LIMIT 1", (task_id,))


@app.get("/api/tasks/{task_id}/clarifications")
def get_clarifications(task_id: str, account: dict = Depends(auth.require_account)):
    """拉取当前待答轮次：题目由模型自行定义，这里原样返回给前端渲染。"""
    task = _task(task_id)
    r = _pending_clarification(task_id)
    if not r:
        return {"status": task["status"], "pending": False, "round": None,
                "questions": []}
    items = db.fetch_all(
        "SELECT * FROM clarification_items WHERE round_id=? ORDER BY seq", (r["id"],))
    return {
        "status": task["status"], "pending": True,
        "round": {
            "id": r["id"], "round": r["round"],
            "input_kind": r["input_kind"], "inferred_need": r["inferred_need"],
            "position_name": r["position_name"], "step_seq": r["step_seq"],
            "created_at": r["created_at"], "requirement": task["requirement"],
        },
        "questions": [{
            "id": it["qid"], "question": it["question"], "why": it["why"],
            "type": it["qtype"],
            "options": json.loads(it["options_json"] or "[]"),
            "placeholder": it["placeholder"],
            "slot": json.loads(it["slot_json"] or "[]"),
            "default_answer": it["default_answer"],
            "required": bool(it["required"]), "affects": it["affects"],
        } for it in items],
    }


@app.post("/api/tasks/{task_id}/clarifications")
def answer_clarifications(task_id: str, payload: models.ClarificationAnswerIn,
                          account: dict = Depends(auth.require_account)):
    """提交答案 → 从快照续跑同一轮 → 继续剩余编排，返回最终任务。"""
    task = _task(task_id)
    r = _pending_clarification(task_id)
    if not r:
        return task  # 幂等：已答过，直接返回当前任务，不重复起流程
    if task["status"] != "awaiting_clarification":
        raise HTTPException(status_code=409, detail="任务当前不在待答状态")
    db.execute("UPDATE clarification_rounds SET answered_by=? WHERE id=?",
               (account["id"], r["id"]))
    try:
        return graph.resume_task(task_id, DEFAULT_ORG, payload.answers, skipped=False)
    except Exception as exc:
        reason = f"澄清恢复异常：{type(exc).__name__}: {exc}"
        db.execute("UPDATE tasks SET status='rejected', reject_reason=?, "
                   "updated_at=datetime('now') WHERE id=?", (reason, task_id))
        memory.append(task_id, "node/transition", "error", reason)
        raise HTTPException(status_code=500, detail=reason) from exc


@app.post("/api/tasks/{task_id}/clarifications/skip")
def skip_clarifications(task_id: str,
                        account: dict = Depends(auth.require_account)):
    """不作答，用每题的 default_answer 继续，并在成果里标注默认假设。"""
    task = _task(task_id)
    r = _pending_clarification(task_id)
    if not r:
        return task
    db.execute("UPDATE clarification_rounds SET answered_by=? WHERE id=?",
               (account["id"], r["id"]))
    try:
        return graph.resume_task(task_id, DEFAULT_ORG, [], skipped=True)
    except Exception as exc:
        reason = f"澄清跳过异常：{type(exc).__name__}: {exc}"
        db.execute("UPDATE tasks SET status='rejected', reject_reason=?, "
                   "updated_at=datetime('now') WHERE id=?", (reason, task_id))
        memory.append(task_id, "node/transition", "error", reason)
        raise HTTPException(status_code=500, detail=reason) from exc


@app.post("/api/tasks/{task_id}/accept")
def accept_task(task_id: str, payload: models.DecisionIn,
                account: dict = Depends(auth.require_account)):
    _task(task_id)
    db.execute(
        "UPDATE tasks SET status = 'accepted', updated_at = datetime('now') WHERE id = ?",
        (task_id,),
    )
    memory.append(task_id, "node/transition", account["display_name"],
                  "验收通过：" + (payload.note or "无备注"))
    return _task(task_id)


@app.post("/api/tasks/{task_id}/reject")
def reject_task(task_id: str, payload: models.DecisionIn,
                account: dict = Depends(auth.require_account)):
    _task(task_id)
    db.execute(
        "UPDATE tasks SET status = 'rejected', reject_reason = ?, result = '', "
        "updated_at = datetime('now') WHERE id = ?",
        (payload.note or "驳回", task_id),
    )
    memory.append(task_id, "node/transition", account["display_name"],
                  "驳回：" + (payload.note or "无备注"))
    return _task(task_id)


# ---------------------------------------------------------------- 对话入口意图路由
@app.get("/api/intents")
def list_intents():
    """预设标签体系，供前端下拉与文档核对。"""
    return {
        "schema_version": router.SCHEMA_VERSION,
        "intents": router.intent_catalog(),
        "prompt_format": {"system": "XML 区块", "user": "JSON", "output": "JSON"},
    }


def _history_from_rows(rows: list[dict]) -> list[dict]:
    """把 conversation_messages 行整理成有序历史（user/assistant 交错），供分类器与问答器回灌。"""
    out = []
    for r in rows:
        entry = {"round": r.get("round"), "role": r.get("role"), "text": r.get("content") or ""}
        if r.get("intent"):
            entry["intent"] = r["intent"]
        dj = r.get("decision_json")
        if isinstance(dj, str):
            try:
                dj = json.loads(dj)
            except Exception:
                dj = {}
        if isinstance(dj, dict):
            if dj.get("target_step_ids"):
                entry["target_step_ids"] = dj["target_step_ids"]
            if dj.get("reason"):
                entry["reason"] = dj["reason"]
        out.append(entry)
    # 只回灌最近 20 条，避免提示词随轮次无限膨胀
    return out[-20:]


@app.post("/api/intent/classify")
def classify_intent(payload: models.IntentIn,
                    account: dict = Depends(auth.require_account)):
    """只识别意图、不执行；返回完整结构化报文（system XML / user JSON / 模型原始返回）。"""
    task, steps, history = None, [], []
    if payload.task_id:
        task = _task(payload.task_id)
        steps = db.fetch_all(
            "SELECT * FROM task_steps WHERE task_id = ? ORDER BY seq", (payload.task_id,))
        history = _history_from_rows(db.fetch_all(
            "SELECT * FROM conversation_messages WHERE task_id = ? ORDER BY round, rowid",
            (payload.task_id,)))
    return router.classify(payload.message, task=task, steps=steps,
                           ui_context=payload.ui_context, history=history)


@app.get("/api/conversations/{task_id}/messages")
def conversation_history(task_id: str):
    """同一窗口的历史轮次（append-only）。"""
    _task(task_id)
    return db.fetch_all(
        "SELECT * FROM conversation_messages WHERE task_id = ? ORDER BY round, rowid", (task_id,))


@app.post("/api/conversations/{task_id}/messages")
def conversation_message(task_id: str, payload: models.ConversationMessageIn,
                         account: dict = Depends(auth.require_account)):
    """第二轮入口：先识别意图再分发。qa 真实回答；其余明确标注未执行，不假装改了成果。"""
    task = _task(task_id)
    steps = db.fetch_all(
        "SELECT * FROM task_steps WHERE task_id = ? ORDER BY seq", (task_id,))
    # 本窗口前几轮（在插入本轮之前取，确保不包含当前输入），用于多轮指代解析
    prior = _history_from_rows(db.fetch_all(
        "SELECT * FROM conversation_messages WHERE task_id = ? ORDER BY round, rowid",
        (task_id,)))
    decision = router.classify(payload.message, task=task, steps=steps,
                               ui_context=payload.ui_context, history=prior)

    # 界面下拉可覆盖模型判断（UI 上下文优先于语义猜测）
    override = (payload.intent_override or "").strip().lower()
    decision["overridden"] = False
    if override in router.ALLOWED and override != decision["intent"]:
        decision.update({
            "intent": override,
            "intent_label": router.LABEL[override],
            "action": router.ACTION[override],
            "overridden": True,
            "reason": f"人工改为「{router.LABEL[override]}」：" + decision["reason"],
        })
        if override != "revise":
            decision["target_step_ids"] = []

    # 目标步骤也允许人工指定（只接受本任务里真实存在的 seq）
    valid_seqs = {int(s["seq"]) for s in steps}
    if payload.target_step_ids_override:
        picked = [s for s in payload.target_step_ids_override if s in valid_seqs]
        if picked:
            decision["target_step_ids"] = picked
            decision["overridden"] = True
            decision["reason"] += f"；目标步骤人工指定为 {picked}"
        else:
            decision["fallback_reasons"].append("人工指定的步骤不存在，已忽略")

    round_no = db.fetch_one(
        "SELECT COALESCE(MAX(round), 0) + 1 AS r FROM conversation_messages WHERE task_id = ?",
        (task_id,))["r"]
    msg_id = "msg_" + uuid.uuid4().hex[:10]
    slim = {k: v for k, v in decision.items() if k != "envelope"}
    db.execute(
        "INSERT INTO conversation_messages(id, task_id, round, role, content, intent, decision_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (msg_id, task_id, round_no, "user", payload.message, decision["intent"],
         json.dumps(slim, ensure_ascii=False)),
    )

    out = {
        "schema_version": router.SCHEMA_VERSION,
        "task_id": task_id, "round": round_no, "message_id": msg_id,
        "decision": decision, "status": "pending", "reply": None,
    }
    if decision["intent"] == "qa":
        ans = router.answer(payload.message, str(task.get("result") or "")[:4000],
                            history=prior)
        db.execute(
            "INSERT INTO conversation_messages(id, task_id, round, role, content, intent, decision_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("msg_" + uuid.uuid4().hex[:10], task_id, round_no, "assistant",
             ans["answer"], "qa", json.dumps({"cited": ans["cited"]}, ensure_ascii=False)),
        )
        out.update(status="answered",
                   reply={"answer": ans["answer"], "cited": ans["cited"]},
                   answer_envelope=ans["envelope"], answer_raw=ans["raw_model_output"])
    elif decision["intent"] in ("revise", "extend"):
        out.update(status="not_executed",
                   hint="本次只完成意图识别；局部修订 / 范围扩展的执行流程尚未接入，未改动任何成果。")
    else:
        out.update(status="redirect",
                   hint="识别为全新任务，请调用 POST /api/tasks 新建任务；已签字成果不会被改动。")
    return out


# 静态前端必须放在所有 API 路由之后
app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="static")
