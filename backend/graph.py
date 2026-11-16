"""LangGraph 三段式编排 + 动态调度 + 质量守卫。

规划 Agent（写「谁等谁」）→ 拓扑分层 → 生成 Agent（同批并行 / 跨批串行）
→ 评估 Agent → 质量守卫 → 输出 / 驳回（不合格整份重做）

遵循 harness 工程方法：
1. 工具 / 技能从注册表动态加载（含用户端注册的）；
2. 短期记忆 = checkpointer 图状态 + append-only 上下文事件；
3. 任务编排 = 显式图，节点与条件边完全可见、可回放；
4. 动态调度 = 依赖关系写在数据里，编排代码只做确定性的拓扑分层。
"""
from __future__ import annotations

import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, TypedDict
import operator

from langgraph.graph import StateGraph, START, END

try:
    from langgraph.checkpoint.memory import InMemorySaver
except ImportError:  # 兼容 0.x 命名
    from langgraph.checkpoint.memory import MemorySaver as InMemorySaver

from . import agents, db, guards, llm, memory, registry, tools_runtime

AGENT_MODE = os.getenv("AGENT_MODE", "legacy").strip().lower()
MAX_RETRY = int(os.getenv("MAX_RETRY", "1"))
# 同一批最多同时开工的岗位数（安全上限，避免一次发起过多模型请求）
MAX_PARALLEL = max(1, min(6, int(os.getenv("MAX_PARALLEL", "3"))))
UPSTREAM_CHARS = 800  # 单份上游产出注入上下文的字符上限（控制提示词体积，降低超时概率）
MAX_CLARIFICATION_ROUNDS = max(1, int(os.getenv("MAX_CLARIFICATION_ROUNDS", "2")))

# 恢复阶段禁止再次挂起：续跑时把 ask_human_story 从可用 functions 里过滤掉
RESUME_NO_CLARIFY = False


class ClarificationRequired(Exception):
    """生成 Agent 自主调用澄清工具 → 运行时停机，等待人类作答。

    payload 携带 messages 快照、模型定义的问题、step 与当前 state，
    由 generator_node 落库后继续抛给 run_task；不是失败，也不是质量驳回。
    """

    def __init__(self, payload: dict):
        self.payload = payload
        super().__init__("需要人类澄清")


class OrgState(TypedDict):
    task_id: str
    org_id: str
    requirement: str
    plan: list            # 扁平步骤，含 seq / depends_on / layer / id
    layers: list          # [[step, ...], ...]：同批并行，跨批串行
    layer_index: int      # 当前执行到第几批
    step_index: int       # 已完成步骤数（兼容字段）
    artifacts: Annotated[list, operator.add]
    evaluation: dict
    gate: dict
    retry_count: int
    status: str
    reject_reason: str
    result: str
    feedback: str
    # 真多 Agent 模式：supervisor 派发用的运行态
    done_steps: list          # 已完成 step 的 seq
    pending_step: dict        # supervisor 当前派给某个 Agent 的 step
    agent_runs: list          # 本轮已完成的 agent run id
    handoffs: list            # 本轮 handoff id
    mode: str                 # legacy | multi
    log: Annotated[list, operator.add]


def _uid(prefix: str) -> str:
    return prefix + "_" + uuid.uuid4().hex[:12]


def _touch(task_id: str, node: str) -> None:
    db.execute(
        "UPDATE tasks SET current_node = ?, updated_at = datetime('now') WHERE id = ?",
        (node, task_id),
    )
    memory.append(task_id, "node/transition", node, f"进入节点 {node}")


def _current_content(task_id: str) -> str:
    rows = db.fetch_all(
        "SELECT content FROM artifacts WHERE task_id = ? "
        "AND version = (SELECT MAX(version) FROM artifacts WHERE task_id = ?) "
        "ORDER BY rowid",
        (task_id, task_id),
    )
    return "\n".join(r["content"] for r in rows)


def _criteria(org_id: str):
    result = []
    for p in registry.get_positions(org_id):
        result.extend(p.get("acceptance_criteria") or [])
    return result


def _review_content(task_id: str, per_step: int = 420) -> str:
    """给评估 Agent 的结构化摘要，不做全文逐字审计。

    全文交给质量守卫（规则）与人工验收；评估只看每岗产出的开头与规模，
    避免同一模型拿 2 万字自己做跨步骤编号审计而过度驳回。
    """
    rows = db.fetch_all(
        "SELECT s.seq, s.title, a.content FROM artifacts a "
        "JOIN task_steps s ON s.id = a.step_id "
        "WHERE a.task_id = ? AND a.version = "
        "(SELECT MAX(version) FROM artifacts WHERE task_id = ?) ORDER BY s.seq",
        (task_id, task_id),
    )
    if not rows:  # 老任务没有 step_id 关联时退回成果前缀
        return _current_content(task_id)[:3000] or "（无产出）"
    parts = [f"本次共 {len(rows)} 份岗位产出，以下为各岗摘要（非全文）："]
    for r in rows:
        text = r["content"] or ""
        parts.append(f"--- 步骤 {r['seq']} · {r['title']}（{len(text)} 字）---\n{text[:per_step]}")
    return "\n".join(parts)


# ---------------------------------------------------------------- 动态调度

