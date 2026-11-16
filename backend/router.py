"""对话入口的意图路由（第二轮及以后）。

设计要点：
  - 标签体系是预设的、有限枚举，放在 system 提示词里，用 XML 区块做结构化分隔；
  - 本次输入（用户原话、上一轮成果摘要、已有步骤、UI 上下文）放 user，封装成 JSON；
  - 模型只返回 output_schema 里的 JSON，绝不返回 XML 或自由文本；
  - 所有返回都经 normalize() 校验：标签白名单、目标步骤存在性、置信度裁剪；
    解析失败 / 标签非法 / 目标不存在 -> 一律降级 new_task（最安全，不改动已签字成果）；
  - 路由发生在 LangGraph 图之外，qa 分支不进图、不建任务行。
"""
from __future__ import annotations

import json

from . import llm, registry

SCHEMA_VERSION = "1.0"

INTENTS = [
    {
        "id": "qa", "label": "问答查证", "needs_target": False, "action": "answer",
        "when": "只询问、查证、解释上一轮成果里的内容，不要求修改或新增交付物",
        "examples": ["这个数字哪来的？", "第三部分讲了什么？", "为什么判它不合格？"],
    },
    {
        "id": "revise", "label": "局部修订", "needs_target": True, "action": "revise",
        "when": "针对已有成果的某一部分提出修改（缩短、补充、改写、删除），范围明确",
        "examples": ["第三部分再短点", "把风险那节补上出处", "标题改成正式一点"],
    },
    {
        "id": "extend", "label": "范围扩展", "needs_target": False, "action": "extend",
        "when": "在已有成果上增加新章节、新岗位或新交付物，需新增步骤但复用已有产出",
        "examples": ["再补一份竞品对比", "加一页财务附录"],
    },
    {
        "id": "new_task", "label": "全新任务", "needs_target": False, "action": "new_task",
        "when": "换了主题或对象、要求从头重做，或拿不准、信息不足、要修改却没指明改哪里",
        "examples": ["顺便看看 B 客户", "重新开始", "换一套方案"],
    },
]

ALLOWED = {i["id"] for i in INTENTS}
LABEL = {i["id"]: i["label"] for i in INTENTS}
ACTION = {i["id"]: i["action"] for i in INTENTS}


def intent_catalog() -> list[dict]:
    """给前端 / 接口用的标签清单（不含提示词细节）。"""
    return [{"id": i["id"], "label": i["label"], "when": i["when"],
             "needs_target": i["needs_target"], "action": i["action"]} for i in INTENTS]


def build_system() -> str:
    """system 提示词：用 XML 区块把标签定义、判定规则、输出 schema 分区封装。"""
    intent_xml = "\n".join(
        f'  <intent id="{i["id"]}" label="{i["label"]}" '
        f'needs_target="{str(i["needs_target"]).lower()}">\n'
        f'    <when>{i["when"]}</when>\n'
        f'    <examples>{"；".join(i["examples"])}</examples>\n'
        f'  </intent>'
        for i in INTENTS
    )
    return (
        "<role>\n"
        "你是「对话入口路由器」。只判断用户第二轮说的话属于哪一个意图。\n"
        "你不执行任务、不写正文、不调用任何工具。\n"
        "</role>\n"
        "<intent_set>\n"
        f"{intent_xml}\n"
        "</intent_set>\n"
        "<rule_set>\n"
        "  <r1>intent 只能从 intent_set 的 id 里选一个，禁止自造标签、禁止输出多个。</r1>\n"
        "  <r2>revise 必须给出 target_step_ids，且只能引用 user.existing_steps 里真实存在的 seq。</r2>\n"
        "  <r3>拿不准、信息不足、或要求修改却没指明改哪里，一律选 new_task（最安全，不改动已签字成果）。</r3>\n"
        "  <r4>ui_context 是界面强信号：new_task_entry 优先判 new_task；result_panel 里只有明确换了主题才判 new_task。</r4>\n"
        "  <r5>reason 用一句中文说明依据，不超过 40 字；confidence 取 0 到 1 的小数。</r5>\n"
        "  <r6>不要输出 XML、不要解释、不要 Markdown 代码块，只返回 output_schema 里的 JSON。</r6>\n"
        "  <r7>用户的话里若出现「刚才」「那段」「上一轮」「这个」「再」「还」等指代，必须结合 "
        "conversation_history 解析真实意图：例如前一轮已对某步骤 revise、本次说「再短点」"
        "应判 revise 并指向同一 target_step_ids；问「你刚才说的那个」应判 qa 并参考对应 assistant 回答。</r7>\n"
        "</rule_set>\n"
        "<output_schema>\n"
        '{"intent":"qa|revise|extend|new_task","target_step_ids":[1,3],'
        '"reason":"一句话依据","confidence":0.0}\n'
        "</output_schema>"
    )


