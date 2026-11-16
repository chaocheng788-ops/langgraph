"""质量守卫：最后一道关卡，三项校验全部通过才允许输出，否则驳回。

- format     格式校验：结构完整、章节齐全、无占位符
- business   业务逻辑校验：结论有出处、无未标注断言、满足岗位验收标准
- compliance 风险合规校验：无承诺性措辞、无越权表述
"""
from __future__ import annotations

REQUIRED_SECTIONS = ("结论", "风险", "建议")
# 大小写敏感的英文占位标记：看板应用的状态枚举 todo/doing/done 是合法业务内容，
# 若用大小写不敏感匹配会把小写 todo 误判成 TODO 占位符。
CASE_SENSITIVE_PLACEHOLDERS = ("TODO", "TBD", "XXX")
# 中文 / 短语占位符仍按大小写不敏感匹配
PLACEHOLDERS = ("lorem ipsum", "【占位符】", "[占位符]", "<占位符>", "此处填写")
RISK_WORDS = ("无条件", "绝对保证", "保证 100%", "保证100%", "100% 达成", "包赔", "全额承担")


def _item(check_type: str, passed: bool, detail: str):
    return {"check_type": check_type, "passed": bool(passed), "detail": detail}


def format_check(content: str, criteria=None):
    missing = [s for s in REQUIRED_SECTIONS if s not in content]
    hits = ([p for p in CASE_SENSITIVE_PLACEHOLDERS if p in content]
            + [p for p in PLACEHOLDERS if p.lower() in content.lower()])
    too_short = len(content.strip()) < 60
    problems = []
    if too_short:
        problems.append("内容过短")
    if missing:
        problems.append("缺少章节：" + "、".join(missing))
    if hits:
        problems.append("含占位符：" + "、".join(hits))
    ok = not problems
    return _item("format", ok, "结构完整、章节齐全、无占位符" if ok else "；".join(problems))


def business_check(content: str, requirement: str = "", criteria=None):
    problems = []
    if "来源" not in content and "依据" not in content:
        problems.append("存在未标注来源的断言")
    if "结论" not in content:
        problems.append("缺少明确结论")
    if content.count("来源") < 2:
        problems.append("来源标注不足，无法逐条追溯")
    # 并行批次里任一岗位失败，整份成果都不允许部分交付
    if "【执行失败】" in content:
        problems.append("存在岗位执行失败，不允许部分交付")
    ok = not problems
    return _item("business", ok, "结论均可追溯到输入材料" if ok else "；".join(problems))


def compliance_check(content: str, requirement: str = "", criteria=None):
    hits = [w for w in RISK_WORDS if w in content]
    ok = not hits
    return _item(
        "compliance",
        ok,
        "无承诺性与越权表述" if ok else "命中风险措辞：" + "、".join(hits),
    )


def run_quality_gate(content: str, requirement: str = "", criteria=None) -> dict:
    checks = [
        format_check(content, criteria),
        business_check(content, requirement, criteria),
        compliance_check(content, requirement, criteria),
    ]
    passed = all(c["passed"] for c in checks)
    failed = [c["check_type"] for c in checks if not c["passed"]]
    return {
        "passed": passed,
        "checks": checks,
        "summary": (
            "三项校验全部通过，允许输出"
            if passed else
            "质量守卫驳回：" + "、".join(failed) + "；不输出成果"
        ),
    }