def _normalize_steps(raw_steps) -> tuple[list, bool]:
    """把模型返回的步骤规范化：seq 强制连续、依赖映射到新 seq。

    返回 (steps, invalid)。任何一处依赖信息缺失或非法，invalid=True，
    由 _build_layers 退回全串行——宁可慢，不许擅自并行。
    """
    steps, invalid = [], False
    for idx, raw in enumerate(raw_steps or [], start=1):
        if not isinstance(raw, dict):
            invalid = True
            continue
        try:
            old_seq = int(raw.get("seq", idx))
        except (TypeError, ValueError):
            old_seq = idx
        deps_raw = raw.get("depends_on", None)
        if deps_raw is None:
            deps, invalid = None, True
        elif isinstance(deps_raw, list):
            deps = []
            for d in deps_raw:
                try:
                    deps.append(int(d))
                except (TypeError, ValueError):
                    invalid = True
        else:
            deps, invalid = None, True
        steps.append({
            "id": _uid("step"),
            "seq": idx,
            "_old_seq": old_seq,
            "position_id": raw.get("position_id"),
            "title": str(raw.get("title") or f"步骤 {idx}"),
            "instruction": str(raw.get("instruction", "")),
            "depends_on": deps,
        })
    mapping = {s["_old_seq"]: s["seq"] for s in steps}
    for s in steps:
        if s["depends_on"] is None:
            continue
        mapped = []
        for d in s["depends_on"]:
            if d in mapping and mapping[d] != s["seq"]:
                mapped.append(mapping[d])
            else:
                invalid = True  # 指向不存在的步骤 / 自依赖
        s["depends_on"] = sorted(set(mapped))
        s.pop("_old_seq", None)
    return steps, invalid


def _serial_layers(steps: list) -> list:
    """兜底：一个步骤一批，并把依赖改写成链式。"""
    out = []
    for i, s in enumerate(steps):
        s["depends_on"] = [s["seq"] - 1] if i > 0 else []
        s["layer"] = i + 1
        out.append([s])
    return out


def _build_layers(steps: list, invalid: bool) -> tuple[list, str]:
    """拓扑分层：依赖已满足的进同一批，批内并行、批间串行。"""
    if not steps:
        return [], "规划为空，无可执行步骤"
    if invalid:
        return _serial_layers(steps), "依赖信息缺失或不合法 → 退回全串行"

    seqs = {s["seq"] for s in steps}
    for s in steps:
        for d in s["depends_on"]:
            if d not in seqs or d >= s["seq"]:
                # 只允许依赖更早的步骤，天然杜绝环
                return _serial_layers(steps), "依赖指向不存在或更晚的步骤 → 退回全串行"

    done, remaining, layers = set(), list(steps), []
    while remaining:
        ready = [s for s in remaining if all(d in done for d in s["depends_on"])]
        if not ready:
            return _serial_layers(steps), "依赖成环 → 退回全串行"
        for i in range(0, len(ready), MAX_PARALLEL):
            layers.append(ready[i:i + MAX_PARALLEL])
        done |= {s["seq"] for s in ready}
        remaining = [s for s in remaining if s["seq"] not in done]

    for i, layer in enumerate(layers, start=1):
        for s in layer:
            s["layer"] = i
    desc = " / ".join(
        f"第{i}批 {len(l)} 岗{'（并行）' if len(l) > 1 else '（单独）'}"
        for i, l in enumerate(layers, start=1)
    )
    return layers, f"动态调度：{len(steps)} 个步骤分 {len(layers)} 批 → {desc}"


def _enrich_step(step: dict, org_id: str):
    """按岗位编制从注册表挂载本步可用的技能与工具。"""
    enriched = dict(step)
    tool_names, skill_names = [], []
    pos = registry.get_position(step.get("position_id")) if step.get("position_id") else None
    if pos:
        skill_rows = [s for s in registry.get_skills(org_id)
                      if s["id"] in pos.get("skill_ids", [])]
        tool_rows = [t for t in registry.get_tools(org_id)
                     if t["id"] in pos.get("tool_ids", [])]
        skill_names = [s["name"] for s in skill_rows]
        tool_names = [t["name"] for t in tool_rows]
        enriched["skills"] = [
            {"id": s["id"], "name": s["name"], "description": s.get("description", ""),
             "spec": s.get("spec", {}), "allowed_tools": s.get("tool_ids", []),
             "prompt_template": s.get("prompt_template", "")}
            for s in skill_rows
        ]
        enriched["tools"] = [
            {"id": t["id"], "name": t["name"],
             "description": t.get("description", ""),
             "handler_type": t.get("handler_type", "builtin"),
             "handler_ref": t.get("handler_ref", ""),
             "schema": t.get("schema_json", {}), "config": t.get("config", {})}
            for t in tool_rows
        ]
        enriched["position_name"] = pos.get("name", "")
        enriched["acceptance_criteria"] = pos.get("acceptance_criteria", [])
        enriched["boundary"] = pos.get("boundary", "")
        enriched["capability_summary"] = (
            "技能：" + ("、".join(skill_names) or "无") +
            "；工具：" + ("、".join(
                f"{t['name']}（{t.get('handler_ref', '')}）"
                for t in tool_rows) or "无") +
            "。工具会把提交的内容编号、校验并真实写入工作区文件，返回的文件清单与编号必须引用到成果里。"
        )
    return enriched, tool_names, skill_names


def _upstream_blocks(task_id: str, step: dict, version: int) -> list:
    """只取 depends_on 指向的上游产出；同批分支互不可见。"""
    deps = step.get("depends_on") or []
    if not deps:
        return ["本步骤不等待任何岗位；同一批的其他岗位产出不可见，不得假设其内容。"]
    ph = ",".join("?" * len(deps))
    rows = db.fetch_all(
        "SELECT s.seq, s.title, a.content FROM artifacts a "
        "JOIN task_steps s ON s.id = a.step_id "
        f"WHERE a.task_id = ? AND a.version = ? AND s.seq IN ({ph}) ORDER BY s.seq",
        [task_id, version] + list(deps),
    )
    if not rows:
        return [f"依赖步骤 {deps} 的产出尚未就绪，不得臆造其内容。"]
    return [
        f"步骤 {r['seq']} · {r['title']}\n{r['content'][:UPSTREAM_CHARS]}"
        for r in rows
    ]


# ---------------------------------------------------------------- 人机澄清