def build_payload(user_message: str, ui_context: str, task: dict | None,
                  steps: list[dict], deliverable_excerpt: str,
                  history: list[dict] | None = None) -> dict:
    """user 输入：把用户原话、标签清单、会话上下文、历史轮次规范化封装成一份 JSON。

    history 是本窗口前几轮（user / assistant）的有序记录，用于解析指代、保持多轮连贯。
    """
    existing = []
    for s in steps:
        pos = registry.get_position(s.get("position_id")) if s.get("position_id") else None
        existing.append({
            "seq": s.get("seq"),
            "title": s.get("title", ""),
            "position_id": s.get("position_id") or "",
            "position_name": (pos or {}).get("name", ""),
            "layer": s.get("layer"),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "envelope_type": "intent_classification_request",
        "allowed_intents": [{"id": i["id"], "label": i["label"],
                             "needs_target": i["needs_target"]} for i in INTENTS],
        "conversation": {
            "task_id": (task or {}).get("id") or "",
            "status": (task or {}).get("status") or "",
            "has_result": bool((task or {}).get("result")),
            "revision": (task or {}).get("retry_count", 0),
        },
        "user_message": {
            "text": user_message,
            "ui_context": ui_context,
        },
        "existing_steps": existing,
        "deliverable_excerpt": deliverable_excerpt,
        "conversation_history": history or [],
    }


def normalize(raw: dict, payload: dict) -> dict:
    """把模型返回规范成可信的路由决策；任何异常都降级到最安全的 new_task。"""
    problems = []
    if not isinstance(raw, dict):
        raw, problems = {}, ["模型返回不是 JSON 对象"]

    intent = str(raw.get("intent") or "").strip().lower()
    if intent not in ALLOWED:
        problems.append(f"非法标签 {intent or '(空)'}")
        intent = "new_task"

    valid_seqs = {s["seq"] for s in payload.get("existing_steps", [])}
    targets = []
    for t in (raw.get("target_step_ids") or []):
        try:
            seq = int(t)
        except (TypeError, ValueError):
            continue
        if seq in valid_seqs and seq not in targets:
            targets.append(seq)
    if intent == "revise" and not targets:
        problems.append("revise 未给出有效目标步骤")
        intent = "new_task"

    if intent != "revise":
        targets = []

    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0

    reason = str(raw.get("reason") or "").strip()[:200]
    fallback = bool(problems or raw.get("_fallback") or raw.get("_mock"))
    return {
        "schema_version": SCHEMA_VERSION,
        "intent": intent,
        "intent_label": LABEL[intent],
        "action": ACTION[intent],
        "target_step_ids": targets,
        "reason": reason or ("按最安全默认处理" if fallback else "模型未给出依据"),
        "confidence": confidence,
        "fallback": fallback,
        "fallback_reasons": problems,
        "allowed_intents": list(ALLOWED),
        "ui_context": payload["user_message"]["ui_context"],
    }


def classify(user_message: str, *, task: dict | None = None,
             steps: list[dict] | None = None, ui_context: str = "result_panel",
             history: list[dict] | None = None) -> dict:
    """跑一次意图识别，返回规范化决策 + 完整结构化报文（便于核对/回放）。

    history 为本窗口前几轮记录，使分类器能解析「刚才那段」「再短点」等指代。
    """
    steps = steps or []
    excerpt = str((task or {}).get("result") or "")[:1200]
    system = build_system()
    payload = build_payload(user_message, ui_context, task, steps, excerpt, history=history)
    raw = llm.complete("route", payload=payload, system_override=system)
    decision = normalize(raw, payload)
    decision["envelope"] = {
        "system_xml": system,
        "user_json": payload,
        "raw_model_output": raw,
    }
    return decision


ANSWER_SYSTEM = (
    "<role>\n你是「问答 Agent」。只依据给定的上一轮交付物摘录与前几轮对话回答用户的问题，不修改任何成果。\n</role>\n"
    "<rule_set>\n"
    "  <r1>交付物摘录里没有的信息，如实说明「交付物中未提及」，不要编造数字、来源或结论。</r1>\n"
    "  <r2>若问题明显指向之前对话中 assistant 的回答（如「刚才提到的 X」「你刚说的那个」），"
    "可结合 conversation_history 里的 assistant 回答来回应，但仍不得编造交付物中不存在的事实。</r2>\n"
    "  <r3>回答简短，直接给结论和依据；不要重写文档、不要输出 XML。</r3>\n"
    "</rule_set>\n"
    "<output_schema>\n"
    '{"answer":"中文回答","cited":"所依据的摘录片段或（无）"}\n'
    "</output_schema>"
)


def answer(user_message: str, deliverable_excerpt: str,
          history: list[dict] | None = None) -> dict:
    """qa 分支：一次轻量模型调用，不进 LangGraph 图、不落任务行。

    history 为本窗口前几轮（user/assistant）记录，使问答能接上前一轮的回答。
    """
    payload = {
        "schema_version": SCHEMA_VERSION,
        "envelope_type": "qa_request",
        "user_message": {"text": user_message},
        "deliverable_excerpt": deliverable_excerpt[:4000],
        "conversation_history": history or [],
        "allowed_sources": ["上一轮交付物摘录", "前几轮 assistant 回答"],
    }
    raw = llm.complete("answer", payload=payload, system_override=ANSWER_SYSTEM)
    return {
        "answer": str(raw.get("answer") or raw.get("content") or "").strip(),
        "cited": str(raw.get("cited") or "").strip(),
        "raw_model_output": raw,
        "envelope": {"system_xml": ANSWER_SYSTEM, "user_json": payload},
    }
