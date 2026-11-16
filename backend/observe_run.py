"""可观测运行：用真实模型跑一遍完整编排，留痕每一步用时 / token / state / 请求与返回。

用法：
    python -m backend.observe_run "这里写需求原文"

产出：
    data/observable_run.json   完整原始数据（请求、返回、state 快照、用量）
    data/observable_run.html   可离线打开的人类可读报告
"""
from __future__ import annotations

import argparse
import copy
import html
import json
import time
import uuid
from pathlib import Path

from . import db, graph, llm, memory

ROOT = Path(__file__).resolve().parent.parent
OUT_JSON = ROOT / "data" / "observable_run.json"
OUT_HTML = ROOT / "data" / "observable_run.html"

DEFAULT_REQ = (
    "我们要开发一款面向中小企业的「团队项目协作看板」Web 应用，请按虚拟产品研发团队协作完成："
    "产品经理先做需求分析与功能范围梳理、输出 PRD 与验收标准；"
    "UI 设计师基于 PRD 做信息架构与高保真设计稿、产出设计规范；"
    "后端工程师设计数据模型与接口契约并给出接口文档；"
    "前端工程师按设计稿与接口契约实现页面与交互；"
    "技术经理对整体技术方案与架构做评审把关；"
    "测试工程师编写测试用例并执行、给出测试结论。"
    "最终把所有岗位产出整理成一份可交付的项目说明文档，每处结论标注来源。"
)


def stamp(ts: float) -> str:
    """绝对时间，精确到毫秒，便于按时间顺序核对。"""
    return time.strftime("%H:%M:%S", time.localtime(ts)) + f".{int((ts % 1) * 1000):03d}"


def slim_state(state: dict) -> dict:
    """给 HTML 用的精简快照：保留结构，长文本换成长度 + 开头。"""
    def head(v, n=160):
        s = str(v or "")
        return {"len": len(s), "head": s[:n]}

    plan = []
    for s in state.get("plan") or []:
        if isinstance(s, dict):
            plan.append({k: s.get(k) for k in
                         ("id", "seq", "layer", "depends_on", "position_id", "title")})
    layers = [[s.get("seq") for s in layer] for layer in (state.get("layers") or [])]
    arts = [{"id": a.get("id"), "version": a.get("version"),
             "content": head(a.get("content"), 120)}
            for a in (state.get("artifacts") or []) if isinstance(a, dict)]
    ev = state.get("evaluation") or {}
    gate = state.get("gate") or {}
    return {
        "task_id": state.get("task_id"),
        "requirement": head(state.get("requirement"), 100),
        "plan": plan,
        "layers": layers,
        "layer_index": state.get("layer_index"),
        "step_index": state.get("step_index"),
        "retry_count": state.get("retry_count"),
        "status": state.get("status"),
        "feedback": head(state.get("feedback"), 200),
        "reject_reason": head(state.get("reject_reason"), 200),
        "evaluation": {"verdict": ev.get("verdict"),
                       "findings_count": len(ev.get("findings") or [])},
        "gate": {"passed": gate.get("passed"),
                 "checks": [{"check_type": c.get("check_type"), "passed": c.get("passed")}
                            for c in (gate.get("checks") or [])]},
        "artifacts_count": len(arts), "artifacts": arts,
        "result": head(state.get("result"), 120),
        "log_tail": (state.get("log") or [])[-4:],
    }


def slim_writes(chunk) -> dict:
    out = {}
    if not isinstance(chunk, dict):
        return out
    for node, writes in chunk.items():
        if isinstance(writes, dict):
            out[node] = {k: (f"<list len={len(v)}>" if isinstance(v, list)
                             else (f"<dict keys={list(v)[:6]}>" if isinstance(v, dict)
                                   else str(v)[:80]))
                         for k, v in writes.items()}
        else:
            out[node] = str(writes)[:100]
    return out


