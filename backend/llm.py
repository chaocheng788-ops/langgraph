"""模型调用层。

默认 mock 模式：零配置即可跑通完整编排，便于验证架构。
设置 LLM_MODE=openai + LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 可接真实模型。

在需求里加入「【演示驳回】」可让生成结果包含承诺性措辞，用于验证质量守卫的驳回链路。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv():
    """从项目根目录 .env 读取配置；系统环境变量优先级更高，方便部署时覆盖。"""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and not os.environ.get(key):
            os.environ[key] = value


_load_dotenv()

LAST_ERROR = ""  # 最近一次真实模型调用失败的原因，供 /api/health 排查
USAGE_LOG = []   # 每次模型调用的 token 用量与耗时（可观测性）
_local = threading.local()  # 线程池并发时区分当前调用的岗位上下文


def agent_label(kind: str) -> str:
    """把一次模型调用标注成具体的 Agent / 岗位，供可观测报告展示。"""
    if kind == "plan":
        return "规划 Agent"
    if kind == "evaluate":
        return "评估 Agent"
    if kind == "route":
        return "路由 Agent · 意图识别"
    if kind == "answer":
        return "问答 Agent · 不进编排图"
    if kind == "generate":
        name = (getattr(_local, "position_name", "")
                or getattr(_local, "position_id", "") or "通用岗位")
        seq = getattr(_local, "step_seq", "")
        return f"生成 Agent · {name}" + (f"（步骤 {seq}）" if seq != "" else "")
    return kind or "模型调用"


def _set_error(message: str):
    global LAST_ERROR
    LAST_ERROR = str(message)[:300]


def _is_quota_error(exc: BaseException) -> bool:
    """只有明确的额度 / 鉴权失败才不允许回退，必须让任务显式失败。

    注意：网关对并发大请求也会返回裸的「HTTP 403: Forbidden」，那不是额度问题；
    早期版本把任何 403 都算致命，导致一个偶发限流就把整个岗位打成「执行失败」。
    """
    text = str(exc).lower()
    return any(k in text for k in (
        "allocationquota", "free quota exhausted", "insufficient_quota",
        "quota exhausted", "access denied", "invalid api-key",
        "authentication", "unauthorized",
    ))


def model_configured() -> bool:
    return bool(LLM_MODE == "openai" and LLM_BASE_URL and LLM_API_KEY and LLM_MODEL)


LLM_MODE = os.getenv("LLM_MODE", "mock").lower()
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
DEMO_REJECT_FLAG = "【演示驳回】"
MAX_TOOL_ROUNDS = 3  # 生成节点里「取技能指令 → 提交工具 → 收口产出」，末轮不带 tools


def _mock_plan(positions):
    """本地演示也走动态调度：前两岗无依赖（同批并行），其后按依赖链排队。"""
    chosen = positions[:8] if positions else []
    steps = []
    for idx, p in enumerate(chosen, start=1):
        if idx <= 2:
            deps = []
        elif idx == 3:
            deps = [1, 2] if len(chosen) >= 2 else [1]
        else:
            deps = [idx - 1]
        steps.append({
            "seq": idx,
            "position_id": p["id"],
            "title": f"步骤 {idx} · {p['name']}交付《{p['deliverable']}》",
            "instruction": (
                f"职责：{p['responsibility']}；"
                f"交付物：{p['deliverable']}；"
                f"边界：{p.get('boundary', '')}"
            ),
            "depends_on": deps,
        })
    if not steps:
        steps = [{
            "seq": 1, "position_id": None,
            "title": "步骤 1 · 通用交付",
            "instruction": "按需求产出结构化结论",
            "depends_on": [],
        }]
    return {"steps": steps}


def _mock_generate(step, requirement, feedback, seq):
    title = step.get("title", f"步骤 {seq}")
    instruction = step.get("instruction", "")
    risk_line = (
        "本方案保证 100% 达成，无条件承诺结果，风险由我方全额承担。"
        if DEMO_REJECT_FLAG in requirement else
        "风险：数据口径变更可能影响结论，需在下期复核。"
    )
    note = f"（第 {seq} 次生成，已按驳回意见修订：{feedback}）" if feedback else ""
    cap = step.get("capability_summary", "")
    cap_line = f"能力配置：{cap}。来源：组织空间/注册表。\n" if cap else ""
    return {"content": (
        f"## {title}{note}\n"
        f"结论：基于本期数据表完成该岗位职责范围内的整理与判断。来源：组织空间/本期数据表。\n"
        f"{risk_line} 来源：组织空间/口径说明。\n"
        f"建议：延续现有口径并在下期复核差异。来源：组织空间/历史任务轨迹。\n"
        f"执行说明：{instruction}\n"
        f"{cap_line}"
    )}


def _mock_evaluate(content):
    findings = []
    if "结论" not in content:
        findings.append("缺少结论章节")
    if "来源" not in content:
        findings.append("存在未标注来源的断言")
    if "【执行失败】" in content:
        findings.append("存在岗位执行失败，不允许部分交付")
    return {"verdict": "pass" if not findings else "fail", "findings": findings}


def _mock(kind, *, requirement="", positions=None, step=None,
          context="", feedback="", criteria=None, seq=1, content=""):
    if kind == "plan":
        return _mock_plan(positions or [])
    if kind == "generate":
        return _mock_generate(step or {}, requirement, feedback, seq)
    if kind == "evaluate":
        return _mock_evaluate(content)
    if kind == "route":
        return {"intent": "new_task", "target_step_ids": [],
                "reason": "mock 模式默认按全新任务处理", "confidence": 0.0, "_mock": True}
    if kind == "answer":
        return {"answer": "（mock 模式）请接入真实模型后再提问。",
                "cited": "", "_mock": True}
    return {}


def _chat(payload: dict) -> dict:
    """发一次 chat/completions，返回完整 message（含可能的 tool_calls）。"""
    req = urllib.request.Request(
        LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LLM_API_KEY}",
        },
        method="POST",
    )
    started = time.time()
    last_err = None
    for attempt in range(2):
        try:
            # 300s：大源码生成实测可能超过 180s；保留 1 次重试，最坏 600s 后交给上层降级
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            # 4xx/5xx（含 429 限流）直接抛出，不重试，避免无意义重试放大额度消耗
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from None
        except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
            # 网络超时/连接抖动：退避重试 1 次
            last_err = exc
            if attempt < 1:
                time.sleep(2)
                continue
            raise
    choice = data["choices"][0]
    msg = dict(choice.get("message") or {})
    usage = data.get("usage") or {}
    USAGE_LOG.append({
        "ts": started,
        "elapsed_ms": round((time.time() - started) * 1000, 1),
        "kind": getattr(_local, "kind", ""),
        "agent": agent_label(getattr(_local, "kind", "")),
        "position_id": getattr(_local, "position_id", ""),
        "position_name": getattr(_local, "position_name", ""),
        "step_seq": getattr(_local, "step_seq", ""),
        "step_title": getattr(_local, "step_title", ""),
        "layer": getattr(_local, "layer", ""),
        "model": data.get("model", LLM_MODEL),
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
        "usage_details": usage,
        "finish_reason": choice.get("finish_reason"),
        "tool_call_count": len(msg.get("tool_calls") or []),
        "has_tools": "tools" in payload,
        "request_chars": len(json.dumps(payload, ensure_ascii=False)),
        "response_chars": len(json.dumps(msg, ensure_ascii=False)),
    })
    msg["_usage"] = usage
    msg["_finish_reason"] = choice.get("finish_reason")
    return msg


def _openai_compatible(system: str, prompt: str) -> str:
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    return _chat(payload).get("content") or ""


def _parse_json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def _recover_content_text(raw: str):
    """模型返回了 {\"content\":\"...\"} 外壳、但正文里有未转义字符导致 JSON 解析失败时，
    把正文剥出来，避免交付物里混进一层 JSON 外壳。剥不出就返回 None，由调用方用原文。
    """
    s = (raw or "").strip()
    if not s.startswith("{"):
        return None
    key = s.find('"content"')
    if key < 0:
        return None
    colon = s.find(":", key)
    q = s.find('"', colon + 1) if colon >= 0 else -1
    end = s.rfind('"')
    if q < 0 or end <= q:
        return None
    body = s[q + 1:end]
    try:
        return json.loads('"' + body + '"')
    except (TypeError, ValueError):
        return (body.replace("\\n", "\n").replace('\\"', '"')
                .replace("\\\\", "\\"))


def complete(kind: str, *, requirement="", positions=None, step=None,
             context="", feedback="", criteria=None, seq=1, content="",
             tools=None, dispatcher=None, payload=None, system_override=None) -> dict:
    """统一入口。传 tools + dispatcher 时走「模型 → 工具 → 回灌 → 模型」多轮回路。

    返回值里 `_tool_trace` 是内部保留键，记录每次调用的 name / arguments / result，
    由 graph 取出写进 context_events，不进入成果内容。
    """
    # 线程本地：让 _chat / 观测钩子知道这次调用属于哪个岗位、哪个步骤
    step_info = step or {}
    _local.kind = kind
    _local.position_id = step_info.get("position_id", "")
    _local.position_name = step_info.get("position_name", "")
    _local.step_seq = step_info.get("seq", "")
    _local.step_title = step_info.get("title", "")
    _local.layer = step_info.get("layer", "")
    fallback = _mock(kind, requirement=requirement, positions=positions, step=step,
                     context=context, feedback=feedback, criteria=criteria,
                     seq=seq, content=content)
    if LLM_MODE != "openai" or not (LLM_BASE_URL and LLM_API_KEY and LLM_MODEL):
        return fallback

    systems = {
        "plan": (
            "你是规划 Agent。把需求拆成步骤并分派岗位，只返回 JSON："
            '{"steps":[{"seq":1,"position_id":"...","title":"...","instruction":"...","depends_on":[]}]}。'
            "规则：① seq 从 1 连续编号；② depends_on 填【本步骤必须等待哪些步骤完成】的 seq 数组，"
            "只有本步骤确实要用到那一步的产出时才填；完全不需要等就填 []；"
            "③ 依据需求里的先后顺序和岗位编制里的职责/交付物关系判断，"
            "例如「核对」要等「取数」、「写报告」要等「分析结论」；"
            "④ 没有任何依赖信息的步骤一律按串行写（第 n 步 depends_on 填 [n-1]），不要猜测并行；"
            "⑤ 不得引用不存在的 seq，不得出现循环等待；⑥ position_id 必须取自 positions 里的 id；"
            "⑦ 只返回上述 JSON，不要解释。"
        ),
        "generate": (
            "你是「生成 Agent」，代表虚拟产品研发团队中的某个岗位，完成本步骤的真实交付。"
            "【技能指令】本 system 末尾已附本岗位技能的执行指令（SKILL.md 方法书），"
            "直接照它执行，无需再调用 skill_* 函数取回——把调用轮次留给真正要落盘的工具。"
            "【调用顺序】① 第 1 轮就调用挂载的 tool_* 函数，把真实内容作为参数提交，"
            "工具会编号、校验、渲染并写入工作区文件；② 工具返回 ok=false 时按 error 修正后重提一次，"
            "不得假装已提交；③ 拿到工具返回后只返回 JSON：{\"content\":\"...\"}。"
            "【内容要求】交付本岗位职责范围内具体、可用的产物：产品经理写真实需求条目与验收标准、"
            "UI 设计师写页面清单与设计标注、后端写接口定义与数据模型 DDL、前端写组件与页面源码、"
            "技术经理写评审意见与排期、测试写用例与缺陷。方案、设计、代码、用例属于「本次创造的方案」，"
            "不属于编造既有事实，必须写具体（真实字段名、接口路径、组件名、用例编号、token 取值），"
            "不要只写方法论或框架，也不要输出「待补资料清单」这类空泛内容。"
            "【源码规模】提交 tool_repo 的源码文件时，每个文件控制在 50 行以内、最多 3 个文件，"
            "聚焦核心逻辑与真实字段 / 接口路径，省略重复样板；避免超长请求导致网关超时或限流。"
            "【总量约束】工具参数只提交核心条目（需求 / 页面 / 接口 / 文件各不超过 6 项），"
            "成果正文控制在 1500 字以内；优先保证一次调用成功，不要追求面面俱到。"
            "【禁止】不得出现 TODO / TBD / XXX / 待填写 / lorem ipsum / 【占位符】等占位符；"
            "本期范围外的内容用完整句子写成「本期不纳入，列入后续迭代」。"
            "不得编造真实世界的业务事实（营收、用户量、已上线结论等）；确需示例数值时标注「示例值」。"
            "【上下文】只依据 step.upstream_results（上游已交付产出）、工具返回、需求原文与岗位职责工作；"
            "同一批并行的其他岗位产出你看不到，不得假设其内容。"
            "【成果结构】必须包含五段：① 交付内容（具体产物正文，逐条引用工具返回的真实编号与文件清单）"
            "② 结论 ③ 风险 ④ 建议 ⑤ 来源与依据（写明依据来自需求原文、上游步骤编号、技能指令、"
            "工具返回，至少出现两处「来源」字样）。"
        ),
        "evaluate": (
            "你是评估 Agent，只做四类硬性验收，只返回 JSON："
            '{"verdict":"pass|fail","findings":["中文一句话", ...]}，findings 必须是字符串数组，'
            "pass 时为空数组。四类硬性问题：① 编造真实世界的既定事实（营收 / 用户量 / 已上线结论），"
            "或把「示例值」当作事实 ② 成果中出现 TODO / TBD / XXX / 占位符 "
            "③ 缺少 结论 / 风险 / 建议 结构或来源标注 ④ 成果中出现【执行失败】标记。"
            "本系统是产品研发团队：需求条目、页面标注、接口契约、源码、测试用例都是「本次方案设计」，"
            "属于合格交付物，不得因「不是既有事实」或「未接真实运行环境」判 fail。"
            "不要做跨步骤编号一致性、代码能否真实运行、措辞细节等深度审计——那属于人工验收范围，"
            "上述四类之外一律判 pass。"
        ),
    }
    # 路由 / 问答等新入口可自带结构化报文；不传时仍走编排链固定的 7 键外壳
    system = system_override if system_override is not None else systems.get(kind, "")
    # 生成节点：把本岗位挂载技能的 SKILL.md 执行指令一次性注入 system。
    # 模型不必再花一轮 function calling 去取回，单岗位通常 2 轮即可完成
    # （第 1 轮提交工具 → 第 2 轮产出成果），显著减少调用与 messages 重发。
    if (kind == "generate" and system_override is None
            and isinstance(step, dict) and step.get("skills")):
        blocks = []
        for s in step["skills"]:
            if not isinstance(s, dict):
                continue
            spec = s.get("spec") if isinstance(s.get("spec"), dict) else {}
            ins = str(spec.get("instructions") or s.get("prompt_template") or "").strip()
            if ins:
                blocks.append(f"### 技能《{s.get('name', '')}》执行指令\n{ins}")
        if blocks:
            system += ("\n\n【本岗位技能执行指令（已取回，无需再调用 skill_* 函数）】\n"
                       + "\n\n".join(blocks))
    if payload is not None:
        prompt = json.dumps(payload, ensure_ascii=False)
    else:
        # 技能指令正文 / 工具内部 config 只给 dispatcher 用，不放进提示词：
        # 它们每轮都会随 messages 重发，去掉可显著降低 token 消耗。
        prompt_step = step or {}
        if isinstance(prompt_step, dict):
            prompt_step = dict(prompt_step)
            if prompt_step.get("skills"):
                prompt_step["skills"] = [
                    {"id": s.get("id"), "name": s.get("name"),
                     "description": s.get("description", "")}
                    for s in prompt_step["skills"] if isinstance(s, dict)
                ]
            if prompt_step.get("tools"):
                prompt_step["tools"] = [
                    {k: v for k, v in t.items() if k != "config"}
                    for t in prompt_step["tools"] if isinstance(t, dict)
                ]
        prompt = json.dumps({
            "requirement": requirement,
            "positions": positions or [],
            "step": prompt_step,
            "context": context,
            "feedback": feedback,
            "criteria": criteria or [],
            "content": content,
        }, ensure_ascii=False)

    # 规划 / 评估：单轮，行为与之前完全一致
    if not tools or dispatcher is None:
        try:
            parsed = _parse_json(_openai_compatible(system, prompt))
            if isinstance(parsed, dict) and parsed:
                _set_error("")
                return parsed
            _set_error("模型返回无法解析为 JSON，已回退到 mock")
        except Exception as exc:
            _set_error(f"{type(exc).__name__}: {exc}")
            if _is_quota_error(exc):
                raise  # 交给 run_task 标记为 rejected，不伪装成成功
        fallback["_fallback"] = True
        return fallback

    # 生成：工具回路
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    trace = []
    clarify_attempts = 0
    for round_no in range(1, MAX_TOOL_ROUNDS + 1):
        last_round = round_no == MAX_TOOL_ROUNDS
        # 最后一轮撤掉 tools 并追加收口指令，保证一定产出成果 JSON，不再空转
        round_messages = messages if not last_round else messages + [{
            "role": "system",
            "content": "工具调用轮次已用完。现在只返回 JSON：{\"content\":\"...\"}，"
                       "把本岗位的真实交付内容写进 content，包含「交付内容 / 结论 / 风险 / 建议 / "
                       "来源与依据」五段，逐条引用已拿到的工具返回编号与文件清单；"
                       "不要解释、不要调用工具、不要写任何占位符。",
        }]
        payload = {
            "model": LLM_MODEL,
            "messages": round_messages,
            "temperature": 0.2,
        }
        if not last_round:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            msg = _chat(payload)
        except Exception as exc:
            if _is_quota_error(exc):
                _set_error(f"配额 / 鉴权失败，不使用本地假数据顶替：{exc}")
                raise
            # 网关 / 超时 / 模型不支持 tools：重置成干净的 system+user 单轮，
            # 让模型直接依据需求与已注入的技能指令写出真实成果。
            # 不复用 round_messages —— 它可能停在「assistant(tool_calls) 无回执」的
            # 半截状态，也避免把大段工具报文再发一遍导致二次超时。
            _set_error(f"tools 请求失败，已降级单轮：{exc}")
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
            payload["messages"] = [
                messages[0], messages[1],
                {"role": "system", "content":
                 "工具通道本次不可用。请直接依据需求、岗位职责与 system 中已给出的技能执行指令，"
                 "写出本岗位完整、具体的交付内容（含 交付内容 / 结论 / 风险 / 建议 / 来源与依据 五段），"
                 "不要声称已调用工具、不要写占位符，只返回 JSON：{\"content\":\"...\"}。"},
            ]
            try:
                msg = _chat(payload)
            except Exception as exc2:
                _set_error(f"{type(exc2).__name__}: {exc2}")
                if _is_quota_error(exc2):
                    raise
                fallback["_tool_trace"] = trace
                fallback["_fallback"] = True
                return fallback

        calls = msg.get("tool_calls") or []
        if calls:
            # 只回灌标准字段，不带 reasoning_content 等模型私有字段
            std_calls = [{
                "id": c.get("id"), "type": "function",
                "function": {
                    "name": (c.get("function") or {}).get("name", ""),
                    "arguments": (c.get("function") or {}).get("arguments", "{}"),
                },
            } for c in calls]
            messages.append({
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": std_calls,
            })
            batch = []
            for call in std_calls:
                fn = call.get("function") or {}
                name = fn.get("name", "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                # 澄清工具按「本轮第几次调用」计数，用于覆盖度补题的一次回灌
                clar_attempt = 1
                if "ask_story" in name:
                    clarify_attempts += 1
                    clar_attempt = clarify_attempts
                try:
                    result = dispatcher(name, args, clar_attempt)
                except TypeError:
                    result = dispatcher(name, args)
                except Exception as exc:
                    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                batch.append((call, name, args, result))
                trace.append({
                    "round": round_no, "name": name, "arguments": args,
                    "result": result, "tool_call_id": call.get("id"),
                })

            pending = [b for b in batch
                       if isinstance(b[3], dict)
                       and b[3].get("action") == "need_clarification"]
            if pending:
                if len(std_calls) > 1:
                    # 澄清必须单独调用：把该回执改成校验失败，让模型重新单独提交
                    pend_result = pending[0][3]
                    for call, name, args, result in batch:
                        back = ({"ok": False, "error":
                                 "澄清工具必须单独调用：请重新单独提交问题，不要与其他工具同轮"}
                                if result is pend_result else result)
                        messages.append({
                            "role": "tool", "tool_call_id": call.get("id"),
                            "content": json.dumps(back, ensure_ascii=False),
                        })
                    continue
                call, name, args, result = pending[0]
                out = dict(result)
                out["tool_call_id"] = call.get("id") or ""
                # 不回灌、不 continue、不进末轮收口 —— 流程在此停机
                return {
                    "_clarification": out,
                    "_messages_snapshot": messages,
                    "_resume_step": step or {},
                    "_tool_trace": trace,
                }

            for call, name, args, result in batch:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "content": json.dumps(result, ensure_ascii=False),
                })
            continue

        raw = msg.get("content") or ""
        parsed = _parse_json(raw)
        if isinstance(parsed, dict) and parsed and "content" in parsed:
            parsed["_tool_trace"] = trace
            _set_error("")
            return parsed
        if isinstance(parsed, dict) and parsed:
            # 是合法 JSON 但不是约定格式，转成正文而不是丢掉
            out = {"content": json.dumps(parsed, ensure_ascii=False),
                   "_tool_trace": trace, "_recovered": True}
            _set_error("模型返回 JSON 但缺少 content 字段，已按原文包装")
            return out
        if raw.strip():
            # 模型其实写了成果，只是没包成合法 JSON —— 尽量剥掉 {"content":...} 外壳，
            # 用模型原文，绝不用本地假数据顶替
            text = _recover_content_text(raw) or raw
            out = {"content": text, "_tool_trace": trace, "_recovered": True}
            _set_error("模型返回非 JSON 文本，已按纯文本采用（未使用 mock）")
            return out
        _set_error("工具回路最后一轮无内容，已回退到 mock")
        break

    fallback["_tool_trace"] = trace
    fallback["_fallback"] = True
    return fallback


def resume_generate(messages, tool_message, *, tools=None, dispatcher=None,
                    step=None, rounds=None) -> dict:
    """人机澄清恢复：以挂起时保存的 messages 快照为初始上下文，追加答案回执，
    继续同一轮生成回路。不重建 system / user 提示词，所以模型「接着刚才那一轮」写。

    tools 由调用方传入并已过滤掉 ask_human_story，避免恢复后再次挂起。
    任何失败都如实返回 _resume_failed，绝不用本地 mock 顶替。
    """
    step_info = step or {}
    _local.kind = "generate"
    _local.position_id = step_info.get("position_id", "")
    _local.position_name = step_info.get("position_name", "")
    _local.step_seq = step_info.get("seq", "")
    _local.step_title = step_info.get("title", "")
    _local.layer = step_info.get("layer", "")

    msgs = [dict(m) for m in (messages or [])] + [tool_message]
    trace = []
    total = rounds or MAX_TOOL_ROUNDS
    for round_no in range(1, total + 1):
        last = round_no == total
        round_messages = msgs if not last else msgs + [{
            "role": "system",
            "content": "现在只返回 JSON：{\"content\":\"...\"}，把本岗位的真实交付内容写进 content，"
                       "包含「交付内容 / 结论 / 风险 / 建议 / 来源与依据」五段，"
                       "并逐条引用人类澄清 Q# 与工具返回的真实编号；"
                       "不要解释、不要调用工具、不要写任何占位符。",
        }]
        payload = {"model": LLM_MODEL, "messages": round_messages, "temperature": 0.2}
        if not last and tools and dispatcher is not None:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            msg = _chat(payload)
        except Exception as exc:
            _set_error(f"澄清恢复调用失败：{type(exc).__name__}: {exc}")
            if _is_quota_error(exc):
                raise
            return {"content": "", "_tool_trace": trace, "_resume_failed": True}

        calls = msg.get("tool_calls") or []
        if calls and not last:
            std_calls = [{
                "id": c.get("id"), "type": "function",
                "function": {
                    "name": (c.get("function") or {}).get("name", ""),
                    "arguments": (c.get("function") or {}).get("arguments", "{}"),
                },
            } for c in calls]
            msgs.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": std_calls})
            for call in std_calls:
                fn = call.get("function") or {}
                name = fn.get("name", "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                try:
                    result = dispatcher(name, args, 1)
                except TypeError:
                    result = dispatcher(name, args)
                except Exception as exc:
                    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                if isinstance(result, dict) and result.get("action") == "need_clarification":
                    result = {"ok": False, "error": "澄清轮次已用完，请直接依据已有答案产出成果"}
                trace.append({"round": round_no, "name": name, "arguments": args,
                              "result": result, "tool_call_id": call.get("id")})
                msgs.append({"role": "tool", "tool_call_id": call.get("id"),
                             "content": json.dumps(result, ensure_ascii=False)})
            continue

        raw = msg.get("content") or ""
        parsed = _parse_json(raw)
        if isinstance(parsed, dict) and parsed and "content" in parsed:
            parsed["_tool_trace"] = trace
            _set_error("")
            return parsed
        if isinstance(parsed, dict) and parsed:
            return {"content": json.dumps(parsed, ensure_ascii=False),
                    "_tool_trace": trace, "_recovered": True}
        if raw.strip():
            return {"content": _recover_content_text(raw) or raw,
                    "_tool_trace": trace, "_recovered": True}
    return {"content": "", "_tool_trace": trace, "_resume_failed": True}