def _persist_clarification(task_id: str, payload: dict, state: dict) -> str:
    """主线程落库：把模型定义的问题、messages 快照与当前 state 存成一轮待答记录。

    线程池只做模型调用与文件 IO，SQLite 写统一在这里执行（与原有屏障设计一致）。
    """
    cl = payload.get("clarification") or {}
    step = payload.get("step") or {}
    prior = db.fetch_one(
        "SELECT COALESCE(MAX(round), 0) n FROM clarification_rounds WHERE task_id=?",
        (task_id,))
    round_no = (prior["n"] if prior else 0) + 1
    rid = _uid("clar")
    ctx = {
        "messages": payload.get("messages") or [],
        "resume_step": payload.get("resume_step") or {},
        "tool_call_id": cl.get("tool_call_id") or "",
        "state": state,
        "trace": payload.get("trace") or [],
        "step_id": step.get("id") or "",
        "agent_ctx": payload.get("agent_ctx") or None,  # multi：回到发起澄清的那个 Agent
    }
    agent_ctx = payload.get("agent_ctx") or {}
    agent_run_id = agent_ctx.get("run_id") or ""
    db.execute(
        "INSERT INTO clarification_rounds(id, task_id, round, status, input_kind, "
        "inferred_need, step_id, step_seq, position_name, tool_call_id, context_json, agent_run_id) "
        "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, task_id, round_no, cl.get("input_kind") or "",
         cl.get("inferred_need") or "", step.get("id") or "", step.get("seq") or 0,
         cl.get("position_name") or "", cl.get("tool_call_id") or "",
         json.dumps(ctx, ensure_ascii=False), agent_run_id or None),
    )
    for i, q in enumerate(cl.get("questions") or [], 1):
        db.execute(
            "INSERT INTO clarification_items(id, round_id, seq, qid, question, why, qtype, "
            "options_json, placeholder, slot_json, default_answer, required, affects) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_uid("qi"), rid, i, q.get("id") or f"Q{i}", q.get("question") or "",
             q.get("why") or "", q.get("type") or "text",
             json.dumps(q.get("options") or [], ensure_ascii=False),
             q.get("placeholder") or "",
             json.dumps(q.get("slot") or [], ensure_ascii=False),
             q.get("default_answer") or "", 1 if q.get("required", True) else 0,
             q.get("affects") or ""),
        )
    for ev in payload.get("trace") or []:
        memory.append(task_id, "tool/call", "generator",
                      f"第 {ev['round']} 轮 · {ev['name']}("
                      + json.dumps(ev["arguments"], ensure_ascii=False) + ")")
        memory.append(task_id, "tool/result", "generator",
                      f"{ev['name']} → " + tools_runtime.brief(ev["result"]))
    memory.append(task_id, "clarification/request",
                  cl.get("position_name") or "generator",
                  json.dumps({"round": round_no, "input_kind": cl.get("input_kind"),
                              "questions": [q.get("question") for q in cl.get("questions") or []],
                              "slots_covered": cl.get("slots_covered"),
                              "missing_slots": cl.get("missing_slots")}, ensure_ascii=False))
    db.execute(
        "UPDATE tasks SET status='awaiting_clarification', clarification_rounds=?, "
        "current_node='generator', reject_reason='', updated_at=datetime('now') WHERE id=?",
        (round_no, task_id))
    return rid


# ---------------------------------------------------------------- 节点

def planner_node(state: OrgState):
    task_id = state["task_id"]
    positions = registry.get_positions(state["org_id"])
    result = llm.complete(
        "plan",
        requirement=state["requirement"],
        positions=positions,
        context=memory.snapshot(task_id),
    )
    steps, invalid = _normalize_steps(result.get("steps") or [])
    layers, note = _build_layers(steps, invalid)
    for s in steps:
        db.execute(
            "INSERT INTO task_steps(id, task_id, seq, position_id, title, instruction, "
            "depends_on, layer, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (s["id"], task_id, s["seq"], s["position_id"], s["title"], s["instruction"],
             json.dumps(s["depends_on"], ensure_ascii=False), s["layer"], "pending"),
        )
        memory.append(
            task_id, "plan/step", "planner",
            f"步骤 {s['seq']}（第 {s['layer']} 批）: {s['title']}｜等待 "
            f"{s['depends_on'] if s['depends_on'] else '无需等待'}",
        )
    memory.append(task_id, "plan/layers", "planner", note)
    memory.append(task_id, "assistant/message", "planner",
                  json.dumps({"steps": steps, "schedule": note}, ensure_ascii=False))
    _touch(task_id, "planner")
    return {"plan": steps, "layers": layers, "layer_index": 0, "step_index": 0,
            "log": [f"规划 Agent：{note}"]}