def call_detail(e: dict) -> str:
    """模型调用展开明细：完整记录，按「最终返回 → 工具调用 → 思考过程 → 请求 → 原始报文」分层。

    之前这里对请求/返回各截取前 6000 字符。真实模型会把几万字符写进
    reasoning_content，导致排在后面的结构化结果（content）被截掉看不见。
    现在全部不截断，长思考过程折叠展示。
    """
    esc = html.escape
    msg = e.get("response") or {}
    content = str(msg.get("content") or "")
    reasoning = str(msg.get("reasoning_content") or "")
    tool_calls = msg.get("tool_calls") or []
    req_full = json.dumps(e.get("request"), ensure_ascii=False, indent=2)
    resp_full = json.dumps(msg, ensure_ascii=False, indent=2)

    pos_line = (f"<b>岗位</b> {esc(str(e.get('position_name') or e.get('position_id') or '—'))}"
                f" ｜ 步骤 {esc(str(e.get('step_seq') or '—'))}"
                f" ｜ 第 {esc(str(e.get('layer') or '—'))} 批"
                f" ｜ {esc(str(e.get('step_title') or ''))}<br>")
    meta = (f"<div class='callmeta'>最终返回 {len(content)} 字符 ｜ 思考过程 {len(reasoning)} 字符 ｜ "
            f"工具调用 {len(tool_calls)} 个 ｜ 请求 {len(req_full)} 字符 ｜ 原始报文 {len(resp_full)} 字符"
            "　—　<b>完整记录，未截取</b>；框内可滚动</div>")
    out = pos_line + meta
    out += "<b>① 最终返回 content（模型的结构化输出）</b><pre>" + esc(content or "(空)") + "</pre>"
    if tool_calls:
        out += ("<b>② 工具调用 tool_calls</b><pre>"
                + esc(json.dumps(tool_calls, ensure_ascii=False, indent=2)) + "</pre>")
    if reasoning:
        out += (f"<details class='sub'><summary>③ 思考过程 reasoning_content"
                f"（{len(reasoning)} 字符，点击展开完整内容）</summary><pre>"
                + esc(reasoning) + "</pre></details>")
    out += "<b>④ 请求原文（完整）</b><pre>" + esc(req_full) + "</pre>"
    out += ("<details class='sub'><summary>⑤ 完整原始返回 message"
            "（含 usage / finish_reason，点击展开）</summary><pre>"
            + esc(resp_full) + "</pre></details>")
    if e.get("error"):
        out += "<b>错误</b><pre>" + esc(str(e["error"])) + "</pre>"
    return out


def build_html(report: dict) -> str:
    ov = report["overview"]
    esc = html.escape
    cards = [
        ("总耗时", f"{ov['total_seconds']} s"),
        ("模型调用", f"{ov['model_calls']} 次"),
        ("prompt tokens", f"{ov['prompt_tokens']:,}"),
        ("completion tokens", f"{ov['completion_tokens']:,}"),
        ("total tokens", f"{ov['total_tokens']:,}"),
        ("节点事件 / state 快照", f"{ov['node_events']} / {ov['state_snapshots']}"),
        ("最终状态", str(ov["final_status"])),
        ("成果字数", f"{ov['result_chars']:,}"),
    ]
    card_html = "".join(
        f'<div class="card"><b>{esc(str(v))}</b><span>{esc(str(k))}</span></div>'
        for k, v in cards
    )
    rows = []
    ordered = sorted(
        enumerate(report["timeline"], 1),
        key=lambda pair: pair[1].get("at_ts", pair[1].get("t0", pair[1].get("t", 0))),
    )
    for i, e in ordered:
        t = e.get("t0", e.get("t"))
        rel = round(t - report["overview"]["started_ts"], 2)
        at = e.get("at") or stamp(t)
        if e["type"] == "model_call":
            u = e.get("usage") or {}
            label = (f"模型调用 · {e.get('kind') or ''} ｜ "
                     f"{e.get('agent') or e.get('kind') or ''}")
            dur = f"{e.get('elapsed_ms', 0):.0f} ms"
            tok = f"{u.get('prompt_tokens', 0)} / {u.get('completion_tokens', 0)} = {u.get('total_tokens', 0)}"
            detail = call_detail(e)
        elif e["type"] == "state":
            label = f"state 快照 #{e.get('seq')}"
            dur = f"{e.get('delta_ms', 0):.0f} ms"
            tok = "—"
            detail = ("<b>精简快照</b><pre>" + esc(json.dumps(slim_state(e["state"]), ensure_ascii=False, indent=2))
                      + "</pre>")
        else:
            label = "节点写回 · " + "、".join(e.get("nodes") or [])
            dur = f"{e.get('delta_ms', 0):.0f} ms"
            tok = "—"
            detail = "<pre>" + esc(json.dumps(e.get("writes"), ensure_ascii=False, indent=2)[:2000]) + "</pre>"
        rows.append(
            f'<tr><td>{i}</td><td>{esc(at)}</td><td>{rel}s</td><td>{esc(label)}</td><td>{dur}</td>'
            f'<td>{esc(tok)}</td><td><details><summary>展开</summary>{detail}</details></td></tr>'
        )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>可观测运行报告 · 虚拟组织 Agent</title>
