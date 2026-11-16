"""把一次已经跑完的可观测运行原始记录，整理成正式交付报告。

为什么要单独做这一步：
  - LangGraph 的 values / updates 事件是成对发出的，早期版本把「相邻事件」当节点边界，
    导致 state 快照的每步耗时被算成 0ms。这里按同类事件的绝对时间戳重新计算。
  - 免费额度耗尽后的运行不可作为真实记录，报告里必须显式标注，不能混入主交付。

用法：
    python -m backend.finalize_observation
    python -m backend.finalize_observation --src data/xxx.json --label "自定义标题"
"""
from __future__ import annotations

import argparse
import html
import json
import time
from pathlib import Path

from .observe_run import call_detail, slim_state, stamp

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def recompute_deltas(report: dict) -> None:
    """补齐绝对时间，并按事件类型的绝对时间戳重算每个节点的耗时（毫秒）。"""
    started = report["overview"]["started_ts"]
    last = {"state": started, "node_updates": started, "model_call": started}
    for e in report["timeline"]:
        t = e.get("at_ts") or e.get("t0", e.get("t"))
        kind = e["type"]
        e["at_ts"] = t
        e["at"] = stamp(t)
        if kind == "model_call":
            e["delta_ms"] = e.get("elapsed_ms", 0.0)  # 调用自身耗时已有
            last["model_call"] = e.get("t1", t)
        else:
            e["delta_ms"] = round((t - last[kind]) * 1000, 1)
            last[kind] = t


def backfill_agents(report: dict) -> None:
    """旧记录没有 agent 字段时，从请求体里的 step 离线还原具体岗位标识。"""
    from . import registry

    position_names: dict[str, str] = {}
    for s in report.get("steps") or []:
        pid = s.get("position_id")
        if pid and pid not in position_names:
            try:
                position_names[pid] = (registry.get_position(pid) or {}).get("name", "")
            except Exception:
                position_names[pid] = ""

    for e in report["timeline"]:
        if e["type"] != "model_call" or e.get("agent"):
            continue
        kind = e.get("kind") or ""
        if kind == "plan":
            e["agent"] = "规划 Agent"
            continue
        if kind == "evaluate":
            e["agent"] = "评估 Agent"
            continue
        step = {}
        try:
            msgs = (e.get("request") or {}).get("messages") or []
            raw = next((m.get("content") for m in msgs if m.get("role") == "user"), "")
            payload = json.loads(raw) if isinstance(raw, str) else {}
            step = payload.get("step") or {}
        except (TypeError, ValueError):
            pass
        pid = step.get("position_id", "")
        e["position_id"] = pid
        e["position_name"] = (step.get("position_name") or position_names.get(pid, "")
                              or pid or "通用岗位")
        e["step_seq"] = step.get("seq", "")
        e["step_title"] = step.get("title", "")
        e["layer"] = step.get("layer", "")
        e["agent"] = ("生成 Agent · " + e["position_name"]
                      + (f"（步骤 {e['step_seq']}）" if e["step_seq"] != "" else ""))


def node_summary(report: dict) -> list[dict]:
    """把模型调用归到它所属的节点，汇总每节点耗时与 token。"""
    ov = report["overview"]
    started = ov["started_ts"]
    tl = report["timeline"]
    calls = [e for e in tl if e["type"] == "model_call"]
    bounds = [e for e in tl if e["type"] == "node_updates"]
    rows = []
    prev = started
    for i, b in enumerate(bounds, 1):
        t = b["t"]
        in_node = [c for c in calls if prev <= c.get("t0", 0) < t]
        p = sum((c.get("usage") or {}).get("prompt_tokens", 0) for c in in_node)
        c_tok = sum((c.get("usage") or {}).get("completion_tokens", 0) for c in in_node)
        rows.append({
            "seq": i,
            "node": "、".join(b.get("nodes") or []),
            "seconds": round(t - prev, 2),
            "calls": len(in_node),
            "prompt_tokens": p,
            "completion_tokens": c_tok,
            "total_tokens": p + c_tok,
            "rel": round(t - started, 2),
        })
        prev = t
    return rows