def generator_node(state: OrgState):
    """一次执行一整批：层内并发调用模型，屏障等齐后统一落库。"""
    task_id, org_id = state["task_id"], state["org_id"]
    layers = state.get("layers") or []
    li = state.get("layer_index", 0)
    layer = layers[li] if li < len(layers) else []
    version = state.get("retry_count", 0) + 1
    if not layer:
        return {"layer_index": li + 1, "log": ["生成 Agent：空批次跳过"]}

    def work(step: dict):
        try:
            enriched, tool_names, skill_names = _enrich_step(step, org_id)
            upstream = _upstream_blocks(task_id, step, version)
            enriched["upstream_results"] = upstream
            context = (
                f"[老板需求] {state['requirement']}\n"
                f"[本步骤] 步骤 {step['seq']} · {step['title']}（第 {step.get('layer', 1)} 批）\n"
                f"[依赖] {step.get('depends_on') or []}"
            )
            tool_specs = tools_runtime.build_specs(enriched)
            if RESUME_NO_CLARIFY:
                tool_specs = [s for s in tool_specs
                              if "ask_story" not in s["function"]["name"]]
            attempts = {"n": 0}

            def dispatcher(name, args, attempt=1):
                if "ask_story" in name:
                    attempts["n"] += 1
                    attempt = attempts["n"]
                return tools_runtime.dispatch(name, args, enriched,
                                             task_id=task_id, attempt=attempt)

            result = llm.complete(
                "generate",
                requirement=state["requirement"],
                step=enriched,
                context=context,
                feedback=state.get("feedback", ""),
                criteria=_criteria(org_id),
                seq=step["seq"],
                tools=tool_specs,
                dispatcher=dispatcher,
            )
            if result.get("_clarification"):
                raise ClarificationRequired({
                    "clarification": result["_clarification"],
                    "messages": result.get("_messages_snapshot") or [],
                    "resume_step": result.get("_resume_step") or {},
                    "trace": result.get("_tool_trace") or [],
                    "step": step,
                })
            trace = result.pop("_tool_trace", [])
            flags = []
            if result.pop("_recovered", False):
                flags.append("recovered")
            if result.pop("_fallback", False):
                flags.append("fallback")
            content = str(result.get("content", ""))
            if "fallback" in flags:
                content = ("【降级提示】本次模型调用失败，以下为本地演示数据，"
                           "不可作为真实交付物。\n\n" + content)
            return step, tool_names, skill_names, content, "", trace, flags
        except ClarificationRequired:
            raise  # 放行挂起信号，绝不能被转成「【执行失败】」
        except Exception as exc:  # 单岗失败不中断屏障，落一条显式失败标记
            return step, [], [], "", f"{type(exc).__name__}: {exc}", [], []

    # 线程池只做模型调用（网络 IO），不碰 SQLite；落库统一在主线程顺序执行
    try:
        with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(layer))) as pool:
            outcomes = list(pool.map(work, layer))
    except ClarificationRequired as cr:
        # 整批不落库、不写失败标记、不进评估/守卫；停机等待人类作答
        _persist_clarification(task_id, cr.payload, state)
        raise

    new_artifacts = []
    for step, tool_names, skill_names, content, err, trace, flags in outcomes:
        if err:
            content = (
                f"## {step['title']}\n【执行失败】本岗位生成失败：{err}。"
                f"来源：系统错误日志。\n结论：未产出。风险：本批需整体重做。建议：重试。"
            )
            memory.append(task_id, "system/notice", "generator",
                          f"步骤 {step['seq']} 执行失败：{err}")
        art_id = _uid("art")
        db.execute(
            "INSERT INTO artifacts(id, task_id, step_id, version, content, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (art_id, task_id, step["id"], version, content, "generator"),
        )
        db.execute("UPDATE task_steps SET status = 'done' WHERE id = ?", (step["id"],))
        memory.append(task_id, "assistant/message", "generator", content)
        for flag in flags:
            memory.append(task_id, "system/notice", "generator",
                          "模型返回非 JSON，已按纯文本采用（未使用 mock）" if flag == "recovered"
                          else "模型调用失败，已使用本地 mock 兜底并标注降级提示")
        if tool_names:
            memory.append(task_id, "capability/mount", "generator",
                          "本步挂载工具：" + "、".join(tool_names))
        if skill_names:
            memory.append(task_id, "capability/mount", "generator",
                          "本步挂载技能：" + "、".join(skill_names))
        for ev in trace:  # 真实工具 / 技能回调，逐次留痕
            memory.append(task_id, "tool/call", "generator",
                          f"第 {ev['round']} 轮 · {ev['name']}("
                          + json.dumps(ev["arguments"], ensure_ascii=False) + ")")
            memory.append(task_id, "tool/result", "generator",
                          f"{ev['name']} → " + tools_runtime.brief(ev["result"]))
        new_artifacts.append({"id": art_id, "content": content, "version": version})

    memory.append(
        task_id, "layer/done", "generator",
        f"第 {li + 1} 批屏障：等齐 {len(layer)} 个岗位"
        f"（{'并行' if len(layer) > 1 else '单独'}）→ "
        + "、".join(f"步骤{s['seq']}" for s in layer),
    )
    _touch(task_id, "generator")
    return {
        "artifacts": new_artifacts,
        "layer_index": li + 1,
        "step_index": state.get("step_index", 0) + len(layer),
        "log": [f"生成 Agent：第 {li + 1} 批完成 {len(layer)} 岗（v{version}）"],
    }


