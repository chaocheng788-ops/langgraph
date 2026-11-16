"""真多 Agent 运行时：每个岗位是一个独立 Agent。

与 legacy generator 的区别（不是提示词换个名字，而是四个真实独立性）：
1. 独立 system：由岗位编制（职责 / 交付物 / 验收标准 / 边界）+ 技能指令生成，
   不是所有岗位共用一份 generate 提示词；
2. 独立 state / memory：每次执行落 agent_runs，messages_json 保存该 Agent 自己的
   会话上下文，decision_log 逐轮留痕；
3. 独立决策循环：think → tool → observe → done，由 Agent 自己决定何时收口，
   tool_choice=auto 且末轮才撤工具，不靠外部按批调度；
4. 结构化 handoff：产出后写 handoffs（summary / acceptance / open_questions），
   下游只依赖上游的 handoff，不是从共享 state 里读裸文本。

编排层（graph.py）只做 supervisor 派发与终态判定，不替 Agent 决定怎么干活。
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import db, llm, memory, registry, tools_runtime


def _uid(prefix: str) -> str:
    return prefix + "_" + __import__("uuid").uuid4().hex[:12]


def build_agent_system(position: dict, step: dict, requirement: str) -> str:
    """按岗位编制生成该 Agent 独有的 system 提示词。"""
    name = position.get("name") or "通用岗位"
    resp = position.get("responsibility") or ""
    deliver = position.get("deliverable") or ""
    boundary = position.get("boundary") or ""
    criteria = position.get("acceptance_criteria") or []
    if isinstance(criteria, str):
        try:
            criteria = json.loads(criteria)
        except (TypeError, ValueError):
            criteria = [criteria]

    parts = [
        f"你是「{name}」，虚拟产品研发团队中的独立岗位 Agent。",
        "你只对自己的交付物负责，不替其他岗位写成果，也不接受 supervisor 替你决定怎么做。",
        f"【你的职责】{resp or '按本步骤要求完成岗位职责范围内的交付'}",
        f"【你的交付物】{deliver or step.get('title', '')}",
        "【你的验收标准】" + ("；".join(str(c) for c in criteria) if criteria else "成果具体、可追溯、无占位符"),
        f"【你的边界】{boundary or '不做职责外的决策'}",
        "【全局需求】" + str(requirement),
        "【本步骤】" + str(step.get("title") or ""),
        "【你的指令】" + str(step.get("instruction") or ""),
        "【决策循环】你自主决定何时收口：① 先看上游 handoff（只依赖你显式收到的内容，"
        "不要假设同批其他 Agent 在做什么）；② 需要落盘/校验时调用你挂载的 tool_* 工具，"
        "把真实内容作为参数提交；③ 工具返回 ok=false 时按 error 修正后重提；"
        "④ 信息不足以产出合格交付、且会影响你的验收标准时，调用 ask_human_story "
        "向人类提问（题目由你定义）；⑤ 认为交付达标后只返回 JSON："
        "{\"content\":\"...\",\"handoff\":{\"summary\":\"...\",\"acceptance\":\"...\","
        "\"open_questions\":[\"...\"]}}。",
        "【内容要求】方案 / 设计 / 代码 / 用例是本次创造的方案，不是编造的既定事实，必须具体"
        "（真实字段名、接口路径、组件名、token 取值）；源码每文件 50 行内、最多 3 个文件；"
        "成果正文 1500 字内；不得出现 TODO / TBD / XXX / 待填写等占位符；"
        "不得编造真实世界的业务事实。",
        "【成果结构】content 必须包含 ① 交付内容（引用工具返回的真实编号与文件）② 结论 "
        "③ 风险 ④ 建议 ⑤ 来源与依据（至少两处「来源」字样）。",
        "【交接】handoff.summary 写下游需要知道的结论，acceptance 写你自检的结果，"
        "open_questions 写尚未确认、需要下游或人类跟进的项；没有就写空数组。",
    ]

    skills = step.get("skills") or []
    if skills:
        blocks = []
        for s in skills:
            if not isinstance(s, dict):
                continue
            spec = s.get("spec") if isinstance(s.get("spec"), dict) else {}
            ins = str(spec.get("instructions") or s.get("prompt_template") or "").strip()
            if ins:
                blocks.append(f"### 技能《{s.get('name', '')}》执行指令\n{ins}")
        if blocks:
            parts.append("【你的技能方法书】\n" + "\n\n".join(blocks))

    tools = step.get("tools") or []
    if tools:
        parts.append("【你可用的工具】" + "、".join(
            f"{t.get('name', '')}（{t.get('handler_ref', '')}）" for t in tools
            if isinstance(t, dict)))

    return "\n".join(parts)


def _handoff_payload(content: str, result: dict, step: dict) -> dict:
    """从 Agent 收口 JSON 里抽 handoff；没给就如实标注缺失，不替 Agent 编。"""
    h = result.get("handoff") if isinstance(result.get("handoff"), dict) else {}
    return {
        "summary": str(h.get("summary") or "").strip(),
        "acceptance": str(h.get("acceptance") or "").strip(),
        "open_questions": [str(x) for x in (h.get("open_questions") or [])
                           if str(x).strip()],
    }


def _write_run(task_id: str, step: dict, system: str, status: str = "running") -> str:
    rid = _uid("agentrun")
    db.execute(
        "INSERT INTO agent_runs(id, task_id, step_id, seq, position_id, position_name, "
        "status, system_prompt) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, task_id, step.get("id") or "", step.get("seq") or 0,
         step.get("position_id") or "", step.get("position_name") or "",
         status, system),
    )
    return rid


def _save_run(run_id: str, *, messages: list, decisions: list, iterations: int,
              status: str, artifact_id: str = "", summary: str = "") -> None:
    db.execute(
        "UPDATE agent_runs SET messages_json=?, decision_log=?, iterations=?, status=?, "
        "artifact_id=?, summary=?, finished_at=datetime('now') WHERE id=?",
        (json.dumps(messages, ensure_ascii=False),
         json.dumps(decisions, ensure_ascii=False), int(iterations), status,
         artifact_id, summary, run_id),
    )


def write_handoff(task_id: str, run_id: str, step: dict, artifact_id: str,
                  handoff: dict, to_step: int | None = None) -> str:
    """落一条结构化交接；下游 Agent 只拿到这个，不读共享裸文本。"""
    hid = _uid("handoff")
    db.execute(
        "INSERT INTO handoffs(id, task_id, from_run_id, from_step, to_step, artifact_id, "
        "summary, acceptance, open_questions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (hid, task_id, run_id, step.get("seq") or 0, to_step, artifact_id,
         handoff.get("summary") or "", handoff.get("acceptance") or "",
         json.dumps(handoff.get("open_questions") or [], ensure_ascii=False)),
    )
    memory.append(task_id, "agent/handoff", step.get("position_name") or "agent",
                  json.dumps({"from_step": step.get("seq"),
                              "summary": handoff.get("summary"),
                              "open_questions": handoff.get("open_questions")},
                             ensure_ascii=False))
    return hid


def upstream_handoffs(task_id: str, step: dict, version: int = 1) -> list:
    """只取 depends_on 指向的上游 handoff（结构化），不是 artifacts 全文。"""
    deps = step.get("depends_on") or []
    if not deps:
        return []
    ph = ",".join("?" * len(deps))
    rows = db.fetch_all(
        "SELECT h.*, s.title AS from_title, p.name AS from_name "
        "FROM handoffs h LEFT JOIN task_steps s ON s.seq=h.from_step AND s.task_id=h.task_id "
        "LEFT JOIN agent_runs ar ON ar.id=h.from_run_id "
        "LEFT JOIN positions p ON p.id=ar.position_id "
        f"WHERE h.task_id=? AND h.from_step IN ({ph}) ORDER BY h.from_step",
        [task_id] + list(deps),
    )
    return [{
        "from_step": r["from_step"],
        "from_agent": r["from_name"] or "—",
        "title": r["from_title"] or "",
        "summary": r["summary"],
        "acceptance": r["acceptance"],
        "open_questions": json.loads(r["open_questions"] or "[]"),
    } for r in rows]


def run_agent(task_id: str, step: dict, state: dict, *, resume: dict | None = None) -> dict:
    """跑完一个 Agent 的独立决策循环。

    返回 dict：
    - 正常：{"status":"completed","content":...,"handoff":...,"run_id":...,"trace":...}
    - 挂起：{"status":"awaiting_clarification","_clarification":...,"_agent_ctx":...}
    - 失败：{"status":"failed","error":...,"run_id":...}
    """
    t0 = time.time()
    pos = registry.get_position(step.get("position_id")) if step.get("position_id") else None
    pos_row = pos or {"name": step.get("position_name") or "通用岗位",
                      "responsibility": "", "deliverable": step.get("title", ""),
                      "acceptance_criteria": [], "boundary": ""}
    system = build_agent_system(pos_row, step, state.get("requirement") or "")

    handoffs = upstream_handoffs(task_id, step)
    enriched = dict(step)
    enriched["position_name"] = pos_row.get("name") or "通用岗位"
    # 权限边界：只挂本岗位的工具与技能
    if pos:
        skill_rows = [s for s in registry.get_skills(state["org_id"])
                      if s["id"] in pos.get("skill_ids", [])]
        tool_rows = [t for t in registry.get_tools(state["org_id"])
                     if t["id"] in pos.get("tool_ids", [])]
        enriched["skills"] = [
            {"id": s["id"], "name": s["name"], "description": s.get("description", ""),
             "spec": s.get("spec", {}), "allowed_tools": s.get("tool_ids", []),
             "prompt_template": s.get("prompt_template", "")}
            for s in skill_rows]
        enriched["tools"] = [
            {"id": t["id"], "name": t["name"], "description": t.get("description", ""),
             "handler_type": t.get("handler_type", "builtin"),
             "handler_ref": t.get("handler_ref", ""),
             "schema": t.get("schema_json", {}), "config": t.get("config", {})}
            for t in tool_rows]
    else:
        enriched["skills"], enriched["tools"] = [], []

    run_id = _write_run(task_id, {**step, "position_name": enriched["position_name"]}, system)

    if resume:
        messages = list(resume.get("messages") or [])
        tool_message = resume.get("tool_message")
        if tool_message is None:
            _save_run(run_id, messages=[], decisions=[], iterations=0,
                      status="failed", summary="恢复缺少答案回执")
            return {"status": "failed", "error": "恢复缺少答案回执", "run_id": run_id}
        specs = [s for s in tools_runtime.build_specs(enriched)
                 if "ask_story" not in s["function"]["name"]]
        dispatcher = lambda n, a, attempt=1: tools_runtime.dispatch(
            n, a, enriched, task_id=task_id, attempt=attempt)
        result = llm.resume_generate(
            messages, tool_message, tools=specs, dispatcher=dispatcher, step=enriched)
        decisions = [{"round": "resume", "tool_calls": [
            {"name": e["name"], "ok": (e.get("result") or {}).get("ok")}
            for e in result.get("_tool_trace") or []]}]
        iterations = 1
    else:
        payload = {
            "task_id": task_id,
            "agent": {"id": run_id, "name": enriched["position_name"],
                      "seq": step.get("seq"), "layer": step.get("layer")},
            "step": {k: step.get(k) for k in
                     ("id", "seq", "title", "instruction", "layer", "depends_on")},
            "requirement": state.get("requirement") or "",
            "upstream_handoffs": handoffs,
            "feedback": state.get("feedback") or "",
        }
        specs = tools_runtime.build_specs(enriched)
        attempts = {"n": 0}

        def dispatcher(name, args, attempt=1):
            if "ask_story" in name:
                attempts["n"] += 1
                attempt = attempts["n"]
            return tools_runtime.dispatch(name, args, enriched,
                                         task_id=task_id, attempt=attempt)

        result = llm.complete(
            "generate", payload=payload, step=enriched,
            tools=specs, dispatcher=dispatcher, system_override=system)
        decisions = [{"round": e["round"], "name": e["name"],
                      "arguments": e["arguments"], "result": e["result"]}
                     for e in result.get("_tool_trace") or []]
        iterations = len({e["round"] for e in result.get("_tool_trace") or []}) or 1

    # 自主澄清：Agent 自己决定提问 → 挂起，消息快照属于这个 Agent
    if result.get("_clarification"):
        ctx = {
            "run_id": run_id,
            "messages": result.get("_messages_snapshot") or [],
            "resume_step": result.get("_resume_step") or enriched,
            "tool_call_id": result["_clarification"].get("tool_call_id") or "",
            "state": state,
            "trace": result.get("_tool_trace") or [],
            "system_prompt": system,
            "agent_mode": True,
        }
        _save_run(run_id, messages=ctx["messages"], decisions=decisions,
                  iterations=iterations, status="awaiting_clarification")
        return {"status": "awaiting_clarification",
                "_clarification": result["_clarification"],
                "_agent_ctx": ctx, "run_id": run_id}

    if result.get("_fallback") or result.get("_resume_failed"):
        _save_run(run_id, messages=[], decisions=decisions, iterations=iterations,
                  status="failed", summary="模型调用失败或恢复失败")
        return {"status": "failed", "error": "模型降级 / 恢复失败", "run_id": run_id}

    content = str(result.get("content") or "").strip()
    if not content:
        _save_run(run_id, messages=[], decisions=decisions, iterations=iterations,
                  status="failed", summary="Agent 未产出内容")
        return {"status": "failed", "error": "Agent 未产出内容", "run_id": run_id}

    handoff = _handoff_payload(content, result, step)
    # mock / 纯文本返回没有 JSON handoff：如实标注「未结构化交接」，不替 Agent 编造
    if not handoff.get("acceptance"):
        handoff["acceptance"] = "Agent 未返回结构化 handoff（mock 或纯文本模式）"
    _save_run(run_id, messages=[], decisions=decisions, iterations=iterations,
              status="completed", summary=handoff.get("summary") or "")
    memory.append(task_id, "agent/decision", enriched["position_name"],
                  json.dumps({"run_id": run_id, "iterations": iterations,
                              "decisions": decisions}, ensure_ascii=False))
    memory.append(task_id, "assistant/message", enriched["position_name"], content)
    return {"status": "completed", "content": content, "handoff": handoff,
            "run_id": run_id, "trace": result.get("_tool_trace") or [],
            "iterations": iterations, "elapsed": round(time.time() - t0, 2)}