<style>
body{{margin:0;background:#f7f8fc;color:#22243a;font:14px/1.6 -apple-system,"Segoe UI",sans-serif}}
.wrap{{max-width:1180px;margin:0 auto;padding:28px}}
h1{{font-size:20px;font-weight:600;margin:0 0 4px}}
.sub{{color:#6b6f8a;margin-bottom:20px}}
.cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:22px}}
.card{{background:#fff;border:1px solid #e3e6f2;border-radius:10px;padding:12px 14px}}
.card b{{display:block;font-size:18px;font-weight:600;color:#3b3a72}}
.card span{{font-size:12px;color:#6b6f8a}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e3e6f2;border-radius:10px;overflow:hidden}}
th,td{{padding:9px 10px;border-bottom:1px solid #eef0f7;text-align:left;font-size:12.5px;vertical-align:top}}
th{{background:#f0f1f9;font-weight:600;color:#4a4d70}}
pre{{background:#f7f8fc;border:1px solid #e7e9f4;border-radius:8px;padding:10px;overflow:auto;max-height:340px;font-size:11.5px;white-space:pre-wrap;word-break:break-word}}
details summary{{cursor:pointer;color:#4a48a0}}
.callmeta{{font-size:11.5px;color:#6b6f8a;margin:4px 0 10px}}
details.sub{{margin:8px 0}} details.sub summary{{font-size:12px}}
.note{{color:#6b6f8a;font-size:12px;margin-top:16px}}
</style></head><body><div class="wrap">
<h1>可观测运行报告</h1>
<div class="sub">任务 {esc(str(ov['task_id']))} ｜ 模型 {esc(str(ov['model']))} ｜ {esc(str(ov['started_at']))}</div>
<div class="cards">{card_html}</div>
<table><thead><tr><th>#</th><th>时间</th><th>相对时间</th><th>事件</th><th>耗时</th><th>tokens (prompt / completion = total)</th><th>数据</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<div class="note">模型调用的请求与返回均为<b>完整记录，不再截取</b>；长思考过程折叠展示，框内可滚动。state 为精简快照，完整值见 data/observable_run.json。</div>
</div></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("requirement", nargs="?", default=DEFAULT_REQ)
    ap.add_argument("--title", default="可观测运行")
    args = ap.parse_args()
    req = args.requirement

    db.init_db()
    tid = "task_observe_" + uuid.uuid4().hex[:10]
    db.execute(
        "INSERT INTO tasks(id, org_id, title, requirement, status, created_by) "
        "VALUES (?, ?, ?, ?, 'running', ?)",
        (tid, db.DEFAULT_ORG, args.title, req, "user_owner"),
    )
    memory.append(tid, "user/message", "owner", req)
    initial: graph.OrgState = {
        "task_id": tid, "org_id": db.DEFAULT_ORG, "requirement": req,
        "plan": [], "layers": [], "layer_index": 0, "step_index": 0,
        "artifacts": [], "evaluation": {}, "gate": {}, "retry_count": 0,
        "status": "running", "reject_reason": "", "result": "", "feedback": "", "log": [],
    }
    config = {"configurable": {"thread_id": tid}}

    timeline: list[dict] = []
    calls: list[dict] = []
    snapshots: list[dict] = []
    original_chat = llm._chat
    llm.USAGE_LOG.clear()

    def spy(payload: dict):
        t0 = time.time()
        snapshot_req = copy.deepcopy(payload)
        msg = None
        err = None
        try:
            msg = original_chat(payload)
            return msg
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            t1 = time.time()
            rec = {
                "type": "model_call", "t0": t0, "t1": t1,
                "at_ts": t0, "at": stamp(t0),
                "elapsed_ms": round((t1 - t0) * 1000, 1),
                "kind": getattr(llm._local, "kind", ""),
                "agent": llm.agent_label(getattr(llm._local, "kind", "")),
                "position_id": getattr(llm._local, "position_id", ""),
                "position_name": getattr(llm._local, "position_name", ""),
                "step_seq": getattr(llm._local, "step_seq", ""),
                "step_title": getattr(llm._local, "step_title", ""),
                "layer": getattr(llm._local, "layer", ""),
                "request": snapshot_req,
                "response": copy.deepcopy(msg) if msg is not None else None,
                "usage": (msg or {}).get("_usage") or {},
                "error": err,
            }
            calls.append(rec)
            timeline.append(rec)
            print(f"[model] {rec['kind']} {rec['elapsed_ms']:.0f}ms "
                  f"tok={rec['usage'].get('total_tokens', 0)}", flush=True)

    llm._chat = spy
    started = time.time()
    last_state_t = started   # state 与 node_updates 各自计时，避免成对事件互相抵消
    last_update_t = started
    error = None
    try:
        for mode, chunk in graph.GRAPH.stream(
            initial, config=config, stream_mode=["updates", "values"]
        ):
            t = time.time()
            if mode == "values":
                delta_ms = round((t - last_state_t) * 1000, 1)
                last_state_t = t
                ev = {"type": "state", "t": t, "at_ts": t, "at": stamp(t),
                      "seq": len(snapshots), "delta_ms": delta_ms,
                      "state": copy.deepcopy(chunk)}
                snapshots.append(ev)
                print(f"[state] #{ev['seq']} layer_index={chunk.get('layer_index')} "
                      f"status={chunk.get('status')} +{delta_ms:.0f}ms", flush=True)
            else:
                delta_ms = round((t - last_update_t) * 1000, 1)
                last_update_t = t
                ev = {"type": "node_updates", "t": t, "at_ts": t, "at": stamp(t),
                      "delta_ms": delta_ms,
                      "nodes": list(chunk.keys()) if isinstance(chunk, dict) else [],
                      "writes": slim_writes(chunk)}
            timeline.append(ev)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        print("[error]", error, flush=True)
    finally:
        llm._chat = original_chat

    total_seconds = round(time.time() - started, 2)
    task = db.fetch_one("SELECT * FROM tasks WHERE id = ?", (tid,)) or {}
    usage_rows = list(llm.USAGE_LOG)
    overview = {
        "task_id": tid, "requirement": req, "model": llm.LLM_MODEL,
        "started_ts": started,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
        "total_seconds": total_seconds,
        "model_calls": len(calls),
        "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usage_rows),
        "completion_tokens": sum(u.get("completion_tokens", 0) for u in usage_rows),
        "total_tokens": sum(u.get("total_tokens", 0) for u in usage_rows),
        "node_events": len([e for e in timeline if e["type"] == "node_updates"]),
        "state_snapshots": len(snapshots),
        "final_status": task.get("status"),
        "result_chars": len(task.get("result") or ""),
        "retry_count": task.get("retry_count"),
        "error": error,
    }
    report = {
        "overview": overview,
        "usage_log": usage_rows,
        "timeline": timeline,
        "final_task": task,
        "steps": db.fetch_all("SELECT * FROM task_steps WHERE task_id=? ORDER BY seq", (tid,)),
        "evaluations": db.fetch_all("SELECT * FROM evaluations WHERE task_id=? ORDER BY rowid", (tid,)),
        "gate_checks": db.fetch_all("SELECT * FROM gate_checks WHERE task_id=? ORDER BY rowid", (tid,)),
        "context_events": db.fetch_all("SELECT * FROM context_events WHERE task_id=? ORDER BY id", (tid,)),
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_HTML.write_text(build_html(report), encoding="utf-8")

    print("\n==== 汇总 ====", flush=True)
    for k, v in overview.items():
        print(f"  {k}: {v}", flush=True)
    print(f"  JSON: {OUT_JSON}", flush=True)
    print(f"  HTML: {OUT_HTML}", flush=True)


if __name__ == "__main__":
    main()