def evaluator_node(state: OrgState):
    task_id = state["task_id"]
    result = llm.complete(
        "evaluate",
        requirement=state["requirement"],
        content=_review_content(task_id),
        criteria=_criteria(state["org_id"]),
    )
    latest = db.fetch_one(
        "SELECT id FROM artifacts WHERE task_id = ? ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    )
    db.execute(
        "INSERT INTO evaluations(id, task_id, artifact_id, verdict, findings) VALUES (?, ?, ?, ?, ?)",
        (_uid("eval"), task_id, latest["id"] if latest else None,
         result.get("verdict", "fail"),
         json.dumps(result.get("findings", []), ensure_ascii=False)),
    )
    memory.append(task_id, "evaluation/result", "evaluator",
                  json.dumps(result, ensure_ascii=False))
    _touch(task_id, "evaluator")
    return {"evaluation": result,
            "log": ["评估 Agent：" + result.get("verdict", "fail")]}


def quality_gate_node(state: OrgState):
    task_id = state["task_id"]
    content = _current_content(task_id)
    gate = guards.run_quality_gate(content, state["requirement"], _criteria(state["org_id"]))
    latest = db.fetch_one(
        "SELECT id FROM artifacts WHERE task_id = ? ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    )
    for check in gate["checks"]:
        db.execute(
            "INSERT INTO gate_checks(id, task_id, artifact_id, check_type, passed, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_uid("gate"), task_id, latest["id"] if latest else None,
             check["check_type"], 1 if check["passed"] else 0, check["detail"]),
        )
    memory.append(task_id, "gate/result", "quality_gate", gate["summary"])
    _touch(task_id, "quality_gate")

    evaluation = state.get("evaluation") or {}
    eval_fail = evaluation.get("verdict") == "fail"
    passed = gate["passed"] and not eval_fail
    if passed:
        return {"gate": gate, "status": "passed", "reject_reason": "", "feedback": "",
                "log": ["质量守卫：三项校验全部通过"]}

    findings = evaluation.get("findings") or []
    # 真实模型常返回 [{criterion, issue, evidence}] 结构化对象，不能直接 join
    def _as_text(item):
        if isinstance(item, str):
            return item
        if isinstance(item, dict):
            parts = [f"{k}:{v}" for k, v in item.items() if v]
            return "；".join(parts) or json.dumps(item, ensure_ascii=False)
        return json.dumps(item, ensure_ascii=False)
    reason = gate["summary"] if not gate["passed"] else (
        "评估 Agent 未通过：" + "；".join(_as_text(f) for f in findings)[:600]
    )
    retry = state.get("retry_count", 0) + 1
    db.execute(
        "UPDATE tasks SET retry_count = ?, updated_at = datetime('now') WHERE id = ?",
        (retry, task_id),
    )
    terminal = retry > MAX_RETRY
    out = {
        "gate": gate,
        "status": "rejected" if terminal else "rejected_pending_retry",
        "reject_reason": reason,
        "feedback": reason,
        "retry_count": retry,
        "layer_index": 0,   # 驳回后所有批次整份重做
        "step_index": 0,
        "log": [f"质量守卫驳回（第 {retry} 次）：{reason}"],
    }
    if state.get("mode") == "multi":
        out["done_steps"] = []
        out["pending_step"] = None
    return out


def finalize_node(state: OrgState):
    task_id = state["task_id"]
    content = _current_content(task_id)
    db.execute(
        "UPDATE tasks SET status = 'completed', result = ?, current_node = 'finalize', "
        "reject_reason = '', updated_at = datetime('now') WHERE id = ?",
        (content, task_id),
    )
    memory.append(task_id, "node/transition", "finalize", "全部校验通过，输出可验收交付物")
    return {"result": content, "status": "completed",
            "log": ["输出：交付物已生成"]}


def rejected_node(state: OrgState):
    task_id = state["task_id"]
    reason = state.get("reject_reason") or "质量守卫未通过"
    db.execute(
        "UPDATE tasks SET status = 'rejected', reject_reason = ?, result = '', "
        "current_node = 'rejected', updated_at = datetime('now') WHERE id = ?",
        (reason, task_id),
    )
    memory.append(task_id, "node/transition", "rejected", "终态驳回，不输出成果")
    return {"result": "", "status": "rejected",
            "log": ["终态驳回：未输出任何成果"]}


# ---------------------------------------------------------------- 真多 Agent：supervisor + agent 节点


def supervisor_node(state: OrgState):
    """单纯派发：按依赖挑下一个可执行 step，不替 Agent 决定怎么干。"""
    task_id = state["task_id"]
    done = set(state.get("done_steps") or [])
    steps = state.get("plan") or []
    # 防御：已派发次数超过步骤数就强制收口，杜绝任何 reason 下的死循环
    if len(state.get("agent_runs") or []) > max(0, len(steps) * (int(state.get("retry_count") or 0) + 2)):
        memory.append(task_id, "system/notice", "supervisor", "派发次数超限，强制转评估")
        return {"pending_step": None, "log": ["supervisor：派发超限，强制转评估"]}
    nxt = None
    for s in steps:
        if s["seq"] in done:
            continue
        if all(int(d) in done for d in (s.get("depends_on") or [])):
            nxt = s
            break
    if nxt is None:
        memory.append(task_id, "supervisor/decision", "supervisor",
                      f"全部 {len(steps)} 步已派发完毕，进入评估")
        _touch(task_id, "supervisor")
        return {"pending_step": None, "log": ["supervisor：所有 Agent 均已交接，转评估"]}
    memory.append(task_id, "supervisor/decision", "supervisor",
                  f"派发步骤 {nxt['seq']} · {nxt['title']} → "
                  f"{registry.get_position(nxt.get('position_id')) or {}}")
    _touch(task_id, "supervisor")
    return {"pending_step": nxt,
            "log": [f"supervisor：派发步骤 {nxt['seq']} 给 "
                    f"{(registry.get_position(nxt.get('position_id')) or {}).get('name', '通用岗位')} Agent"]}


def agent_node(state: OrgState):
    """跑一个独立岗位 Agent；产出写 handoff，澄清则停机等待。"""
    step = state.get("pending_step") or {}
    task_id, version = state["task_id"], int(state.get("retry_count") or 0) + 1
    if not step:
        return {"log": ["agent：无待办步骤"]}

    result = agents.run_agent(task_id, step, state)

    if result["status"] == "awaiting_clarification":
        # 结构必须与 legacy 的 ClarificationRequired payload 一致：
        # clarification 是 _clarification 本体，agent_ctx / step 是附加字段。
        payload = {
            "clarification": result["_clarification"],
            "agent_ctx": result["_agent_ctx"],
            "step": step,
        }
        _persist_clarification(task_id, payload, state)
        raise ClarificationRequired(payload)

    if result["status"] == "failed":
        content = (f"## {step.get('title')}\n【执行失败】本岗位 Agent 执行失败："
                   f"{result.get('error')}。来源：系统错误日志。\n"
                   f"结论：未产出。风险：本批需整体重做。建议：重试。")
        memory.append(task_id, "system/notice", "agent",
                      f"步骤 {step['seq']} Agent 失败：{result.get('error')}")
    else:
        content = result["content"]

    art_id = _uid("art")
    db.execute(
        "INSERT INTO artifacts(id, task_id, step_id, version, content, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (art_id, task_id, step.get("id") or None, version, content, "agent"))
    db.execute("UPDATE task_steps SET status='done' WHERE id=?", (step["id"],))
    hid = agents.write_handoff(task_id, result["run_id"], step, art_id,
                               result.get("handoff") or {})
    db.execute("UPDATE agent_runs SET artifact_id=? WHERE id=?", (art_id, result["run_id"]))

    for ev in result.get("trace") or []:
        memory.append(task_id, "tool/call", "agent",
                      f"{ev['name']}(" + json.dumps(ev["arguments"], ensure_ascii=False) + ")")
        memory.append(task_id, "tool/result", "agent",
                      f"{ev['name']} → " + tools_runtime.brief(ev["result"]))

    _touch(task_id, "agent")
    # done_steps / agent_runs / handoffs 是普通 list（非 operator.add reducer），
    # LangGraph 会用返回值整体覆盖 —— 必须返回「累积后的完整列表」，
    # 否则每一步都把它重置成单项，supervisor 会反复派发同一步造成死循环。
    done = list(state.get("done_steps") or [])
    if step["seq"] not in done:
        done.append(step["seq"])
    return {
        "artifacts": [{"id": art_id, "content": content, "version": version}],
        "done_steps": done,
        "agent_runs": list(state.get("agent_runs") or []) + [result["run_id"]],
        "handoffs": list(state.get("handoffs") or []) + [hid],
        "log": [f"agent：步骤 {step['seq']} 完成（{result.get('iterations', 1)} 轮决策）"],
    }


def after_supervisor(state: OrgState):
    return "agent" if state.get("pending_step") else "evaluator"


def build_multi_graph():
    """真多 Agent 图：planner → supervisor ⇄ agent → evaluator → gate → finalize。"""
    builder = StateGraph(OrgState)
    builder.add_node("planner", planner_node)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("agent", agent_node)
    builder.add_node("evaluator", evaluator_node)
    builder.add_node("quality_gate", quality_gate_node)
    builder.add_node("finalize", finalize_node)
    builder.add_node("rejected", rejected_node)
    builder.add_edge(START, "planner")
    builder.add_edge("planner", "supervisor")
    builder.add_conditional_edges(
        "supervisor", after_supervisor,
        {"agent": "agent", "evaluator": "evaluator"})
    builder.add_edge("agent", "supervisor")  # handoff 回流，由 supervisor 再派下一个
    builder.add_edge("evaluator", "quality_gate")
    builder.add_conditional_edges(
        "quality_gate", after_gate,
        {"finalize": "finalize", "generator": "supervisor", "rejected": "rejected"})
    builder.add_edge("finalize", END)
    builder.add_edge("rejected", END)
    return builder.compile(checkpointer=InMemorySaver())


# ---------------------------------------------------------------- 条件边

def after_generator(state: OrgState):
    return "generator" if state.get("layer_index", 0) < len(state.get("layers") or []) else "evaluator"


def after_gate(state: OrgState):
    if state.get("status") == "passed":
        return "finalize"
    if state.get("status") == "rejected":
        return "rejected"
    return "generator"


def build_graph():
    builder = StateGraph(OrgState)
    builder.add_node("planner", planner_node)
    builder.add_node("generator", generator_node)
    builder.add_node("evaluator", evaluator_node)
    builder.add_node("quality_gate", quality_gate_node)
    builder.add_node("finalize", finalize_node)
    builder.add_node("rejected", rejected_node)

    builder.add_edge(START, "planner")
    builder.add_edge("planner", "generator")
    builder.add_conditional_edges(
        "generator", after_generator,
        {"generator": "generator", "evaluator": "evaluator"},
    )
    builder.add_edge("evaluator", "quality_gate")
    builder.add_conditional_edges(
        "quality_gate", after_gate,
        {"finalize": "finalize", "generator": "generator", "rejected": "rejected"},
    )
    builder.add_edge("finalize", END)
    builder.add_edge("rejected", END)
    return builder.compile(checkpointer=InMemorySaver())


GRAPH = build_graph()
GRAPH_MULTI = build_multi_graph()


def run_task(task_id: str, org_id: str, requirement: str):
    mode = "multi" if AGENT_MODE == "multi" else "legacy"
    db.execute("UPDATE tasks SET current_node=? WHERE id=?", (f"mode:{mode}", task_id))
    initial: OrgState = {
        "task_id": task_id,
        "org_id": org_id,
        "requirement": requirement,
        "plan": [],
        "layers": [],
        "layer_index": 0,
        "step_index": 0,
        "artifacts": [],
        "evaluation": {},
        "gate": {},
        "retry_count": 0,
        "status": "running",
        "reject_reason": "",
        "result": "",
        "feedback": "",
        "done_steps": [],
        "pending_step": None,
        "agent_runs": [],
        "handoffs": [],
        "mode": mode,
        "log": [],
    }
    memory.append(task_id, "user/message", "owner", requirement)
    memory.append(task_id, "system/notice", "orchestrator",
                  f"编排模式：{mode}（" + ("supervisor + 独立岗位 Agent" if mode == "multi"
                                     else "单 generator 节点") + "）")
    config = {"configurable": {"thread_id": task_id}}
    try:
        (GRAPH_MULTI if mode == "multi" else GRAPH).invoke(initial, config=config)
    except ClarificationRequired:
        # 状态与问题已由 _persist_clarification 落库；这是正常停机，不是异常
        memory.append(task_id, "node/transition", "awaiting_clarification",
                      "Agent 自主发起澄清，等待人类作答")
    except Exception as exc:  # 不静默失败
        reason = f"编排异常：{type(exc).__name__}: {exc}"
        db.execute(
            "UPDATE tasks SET status = 'rejected', reject_reason = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (reason, task_id),
        )
        memory.append(task_id, "node/transition", "error", reason)
    return db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))