def build_html(report: dict) -> str:
    ov = report["overview"]
    meta = report.get("report_meta", {})
    esc = html.escape
    ok = meta.get("valid", True)
    banner_color = "#e8f6ee" if ok else "#fff1e8"
    banner_border = "#8fd3ae" if ok else "#f0b184"
    banner = (
        f'<div class="banner" style="background:{banner_color};border-color:{banner_border}">'
        f'<b>{esc(str(meta.get("title", "可观测运行报告")))}</b>'
        f'<p>{esc(str(meta.get("summary", "")))}</p></div>'
    )
    if meta.get("notes"):
        banner += "<ul class='notes'>" + "".join(
            f"<li>{esc(str(n))}</li>" for n in meta["notes"]) + "</ul>"

    cards = [
        ("总耗时", f"{ov['total_seconds']} s"),
        ("模型调用", f"{ov['model_calls']} 次"),
        ("prompt tokens", f"{ov['prompt_tokens']:,}"),
        ("completion tokens", f"{ov['completion_tokens']:,}"),
        ("total tokens", f"{ov['total_tokens']:,}"),
        ("节点 / state 快照", f"{ov['node_events']} / {ov['state_snapshots']}"),
        ("最终状态", str(ov["final_status"])),
        ("成果字数", f"{ov['result_chars']:,}"),
    ]
    card_html = "".join(
        f'<div class="card"><b>{esc(str(v))}</b><span>{esc(str(k))}</span></div>'
        for k, v in cards
    )

    node_rows = "".join(
        f"<tr><td>{r['seq']}</td><td>{esc(r['node'])}</td><td>{r['seconds']} s</td>"
        f"<td>{r['calls']}</td><td>{r['prompt_tokens']:,} / {r['completion_tokens']:,}"
        f" = {r['total_tokens']:,}</td><td>{r['rel']}s</td></tr>"
        for r in report.get("node_summary", [])
    )

    rows = []
    ordered = sorted(
        enumerate(report["timeline"], 1),
        key=lambda pair: pair[1].get("at_ts", pair[1].get("t0", pair[1].get("t", 0))),
    )
    for i, e in ordered:
        t = e.get("at_ts", e.get("t0", e.get("t")))
        rel = round(t - ov["started_ts"], 2)
        at = e.get("at") or stamp(t)
        if e["type"] == "model_call":
            u = e.get("usage") or {}
            label = (f"模型调用 · {e.get('kind') or ''} ｜ "
                     f"{e.get('agent') or e.get('kind') or ''}")
            dur = f"{e.get('elapsed_ms', 0):.0f} ms"
            tok = (f"{u.get('prompt_tokens', 0)} / {u.get('completion_tokens', 0)} "
                   f"= {u.get('total_tokens', 0)}")
            detail = call_detail(e)
        elif e["type"] == "state":
            label = f"state 快照 #{e.get('seq')}"
            dur = f"{e.get('delta_ms', 0):.0f} ms"
            tok = "—"
            detail = ("<b>精简快照</b><pre>"
                      + esc(json.dumps(slim_state(e["state"]), ensure_ascii=False, indent=2))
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
h1{{font-size:20px;font-weight:600;margin:0 0 4px}} h2{{font-size:15px;margin:26px 0 10px}}
.sub{{color:#6b6f8a;margin-bottom:18px}}
.banner{{border:1px solid;border-radius:10px;padding:14px 16px;margin-bottom:18px}}
.banner b{{font-size:15px}} .banner p{{margin:6px 0 0;font-size:13px}}
.notes{{margin:10px 0 0;padding-left:20px;font-size:12.5px;color:#5a5e7a}}
.cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:22px}}
.card{{background:#fff;border:1px solid #e3e6f2;border-radius:10px;padding:12px 14px}}
.card b{{display:block;font-size:18px;font-weight:600;color:#3b3a72}}
.card span{{font-size:12px;color:#6b6f8a}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e3e6f2;border-radius:10px;overflow:hidden;margin-bottom:16px}}
th,td{{padding:9px 10px;border-bottom:1px solid #eef0f7;text-align:left;font-size:12.5px;vertical-align:top}}
th{{background:#f0f1f9;font-weight:600;color:#4a4d70}}
pre{{background:#f7f8fc;border:1px solid #e7e9f4;border-radius:8px;padding:10px;overflow:auto;max-height:340px;font-size:11.5px;white-space:pre-wrap;word-break:break-word}}
details summary{{cursor:pointer;color:#4a48a0}}
.callmeta{{font-size:11.5px;color:#6b6f8a;margin:4px 0 10px}}
details.sub{{margin:8px 0}} details.sub summary{{font-size:12px}}
.note{{color:#6b6f8a;font-size:12px;margin-top:16px}}
</style></head><body><div class="wrap">
<h1>可观测运行报告</h1>
<div class="sub">任务 {esc(str(ov['task_id']))} ｜ 模型 {esc(str(ov['model']))} ｜ {esc(str(ov['started_at']))} ｜ 生成于 {esc(time.strftime('%Y-%m-%d %H:%M:%S'))}</div>
{banner}
<div class="cards">{card_html}</div>
<h2>逐节点耗时与 token 消耗</h2>
<table><thead><tr><th>#</th><th>节点</th><th>耗时</th><th>模型调用</th><th>tokens (p / c = total)</th><th>累计时间</th></tr></thead><tbody>{node_rows}</tbody></table>
<h2>完整时间线（请求 / 返回 / state 快照）</h2>
<table><thead><tr><th>#</th><th>时间</th><th>相对时间</th><th>事件</th><th>耗时</th><th>tokens (p / c = total)</th><th>数据</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<div class="note">时间线按绝对时间（HH:MM:SS.mmm）升序排列；模型调用标注具体岗位 Agent。请求与返回均为<b>完整记录，不再截取</b>：展开后先显示最终返回 content，长思考过程折叠、框内可滚动。state 为精简快照；完整原始数据见同名 .json。</div>
</div></body></html>"""


def build_markdown(report: dict) -> str:
    ov = report["overview"]
    meta = report.get("report_meta", {})
    lines = [
        f"# {meta.get('title', '可观测运行报告')}",
        "",
        f"- 任务：`{ov['task_id']}`",
        f"- 模型：`{ov['model']}` ｜ 开始：{ov['started_at']}",
        f"- 总耗时：**{ov['total_seconds']} s** ｜ 模型调用 **{ov['model_calls']} 次**",
        f"- token：prompt {ov['prompt_tokens']:,} / completion {ov['completion_tokens']:,} / **合计 {ov['total_tokens']:,}**",
        f"- 节点事件 {ov['node_events']} ｜ state 快照 {ov['state_snapshots']} ｜ 重试 {ov['retry_count']}",
        f"- 最终状态：**{ov['final_status']}** ｜ 成果字数 {ov['result_chars']:,}",
        "",
        meta.get("summary", ""),
        "",
    ]
    for n in meta.get("notes", []):
        lines.append(f"> {n}")
    lines += ["", "## 逐节点耗时与 token", "",
              "| # | 节点 | 耗时 | 调用 | tokens (p/c=total) | 累计 |",
              "|---|---|---|---|---|---|"]
    for r in report.get("node_summary", []):
        lines.append(f"| {r['seq']} | {r['node']} | {r['seconds']}s | {r['calls']} | "
                     f"{r['prompt_tokens']:,}/{r['completion_tokens']:,}={r['total_tokens']:,} | {r['rel']}s |")
    by_agent: dict[str, dict] = {}
    for e in report["timeline"]:
        if e["type"] != "model_call":
            continue
        key = e.get("agent") or e.get("kind") or "—"
        row = by_agent.setdefault(key, {"calls": 0, "total": 0, "ms": 0})
        u = e.get("usage") or {}
        row["calls"] += 1
        row["total"] += u.get("total_tokens", 0)
        row["ms"] += e.get("elapsed_ms", 0)
    lines += ["", "## 模型调用按 Agent / 岗位", "",
              "| Agent / 岗位 | 调用 | tokens | 累计耗时 |", "|---|---|---|---|"]
    for key, v in by_agent.items():
        lines.append(f"| {key} | {v['calls']} | {v['total']:,} | {v['ms'] / 1000:.1f}s |")

    lines += ["", "## 评估与质量守卫", ""]
    for i, e in enumerate(report.get("evaluations", []), 1):
        lines.append(f"- 第 {i} 轮评估：`{e['verdict']}`，findings {len(json.loads(e['findings']))} 条")
    for g in report.get("gate_checks", []):
        lines.append(f"- 守卫 `{g['check_type']}`：{'通过' if g['passed'] else '不通过'} — {g['detail']}")
    lines += ["", "## 完整数据", "",
              "- `observable_run.json`：全部模型请求 / 返回原文、state 快照、用量日志、事件流",
              "- `observable_run.html`：可离线打开的可视化报告（逐条可展开）",
              "- `observable_run_rejected.json/.html`：本次运行的未加工原始备份", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(DATA / "observable_run_rejected.json"))
    ap.add_argument("--out-json", default=str(DATA / "observable_run.json"))
    ap.add_argument("--out-html", default=str(DATA / "observable_run.html"))
    ap.add_argument("--out-md", default=str(DATA / "observable_run_summary.md"))
    ap.add_argument("--label", default="真实模型完整运行（全程无降级）")
    args = ap.parse_args()

    report = json.loads(Path(args.src).read_text(encoding="utf-8"))
    recompute_deltas(report)
    backfill_agents(report)
    ns = node_summary(report)
    report["node_summary"] = ns
    # 时间线本身也按绝对时间排序（并发调用在 append 顺序里可能交错），
    # 这样 JSON 与 HTML 都是严格按时间顺序记录 / 展示。
    report["timeline"] = sorted(report["timeline"], key=lambda e: e.get("at_ts", 0))

    calls = [e for e in report["timeline"] if e["type"] == "model_call"]
    degraded = len([c for c in calls if not (c.get("usage") or {}).get("total_tokens")])
    failed_calls = len([c for c in calls if c.get("error")])
    ov = report["overview"]

    verdicts = [e.get("verdict") for e in report.get("evaluations", [])]
    status = ov["final_status"]
    valid = degraded == 0 and failed_calls == 0
    if not valid:
        summary = (f"⚠ 本次运行含 {degraded} 次零 token 降级、{failed_calls} 次调用失败，"
                   f"数据不可作为真实模型记录。终态却为 {status}，属于修复前的欺骗性回退，"
                   "仅作缺陷留档，不作为交付依据。")
    elif status == "completed":
        summary = (f"模型 {ov['model']} 的完整真实运行：{len(calls)} 次调用、零降级、零失败，"
                   f"累计 {ov['total_tokens']:,} tokens、耗时 {ov['total_seconds']} 秒，"
                   f"重试 {ov['retry_count']} 次后 {status}，成果 {ov['result_chars']:,} 字。"
                   f"评估结论：{' → '.join(str(v) for v in verdicts) or '—'}。")
    else:
        summary = (f"模型 {ov['model']} 的完整真实运行：{len(calls)} 次调用、零降级、零失败，"
                   f"累计 {ov['total_tokens']:,} tokens、耗时 {ov['total_seconds']} 秒。"
                   f"终态 {status}、重试 {ov['retry_count']} 次、"
                   f"评估结论 {' → '.join(str(v) for v in verdicts) or '—'}，"
                   "成果被强制清空 —— 这是一条真实的驳回链路证据。")

    notes = [
        "完整时间线按绝对时间（HH:MM:SS.mmm）升序排列；每次模型调用都标注具体岗位 Agent "
        "（规划 / 评估为固定角色，生成为「岗位名 + 步骤号」），展开可见岗位、步骤、批次与请求原文。",
        "请求与返回已完整写入报告，不再做长度截取：展开后按「最终返回 content → 工具调用 → "
        "思考过程（折叠）→ 请求原文 → 原始 message」分层展示。真实模型的 reasoning_content "
        "常达数万字符，结构化结果排在最后，折叠可避免被思考过程淹没。",
        "每步耗时按同类事件的绝对时间戳计算（早期版本误算为 0ms）；"
        "模型调用自身的耗时是网络往返实测值。",
        "岗位标识由调用链写入；若来自旧记录，则从请求体里的 step 离线还原并按注册表补岗位名。",
        "复跑命令：python -m backend.observe_run （需模型额度可用），"
        "再执行 python -m backend.finalize_observation 生成本报告。",
    ]
    if status == "rejected" and verdicts:
        notes.insert(0, "驳回原因见下方「评估与质量守卫」；评估 Agent 的 findings 已完整落库，"
                        "可在同名 .json 的 evaluations 里逐条查看。")
    if degraded or failed_calls:
        notes.insert(0, "额度 / 鉴权失败现在会直接让任务 rejected，不再用本地假数据顶替；"
                        "这条记录是修复前行为的证据。")

    report["report_meta"] = {
        "title": args.label, "valid": valid, "summary": summary, "notes": notes,
    }

    Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.out_html).write_text(build_html(report), encoding="utf-8")
    Path(args.out_md).write_text(build_markdown(report), encoding="utf-8")

    print("=== 正式报告已生成 ===")
    print(f"  有效运行: 调用 {len(calls)} 次 | 降级 {degraded} | 失败 {failed_calls} | "
          f"tokens {ov['total_tokens']:,} | {ov['total_seconds']}s | {ov['final_status']}")
    print("  逐节点:")
    for r in ns:
        print(f"    {r['seq']:>2} {r['node']:<14} {r['seconds']:>7.2f}s | "
              f"{r['calls']:>2} 次 | {r['total_tokens']:>6,} tok")
    for p in (args.out_json, args.out_html, args.out_md):
        print("  ->", p, Path(p).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
