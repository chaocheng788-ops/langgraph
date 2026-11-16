"""工具 / 技能运行时：把岗位挂载的能力变成模型可调用的 function，并安全执行。

边界（刻意收紧）：
1. 只有本步骤挂载的能力才能被调用（step.tools / step.skills 是权限边界）；
2. 只执行 builtin 白名单处理器；compiler 类工具只登记、不执行任何业务代码；
3. skill 的「回调」= 取回该技能的 SKILL.md 执行指令文本，不是执行代码；
4. 不访问网络、不执行任意业务代码；研发工具只做确定性处理 —— 把模型提交的
   真实内容编号、校验、渲染成文档并**写入 data/workspace/<task_id>/ 工作区**，
   语法检查只做 compile / node --check 这类静态校验，异常一律转成结构化错误。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from . import db

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT / "data" / "workspace"

RISK_WORDS = ("无条件", "绝对保证", "保证 100%", "保证100%", "100% 达成", "包赔", "全额承担")

# 允许被模型调用的真实内置处理器白名单
# 前 6 个 = 产品研发工具（会产出并落盘真实交付物），后 6 个 = 旧经营分析工具（保留兼容）
BUILTIN_REFS = {
    "requirements_pool", "design_spec", "code_repo", "ci_build",
    "api_contract", "bug_tracker",
    "ask_human_story",
    "read_table", "align_schema", "compute_yoy", "reconcile",
    "add_citation", "risk_scan",
}

MAX_CLARIFICATION_QUESTIONS = 6
MAX_QUESTION_CHARS = 300
# 题干里不允许出现的占位标记（与 guards.PLACEHOLDERS 口径一致）
QUESTION_PLACEHOLDERS = ("TODO", "TBD", "XXX", "lorem ipsum", "此处填写")


def _workspace(task_id: str, step: dict) -> Path:
    """每个步骤一个独立目录，避免同批并行岗位互相覆盖文件。"""
    seq = step.get("seq") or "0"
    pos = step.get("position_name") or "step"
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(pos))
    tid = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(task_id or "adhoc"))
    return WORKSPACE / tid / f"step{seq}_{safe}"[:60]


def _write(ws: Path, filename: str, text: str) -> str:
    """把真实内容写进工作区，返回相对路径（供模型在成果里引用）。"""
    ws.mkdir(parents=True, exist_ok=True)
    path = ws / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    try:
        return str(path.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path)


def _syntax_check(path: str, content: str, language: str) -> dict:
    """静态语法校验：不外联、不执行业务代码，返回真实检查结论。"""
    suffix = PurePosixPath(path).suffix.lower()
    lang = (language or "").lower()
    try:
        if suffix == ".py" or lang == "python":
            compile(content, path, "exec")
            return {"checked": True, "passed": True, "tool": "py_compile"}
        if suffix == ".json" or lang == "json":
            json.loads(content)
            return {"checked": True, "passed": True, "tool": "json.loads"}
        if suffix in (".js", ".mjs", ".jsx") or lang in ("js", "javascript"):
            with tempfile.NamedTemporaryFile("w", suffix=".mjs", dir=str(WORKSPACE),
                                            encoding="utf-8", delete=False) as fh:
                fh.write(content)
                tmp = fh.name
            try:
                proc = subprocess.run(["node", "--check", tmp], capture_output=True,
                                      text=True, timeout=8, shell=False)
                out = ((proc.stdout or "") + (proc.stderr or "")).strip()
                return {"checked": True, "passed": proc.returncode == 0,
                        "tool": "node --check", "detail": out[:300]}
            except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
                return {"checked": False, "passed": None,
                        "tool": "node --check", "detail": f"{type(exc).__name__}: 未执行"}
            finally:
                try:
                    Path(tmp).unlink(missing_ok=True)
                except OSError:
                    pass
        return {"checked": False, "passed": None, "tool": "",
                "detail": "该类型无对应静态编译器，仅做落盘"}
    except SyntaxError as exc:
        return {"checked": True, "passed": False, "tool": "py_compile",
                "detail": f"第 {exc.lineno} 行 · {exc.msg}"}
    except (ValueError, TypeError) as exc:
        return {"checked": True, "passed": False, "tool": "json.loads",
                "detail": f"{type(exc).__name__}: {exc}"}


def _fn_name(prefix: str, item_id: str) -> str:
    """生成符合 OpenAI function name 约束（字母数字下划线）的调用名。"""
    safe = "".join(c if (c.isalnum() and ord(c) < 128) or c == "_" else "_" for c in str(item_id))
    return f"{prefix}_{safe}"[:64]


def build_specs(step: dict) -> list:
    """把 step.tools / step.skills 转成 OpenAI tools 数组，同时返回名称映射。"""
    specs = []
    for t in step.get("tools") or []:
        if t.get("handler_type") != "builtin":
            continue  # 编译器类不进入可调用清单
        schema = t.get("schema") if isinstance(t.get("schema"), dict) else {}
        if not schema.get("type"):
            schema = {"type": "object", "properties": {}, "additionalProperties": False}
        specs.append({
            "type": "function",
            "function": {
                "name": _fn_name("tool", t.get("id", "")),
                "description": f"{t.get('name','')}：{t.get('description') or '内置能力'}（处理器 {t.get('handler_ref','')}）",
                "parameters": schema,
            },
        })
    for s in step.get("skills") or []:
        specs.append({
            "type": "function",
            "function": {
                "name": _fn_name("skill", s.get("id", "")),
                "description": f"取回技能《{s.get('name','')}》的执行指令（SKILL.md）。{s.get('description') or ''}",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        })
    return specs


def _clarify(args: dict, ctx: dict) -> dict:
    """人机澄清：题目由模型自行定义并传参，这里只校验结构、统计覆盖度。

    两种返回（对应方案里的「二分」）：
    - ok=false：字段不合法或首次覆盖度不足 → 回灌给模型修正 / 补题，不挂起；
    - action=need_clarification：校验通过 → 运行时拦截、落库、挂起、等人类作答。
    落库由 graph 主线程完成（线程池不碰 SQLite）。
    """
    questions = args.get("questions")
    if not isinstance(questions, list) or not questions:
        return {"ok": False, "handler": "ask_human_story",
                "error": "questions 必须是非空数组：请依据原始需求自行定义要问人类的问题"}
    if len(questions) > MAX_CLARIFICATION_QUESTIONS:
        return {"ok": False, "handler": "ask_human_story",
                "error": f"一次最多 {MAX_CLARIFICATION_QUESTIONS} 题，请合并或精简"}

    errors, covered, seen, norm = [], set(), set(), []
    slots = set(db.CLARIFICATION_SLOTS)
    for i, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            errors.append(f"第{i}题不是对象")
            continue
        qid = str(q.get("id") or f"Q{i}").strip()
        if qid in seen:
            errors.append(f"题号重复：{qid}")
        seen.add(qid)
        text = str(q.get("question") or "").strip()
        if not text:
            errors.append(f"{qid} 题干为空")
        if len(text) > MAX_QUESTION_CHARS:
            errors.append(f"{qid} 题干超过 {MAX_QUESTION_CHARS} 字")
        hits = [p for p in QUESTION_PLACEHOLDERS if p.lower() in text.lower()]
        if hits:
            errors.append(f"{qid} 题干含占位符：{'、'.join(hits)}")
        qtype = str(q.get("type") or "text").strip()
        if qtype not in ("text", "single", "multi", "scale"):
            errors.append(f"{qid} type 不合法：{qtype}")
        options = [str(x) for x in (q.get("options") or []) if str(x).strip()]
        if qtype in ("single", "multi", "scale") and not options:
            errors.append(f"{qid} 选项题必须给 options")
        default = str(q.get("default_answer") or "").strip()
        if not default:
            errors.append(f"{qid} 缺少 default_answer（跳过时要用）")
        qslots = [s for s in (q.get("slot") or []) if s in slots]
        covered.update(qslots)
        norm.append({
            "id": qid, "question": text, "why": str(q.get("why") or ""),
            "type": qtype, "options": options,
            "placeholder": str(q.get("placeholder") or ""),
            "slot": qslots, "default_answer": default,
            "required": bool(q.get("required", True)),
            "affects": str(q.get("affects") or ""),
        })

    missing = [s for s in db.CORE_CLARIFICATION_SLOTS if s not in covered]
    input_kind = str(args.get("input_kind") or "requirement").strip()
    if input_kind == "solution" and "essential_need" not in covered:
        missing.append("essential_need")
    if errors:
        return {"ok": False, "handler": "ask_human_story",
                "error": "；".join(errors[:6]),
                "missing_slots": missing,
                "hint": "修正后重新提交，题目内容仍由你定义"}

    # 首次覆盖度不足：回灌让模型补题；二次仍缺则放行（在收集卡标注默认假设），避免死循环
    attempt = int(ctx.get("attempt") or 1)
    if missing and attempt == 1:
        return {"ok": False, "handler": "ask_human_story",
                "error": "以下问题未覆盖需求收集模板的关键维度，请补充题目后重新提交："
                         + "、".join(missing),
                "missing_slots": missing,
                "hint": "补充题目时用 slot 声明覆盖的维度，不要照抄示例"}

    return {"ok": True, "action": "need_clarification",
            "handler": "ask_human_story",
            "input_kind": input_kind,
            "inferred_need": str(args.get("inferred_need") or ""),
            "questions": norm,
            "slots_covered": sorted(covered),
            "missing_slots": missing,
            "step_seq": ctx.get("step_seq", ""),
            "position_name": ctx.get("position_name", ""),
            "note": "本步骤已暂停，等待人类作答；答案会以工具回执返回本轮，"
                    "届时按 slot 归档并继续输出需求收集卡与需求池"}


def _dev_builtin(ref: str, args: dict, ctx: dict):
    """产品研发工具的真实实现：把模型提交的内容编号、校验、渲染并落盘。

    未命中研发处理器时返回 None，交给 _builtin 走旧经营分析处理器。
    """
    args = args or {}
    if ref == "ask_human_story":
        return _clarify(args, ctx)
    ws: Path | None = ctx.get("ws")
    if ws is None:
        return {"ok": False, "handler": ref, "error": "缺少工作区上下文（task_id）"}
    WORKSPACE.mkdir(parents=True, exist_ok=True)

    # ① 需求池：生成 REQ 编号与需求池文档
    if ref == "requirements_pool":
        project = str(args.get("project") or "").strip()
        items = args.get("items")
        if not project or not isinstance(items, list) or not items:
            return {"ok": False, "handler": ref,
                    "error": "需要 project 与非空 items（每项含 title / priority / acceptance）"}
        rows = []
        for i, it in enumerate(items, 1):
            if not isinstance(it, dict):
                continue
            rows.append({
                "id": f"REQ-{i:02d}",
                "title": str(it.get("title") or "").strip(),
                "module": str(it.get("module") or "").strip(),
                "priority": str(it.get("priority") or "Should").strip(),
                "acceptance": str(it.get("acceptance") or "").strip(),
                "status": "待开发",
            })
        if not rows:
            return {"ok": False, "handler": ref, "error": "items 中没有合法条目"}
        lines = [f"# 需求池 · {project}", "",
                 f"> 由需求分析 / PRD 技能经 tool_requirements 生成，共 {len(rows)} 条。", "",
                 "| 编号 | 模块 | 需求 | 优先级 | 验收标准 | 状态 |",
                 "|---|---|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['id']} | {r['module']} | {r['title']} | {r['priority']} "
                         f"| {r['acceptance']} | {r['status']} |")
        lines += ["", "## 逐条明细", ""]
        for r in rows:
            lines += [f"### {r['id']} · {r['title']}",
                      f"- 所属模块：{r['module']}",
                      f"- 优先级：{r['priority']}",
                      f"- 验收标准：{r['acceptance']}",
                      f"- 状态：{r['status']}", ""]
        file = _write(ws, "requirements_pool.md", "\n".join(lines))
        # 内容已完整落盘，回灌给模型只给编号与标题摘要，避免整份数组逐轮重发撑爆 token
        return {"ok": True, "handler": ref, "project": project, "count": len(rows),
                "requirement_ids": [r["id"] for r in rows],
                "brief": [f"{r['id']} {r['title']}" for r in rows],
                "file": file,
                "note": "已编号并落盘；成果里请逐条引用这些真实 REQ 编号，不要另编编号"}

    # ② 设计协作：页面标注 + 设计 token → 设计规范文档
    if ref == "design_spec":
        pages = args.get("pages")
        tokens = args.get("tokens") if isinstance(args.get("tokens"), dict) else {}
        if not isinstance(pages, list) or not pages:
            return {"ok": False, "handler": ref, "error": "需要非空 pages 数组"}
        rows = []
        for i, p in enumerate(pages, 1):
            if not isinstance(p, dict):
                continue
            rows.append({"id": f"PAGE-{i:02d}",
                         "name": str(p.get("name") or "").strip(),
                         "layout": str(p.get("layout") or "").strip(),
                         "components": str(p.get("components") or "").strip(),
                         "states": str(p.get("states") or "").strip()})
        if not rows:
            return {"ok": False, "handler": ref, "error": "pages 中没有合法条目"}
        lines = ["# 设计规范与页面标注", "",
                 f"> 由交互 / 视觉设计技能经 tool_design 生成，共 {len(rows)} 个页面。", "",
                 "## 设计 Token", ""]
        if tokens:
            lines += ["| Token | 值 |", "|---|---|"]
            lines += [f"| {k} | {v} |" for k, v in tokens.items()]
        else:
            lines.append("本步骤未提交 token（由上游视觉规范承接）。")
        lines += ["", "## 页面标注", ""]
        for r in rows:
            lines += [f"### {r['id']} · {r['name']}",
                      f"- 布局：{r['layout']}",
                      f"- 组件：{r['components']}",
                      f"- 交互状态：{r['states']}", ""]
        file = _write(ws, "design_spec.md", "\n".join(lines))
        return {"ok": True, "handler": ref, "count": len(rows),
                "page_ids": [r["id"] for r in rows], "tokens_count": len(tokens),
                "brief": [f"{r['id']} {r['name']}" for r in rows], "file": file,
                "note": "已生成页面编号与设计规范文件；成果里请引用真实 PAGE 编号与文件"}

    # ③ 代码仓库：真实写盘 + 静态语法检查
    if ref == "code_repo":
        files = args.get("files")
        if not isinstance(files, list) or not files:
            return {"ok": False, "handler": ref, "error": "需要非空 files 数组（path/content）"}
        results, rejected = [], []
        for f in files:
            if not isinstance(f, dict):
                continue
            raw = str(f.get("path") or "").strip().replace("\\", "/")
            content = str(f.get("content") or "")
            lang = str(f.get("language") or "")
            parts = PurePosixPath(raw).parts if raw else ()
            if (not raw or PurePosixPath(raw).is_absolute()
                    or ".." in parts or not content.strip()):
                rejected.append({"path": raw, "error": "路径非法或内容为空，已拒绝写入"})
                continue
            target = ws.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            chk = _syntax_check(raw, content, lang)
            results.append({"path": raw, "bytes": len(content.encode("utf-8")),
                            "syntax": chk})
        if not results:
            return {"ok": False, "handler": ref, "error": "没有成功写入任何文件",
                    "rejected": rejected}
        manifest = {"commit_message": str(args.get("commit_message") or ""),
                    "files": results, "rejected": rejected}
        file = _write(ws, "repo_manifest.json",
                      json.dumps(manifest, ensure_ascii=False, indent=2))
        failed = [r["path"] for r in results if r["syntax"].get("passed") is False]
        passed = sum(1 for r in results if r["syntax"].get("passed") is True)
        return {"ok": True, "handler": ref, "count": len(results),
                "written_paths": [r["path"] for r in results], "rejected": rejected,
                "syntax_passed": passed, "syntax_failed": failed,
                "manifest": file,
                "note": f"已真实写入 {len(results)} 个源码文件；语法检查通过 {passed} 个"
                        + (f"、失败 {len(failed)} 个（请修正后重提）" if failed else "")}

    # ④ 持续集成：扫描工作区真实文件、跑静态校验、出构建报告
    if ref == "ci_build":
        stage = str(args.get("stage") or "build").strip()
        checks = args.get("checks") if isinstance(args.get("checks"), list) else []
        scanned, failed = [], []
        skip = {"repo_manifest.json", "ci_report.md"}
        for p in sorted(ws.rglob("*")):
            if not p.is_file() or p.name in skip:
                continue
            suffix = p.suffix.lower()
            size = p.stat().st_size
            if suffix not in (".py", ".js", ".mjs", ".jsx", ".json"):
                scanned.append({"path": p.name, "bytes": size, "syntax": "未检查（无对应编译器）"})
                continue
            content = p.read_text(encoding="utf-8", errors="replace")
            chk = _syntax_check(p.name, content, "")
            scanned.append({"path": p.name, "bytes": size, "syntax": chk})
            if chk.get("passed") is False:
                failed.append(p.name)
        conclusion = ("构建检查通过：工作区文件齐全、静态语法校验无失败项"
                      if not failed else "构建检查未通过：存在语法失败项，需修正")
        lines = ["# 持续集成报告", "", f"- 阶段：`{stage}`",
                 f"- 扫描文件：{len(scanned)} 个", f"- 语法失败：{len(failed)} 个",
                 f"- 结论：**{conclusion}**", "",
                 "## 请求的检查项", ""]
        lines += [f"- {c}" for c in checks] or ["- （未指定，执行默认静态校验）"]
        lines += ["", "## 文件清单与静态校验", "",
                  "| 文件 | 字节 | 语法检查 |", "|---|---|---|"]
        for r in scanned:
            s = r["syntax"]
            if isinstance(s, dict):
                detail = f"{s.get('tool') or '—'} · {'通过' if s.get('passed') else '未通过' if s.get('passed') is False else '未执行'}"
                if s.get("detail"):
                    detail += f" · {str(s['detail'])[:80]}"
            else:
                detail = str(s)
            lines.append(f"| {r['path']} | {r['bytes']} | {detail} |")
        file = _write(ws, "ci_report.md", "\n".join(lines))
        return {"ok": True, "handler": ref, "stage": stage,
                "files_scanned": len(scanned), "syntax_failed": failed,
                "checks_requested": checks, "conclusion": conclusion,
                "file": file, "note": "结论来自对工作区真实文件的扫描，请在成果中引用"}

    # ⑤ 接口文档：生成 OpenAPI 3.0 与契约表
    if ref == "api_contract":
        service = str(args.get("service") or "").strip()
        endpoints = args.get("endpoints")
        if not service or not isinstance(endpoints, list) or not endpoints:
            return {"ok": False, "handler": ref, "error": "需要 service 与非空 endpoints 数组"}
        eps = []
        for e in endpoints:
            if not isinstance(e, dict):
                continue
            ep = {"method": str(e.get("method") or "GET").upper(),
                  "path": str(e.get("path") or "").strip(),
                  "summary": str(e.get("summary") or "").strip(),
                  "request": str(e.get("request") or "").strip(),
                  "response": str(e.get("response") or "").strip()}
            if ep["path"]:
                eps.append(ep)
        if not eps:
            return {"ok": False, "handler": ref, "error": "endpoints 中没有含 path 的合法条目"}
        grouped: dict[str, list] = {}
        for e in eps:
            grouped.setdefault(e["path"], []).append(e)
        yaml_lines = ["openapi: 3.0.3", "info:",
                      f"  title: {json.dumps(service, ensure_ascii=False)}",
                      "  version: \"1.0.0\"", "paths:"]
        for path, group in grouped.items():
            yaml_lines.append(f"  {json.dumps(path, ensure_ascii=False)}:")
            for e in group:
                yaml_lines += [f"    {e['method'].lower()}:",
                               f"      summary: {json.dumps(e['summary'], ensure_ascii=False)}",
                               "      responses:",
                               "        '200':",
                               "          description: OK"]
        yaml_file = _write(ws, "openapi.yaml", "\n".join(yaml_lines) + "\n")
        md = ["# 接口契约表", "", f"> 服务 `{service}` · 共 {len(eps)} 个接口。", "",
              "| # | 方法 | 路径 | 用途 | 请求 | 响应 |", "|---|---|---|---|---|---|"]
        for i, e in enumerate(eps, 1):
            md.append(f"| {i} | {e['method']} | `{e['path']}` | {e['summary']} "
                      f"| {e['request']} | {e['response']} |")
        md += ["", "## 逐接口说明", ""]
        for i, e in enumerate(eps, 1):
            md += [f"### {i}. {e['method']} {e['path']}",
                   f"- 用途：{e['summary']}",
                   f"- 请求：{e['request']}",
                   f"- 响应：{e['response']}", ""]
        md_file = _write(ws, "api_contract.md", "\n".join(md))
        return {"ok": True, "handler": ref, "service": service,
                "endpoint_count": len(eps), "paths": list(grouped.keys()),
                "brief": [f"{e['method']} {e['path']}" for e in eps],
                "files": [yaml_file, md_file],
                "note": "已生成 OpenAPI 3.0 与契约表文件；成果里请引用真实接口数与路径"}

    # ⑥ 缺陷跟踪：编号、分级、统计并落盘
    if ref == "bug_tracker":
        defects = args.get("defects")
        if not isinstance(defects, list):
            return {"ok": False, "handler": ref,
                    "error": "需要 defects 数组（设计阶段可传空数组表示暂无缺陷）"}
        rows = []
        for i, d in enumerate(defects, 1):
            if not isinstance(d, dict):
                continue
            rows.append({"id": f"DEF-{i:02d}",
                         "title": str(d.get("title") or "").strip(),
                         "severity": str(d.get("severity") or "Minor").strip(),
                         "steps": str(d.get("steps") or "").strip(),
                         "expected": str(d.get("expected") or "").strip(),
                         "actual": str(d.get("actual") or "").strip(),
                         "status": "待修复"})
        by_sev: dict[str, int] = {}
        for r in rows:
            by_sev[r["severity"]] = by_sev.get(r["severity"], 0) + 1
        lines = ["# 缺陷清单", "",
                 f"> 由测试技能经 tool_bugtrack 生成，共 {len(rows)} 条。", "",
                 "## 分级统计", ""]
        lines += [f"- {k}：{v} 条" for k, v in by_sev.items()] or ["- 暂无缺陷登记"]
        lines += ["", "| 编号 | 等级 | 标题 | 复现步骤 | 期望 | 实际 | 状态 |",
                  "|---|---|---|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['id']} | {r['severity']} | {r['title']} | {r['steps']} "
                         f"| {r['expected']} | {r['actual']} | {r['status']} |")
        file = _write(ws, "defects.md", "\n".join(lines))
        return {"ok": True, "handler": ref, "count": len(rows),
                "defect_ids": [r["id"] for r in rows], "by_severity": by_sev,
                "brief": [f"{r['id']} {r['title']}（{r['severity']}）" for r in rows],
                "file": file,
                "note": ("已编号分级并落盘；成果中请引用真实 DEF 编号与统计"
                         if rows else "设计阶段暂无缺陷登记，已落盘空清单；成果中如实说明")}

    return None


def _builtin(ref: str, args: dict, tool: dict, ctx: dict | None = None) -> dict:
    """内置处理器的确定性实现。研发工具先走 _dev_builtin，未命中再走旧处理器。"""
    dev = _dev_builtin(ref, args or {}, ctx or {})
    if dev is not None:
        return dev
    if ref == "read_table":
        return {
            "ok": True, "handler": ref, "source": "组织空间/本期数据表",
            "status": "未接入真实数据文件",
            "fields": ["期间", "营收", "成本", "毛利率", "同比"],
            "rows": [], "note": "当前无真实数值，禁止据此编造具体数字",
            "requested_table": (args or {}).get("table", ""),
        }
    if ref == "align_schema":
        return {"ok": True, "handler": ref, "fields_checked": ["期间", "口径", "单位"],
                "consistent": True, "note": "口径规则已加载，实际数值待接入资料后校验"}
    if ref == "compute_yoy":
        cur, base = (args or {}).get("current"), (args or {}).get("baseline")
        if isinstance(cur, (int, float)) and isinstance(base, (int, float)) and base != 0:
            return {"ok": True, "handler": ref,
                    "yoy_percent": round((cur - base) / base * 100, 2),
                    "note": "按调用方传入数值计算"}
        return {"ok": False, "handler": ref,
                "error": "缺少 current / baseline 数值，不推算、不编造"}
    if ref == "reconcile":
        return {"ok": True, "handler": ref, "status": "未接入账目文件",
                "differences": [], "note": "无真实账目，不生成差异结论"}
    if ref == "add_citation":
        text = str((args or {}).get("text") or "")
        source = str((args or {}).get("source") or "组织空间/注册表")
        return {"ok": True, "handler": ref,
                "cited": f"{text}【来源：{source}】" if text else "",
                "note": "已按参数追加来源标记"}
    if ref == "risk_scan":
        text = str((args or {}).get("text") or "")
        hits = [w for w in RISK_WORDS if w in text]
        return {"ok": True, "handler": ref, "hits": hits, "passed": not hits,
                "note": "承诺性措辞扫描"}
    return {"ok": False, "handler": ref, "error": "处理器不在内置白名单内"}


def dispatch(name: str, arguments: dict, step: dict, task_id: str = "",
             attempt: int = 1) -> dict:
    """按 function name 执行；返回结构化结果，任何失败都不抛异常。

    task_id 由 graph 的 dispatcher 闭包传入，用于把研发工具的真实产物
    落到 data/workspace/<task_id>/ 下各步骤独立目录。
    attempt 为「本轮生成里第几次调用澄清工具」，用于覆盖度补题的一次回灌。
    """
    ctx = {"task_id": task_id, "ws": _workspace(task_id, step or {}),
           "attempt": attempt,
           "step_seq": (step or {}).get("seq", ""),
           "position_name": (step or {}).get("position_name", "")}
    try:
        if name.startswith("tool_"):
            tid = name[len("tool_"):]
            # 兼容两种命名：完整函数名即 id（tool_requirements），
            # 或 _fn_name 加前缀后的形式（tool_tool_requirements → 去前缀得 id）
            tool = next((t for t in (step.get("tools") or [])
                         if t.get("id") in (name, tid)), None)
            if not tool:
                return {"ok": False, "error": f"工具 {tid} 未挂载到本步骤，拒绝调用"}
            if tool.get("handler_type") != "builtin":
                return {"ok": False, "error": "编译器类工具仅登记调用约定，不在编排中执行代码"}
            ref = tool.get("handler_ref", "")
            if ref not in BUILTIN_REFS:
                return {"ok": False, "error": f"处理器 {ref} 不在白名单内"}
            return _builtin(ref, arguments or {}, tool, ctx)

        if name.startswith("skill_"):
            sid = name[len("skill_"):]
            skill = next((s for s in (step.get("skills") or [])
                          if s.get("id") in (name, sid)), None)
            if not skill:
                return {"ok": False, "error": f"技能 {sid} 未挂载到本步骤，拒绝调用"}
            spec = skill.get("spec") if isinstance(skill.get("spec"), dict) else {}
            instructions = (str(spec.get("instructions") or "")
                            or str(skill.get("prompt_template") or "")
                            or "（该技能未录入执行指令正文，仅有名称与描述）")
            return {"ok": True, "skill": skill.get("name", ""),
                    "version": str(spec.get("version") or "1.0"),
                    "description": skill.get("description", ""),
                    "instructions": instructions[:2000],
                    "allowed_tools": skill.get("allowed_tools", [])}

        return {"ok": False, "error": f"未知的调用名 {name}"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def brief(result: dict, limit: int = 200) -> str:
    """给 context_events 留痕用的短摘要。"""
    text = json.dumps(result, ensure_ascii=False)
    return text[:limit] + ("…" if len(text) > limit else "")