# ---------------------------------------------------------------- 澄清恢复


def _apply(state: dict, update: dict) -> dict:
    """手动驱动节点时合并节点返回值；artifacts / log 是 operator.add reducer。"""
    for k, v in (update or {}).items():
        if k in ("artifacts", "log") and isinstance(v, list):
            state[k] = list(state.get(k) or []) + v
        else:
            state[k] = v
    return state


def resume_task(task_id: str, org_id: str, answers: list, skipped: bool = False) -> dict:
    """人类作答后：回到发起澄清的执行体续跑同一轮，再推进到终态。"""
    pending = db.fetch_one(
        "SELECT agent_run_id FROM clarification_rounds WHERE task_id=? AND status='pending' "
        "ORDER BY round DESC LIMIT 1", (task_id,))
    if pending and pending.get("agent_run_id"):
        return _resume_task_multi(task_id, org_id, answers, skipped)
    return _resume_task_legacy(task_id, org_id, answers, skipped)


def _resume_task_multi(task_id: str, org_id: str, answers: list, skipped: bool) -> dict:
    """multi：回到那个 Agent 的独立上下文续跑，再经 supervisor 派完剩余 Agent。"""
    global RESUME_NO_CLARIFY
    round_row = db.fetch_one(
        "SELECT * FROM clarification_rounds WHERE task_id=? AND status='pending' "
        "ORDER BY round DESC LIMIT 1", (task_id,))
    if not round_row:
        raise ValueError("没有待答的澄清轮次")
    ctx = json.loads(round_row["context_json"] or "{}")
    state = ctx.get("state") or {}
    agent_ctx = ctx.get("agent_ctx") or {}
    step = agent_ctx.get("resume_step") or ctx.get("resume_step") or {}
    items = db.fetch_all(
        "SELECT * FROM clarification_items WHERE round_id=? ORDER BY seq", (round_row["id"],))
    by_qid = {str(a.get("id") or a.get("qid")): str(a.get("answer") or "")
              for a in (answers or []) if isinstance(a, dict)}
    answered = []
    for it in items:
        qid = it["qid"]
        val = by_qid.get(qid, "")
        if skipped or not val.strip():
            val, source = (it["default_answer"] or ""), ("跳过·默认假设" if skipped else "默认假设")
        else:
            source = f"用户澄清 {qid}"
        db.execute("UPDATE clarification_items SET answer=?, source=? WHERE id=?",
                   (val, source, it["id"]))
        answered.append({"id": qid, "question": it["question"],
                         "slot": json.loads(it["slot_json"] or "[]"),
                         "answer": val, "source": source})

    tool_message = {"role": "tool", "tool_call_id": round_row["tool_call_id"],
                    "content": json.dumps({
                        "ok": True, "handler": "ask_human_story",
                        "action": "clarification_answered",
                        "input_kind": round_row["input_kind"],
                        "answers": answered,
                        "note": "人类已完成澄清。请按你的技能方法书把答案按 slot 归档、"
                                "标注来源，产出交付物并写 handoff；不要再次发起澄清。",
                    }, ensure_ascii=False)}
    memory.append(task_id, "clarification/answer", "human",
                  json.dumps(answered, ensure_ascii=False))

    RESUME_NO_CLARIFY = True
    try:
        # 复用该 Agent 自己的 messages 快照与 system，不重建通用提示词
        res = agents.run_agent(task_id, step, state, resume={
            "messages": agent_ctx.get("messages") or ctx.get("messages") or [],
            "tool_message": tool_message,
            "run_id": round_row.get("agent_run_id") or "",
        })
        if res["status"] != "completed":
            db.execute("UPDATE tasks SET status='rejected', reject_reason=?, "
                       "updated_at=datetime('now') WHERE id=?",
                       (f"澄清恢复失败：{res.get('error') or res['status']}", task_id))
            db.execute("UPDATE clarification_rounds SET status='answered', "
                       "answered_at=datetime('now') WHERE id=?", (round_row["id"],))
            return db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))

        art_id = _uid("art")
        version = int(state.get("retry_count") or 0) + 1
        db.execute(
            "INSERT INTO artifacts(id, task_id, step_id, version, content, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (art_id, task_id, step.get("id") or None, version, res["content"], "agent"))
        db.execute("UPDATE task_steps SET status='done' WHERE id=?", (step.get("id") or "",))
        hid = agents.write_handoff(task_id, res["run_id"], step, art_id,
                                   res.get("handoff") or {})
        db.execute("UPDATE agent_runs SET artifact_id=? WHERE id=?", (art_id, res["run_id"]))
        db.execute("UPDATE clarification_rounds SET status=?, answered_at=datetime('now') "
                   "WHERE id=?", ("skipped" if skipped else "answered", round_row["id"]))
        db.execute("UPDATE tasks SET status='running', reject_reason='' WHERE id=?", (task_id,))

        done = set(state.get("done_steps") or [])
        done.add(int(step.get("seq") or 0))
        _apply(state, {
            "artifacts": [{"id": art_id, "content": res["content"], "version": version}],
            "done_steps": [int(step.get("seq") or 0)],
            "agent_runs": [res["run_id"]], "handoffs": [hid],
            "pending_step": None,
            "log": [f"澄清恢复：{round_row['position_name']} Agent 完成并交接"],
        })
        state["done_steps"] = sorted(done)
        # supervisor 派完剩余 Agent → 评估 → 守卫 → 定稿
        while True:
            _apply(state, supervisor_node(state))
            if not state.get("pending_step"):
                break
            try:
                step_out = agent_node(state)
            except ClarificationRequired:
                break  # 又一轮澄清：由保存在库里的 pending 轮次驱动
            _apply(state, step_out)
        if not state.get("pending_step"):
            _apply(state, evaluator_node(state))
            _apply(state, quality_gate_node(state))
            _apply(state, finalize_node(state) if state.get("status") == "passed"
                   else rejected_node(state))
    finally:
        RESUME_NO_CLARIFY = False
    return db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))


def _resume_task_legacy(task_id: str, org_id: str, answers: list, skipped: bool) -> dict:
    """legacy：用保存的 messages 快照续跑同一轮，再驱动剩余节点到终态。"""
    global RESUME_NO_CLARIFY
    round_row = db.fetch_one(
        "SELECT * FROM clarification_rounds WHERE task_id=? AND status='pending' "
        "ORDER BY round DESC LIMIT 1", (task_id,))
    if not round_row:
        raise ValueError("没有待答的澄清轮次")
    ctx = json.loads(round_row["context_json"] or "{}")
    state = ctx.get("state") or {}
    resume_step = ctx.get("resume_step") or {}
    items = db.fetch_all(
        "SELECT * FROM clarification_items WHERE round_id=? ORDER BY seq",
        (round_row["id"],))
    by_qid = {str(a.get("id") or a.get("qid")): str(a.get("answer") or "")
              for a in (answers or []) if isinstance(a, dict)}

    answered = []
    for it in items:
        qid = it["qid"]
        val = by_qid.get(qid, "")
        if skipped or not val.strip():
            val = it["default_answer"] or ""
            source = "跳过·默认假设" if skipped else "默认假设"
        else:
            source = f"用户澄清 {qid}"
        db.execute("UPDATE clarification_items SET answer=?, source=? WHERE id=?",
                   (val, source, it["id"]))
        answered.append({"id": qid, "question": it["question"],
                         "slot": json.loads(it["slot_json"] or "[]"),
                         "answer": val, "source": source})

    tool_message = {
        "role": "tool",
        "tool_call_id": round_row["tool_call_id"],
        "content": json.dumps({
            "ok": True, "handler": "ask_human_story",
            "action": "clarification_answered",
            "input_kind": round_row["input_kind"],
            "inferred_need": round_row["inferred_need"],
            "answers": answered,
            "note": "人类已完成澄清。请按 SKILL.md 第 3 步把答案按 slot 归档、逐项标注来源，"
                    "输出需求收集卡 RC-01，再产出需求池；不要再次发起澄清。",
        }, ensure_ascii=False),
    }

    specs = [s for s in tools_runtime.build_specs(resume_step)
             if "ask_story" not in s["function"]["name"]]

    def dispatcher(name, args, attempt=1):
        return tools_runtime.dispatch(name, args, resume_step,
                                     task_id=task_id, attempt=attempt)

    RESUME_NO_CLARIFY = True
    try:
        res = llm.resume_generate(ctx.get("messages") or [], tool_message,
                                  tools=specs, dispatcher=dispatcher,
                                  step=resume_step)
        if res.get("_resume_failed") or not str(res.get("content") or "").strip():
            db.execute("UPDATE tasks SET status='rejected', reject_reason=?, "
                       "updated_at=datetime('now') WHERE id=?",
                       ("澄清恢复失败：模型未产出成果", task_id))
            db.execute("UPDATE clarification_rounds SET status='answered', "
                       "answered_at=datetime('now') WHERE id=?", (round_row["id"],))
            return db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))

        content = str(res["content"])  # resume_generate 已剥过 JSON 外壳，是模型原文
        version = int(state.get("retry_count") or 0) + 1
        step_id = ctx.get("step_id") or ""
        art_id = _uid("art")
        db.execute(
            "INSERT INTO artifacts(id, task_id, step_id, version, content, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (art_id, task_id, step_id or None, version, content, "generator"))
        if step_id:
            db.execute("UPDATE task_steps SET status='done' WHERE id=?", (step_id,))
        memory.append(task_id, "assistant/message", "generator", content)
        for ev in res.get("_tool_trace") or []:
            memory.append(task_id, "tool/call", "generator",
                          f"恢复轮 · {ev['name']}("
                          + json.dumps(ev["arguments"], ensure_ascii=False) + ")")
            memory.append(task_id, "tool/result", "generator",
                          f"{ev['name']} → " + tools_runtime.brief(ev["result"]))
        memory.append(task_id, "clarification/answer", "human",
                      json.dumps(answered, ensure_ascii=False))

        _apply(state, {
            "artifacts": [{"id": art_id, "content": content, "version": version}],
            "layer_index": int(state.get("layer_index") or 0) + 1,
            "log": [f"澄清恢复：{round_row['position_name']} 已完成本步交付"],
        })
        db.execute("UPDATE tasks SET status='running', reject_reason='', "
                   "updated_at=datetime('now') WHERE id=?", (task_id,))
        db.execute("UPDATE clarification_rounds SET status=?, answered_at=datetime('now') "
                   "WHERE id=?", ("skipped" if skipped else "answered", round_row["id"]))

        # 按图的节点顺序继续推进剩余批次 → 评估 → 守卫 → 定稿
        while int(state.get("layer_index") or 0) < len(state.get("layers") or []):
            _apply(state, generator_node(state))
        _apply(state, evaluator_node(state))
        _apply(state, quality_gate_node(state))
        if state.get("status") == "passed":
            _apply(state, finalize_node(state))
        elif state.get("status") == "rejected":
            _apply(state, rejected_node(state))
        else:
            # 守卫驳回重试：整份重做（feedback 已在 state 里）
            state["layer_index"] = 0
            while int(state.get("layer_index") or 0) < len(state.get("layers") or []):
                _apply(state, generator_node(state))
            _apply(state, evaluator_node(state))
            _apply(state, quality_gate_node(state))
            _apply(state, finalize_node(state) if state.get("status") == "passed"
                   else rejected_node(state))
    finally:
        RESUME_NO_CLARIFY = False
    return db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
