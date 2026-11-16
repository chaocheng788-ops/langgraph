"""请求体模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class PositionIn(BaseModel):
    """岗位编制卡片：职责 / 交付物 / 验收标准 / 边界 / 挂载的技能与工具。"""
    name: str
    dept_type: str = "functional"
    responsibility: str = ""
    deliverable: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    boundary: str = ""
    skill_ids: list[str] = Field(default_factory=list)
    tool_ids: list[str] = Field(default_factory=list)


class ToolIn(BaseModel):
    """自定义工具：参数 JSON Schema + 受限处理器（内置能力 / 编译器）。"""
    name: str
    description: str = ""
    schema_json: dict = Field(default_factory=dict)
    handler_type: str = "builtin"          # builtin | compiler
    handler_ref: str = ""
    config: dict = Field(default_factory=dict)


class ToolTestIn(BaseModel):
    """工具试运行：只做语法编译检查，不执行业务代码。"""
    handler_type: str = "compiler"
    handler_ref: str = "js"
    config: dict = Field(default_factory=dict)
    code: str = ""


class SkillIn(BaseModel):
    """Skill 标准规范录入：spec 为结构化字段，prompt_template 为 SKILL.md 正文。"""
    name: str
    description: str = ""
    prompt_template: str = ""
    tool_ids: list[str] = Field(default_factory=list)
    spec: dict = Field(default_factory=dict)


class TaskIn(BaseModel):
    title: str
    requirement: str


class ClarificationAnswerIn(BaseModel):
    """人类对模型自定义问题的回答；id 对应题目里的 Q1/Q2…。"""
    answers: list[dict] = Field(default_factory=list)


class IntentIn(BaseModel):
    """只做意图识别（不执行）：便于验证结构化提示词与标签判定。"""
    message: str
    task_id: str = ""
    ui_context: str = "result_panel"


class ConversationMessageIn(BaseModel):
    """同一对话窗口的第二轮输入；override 字段允许用户一键修正模型判断。"""
    message: str
    ui_context: str = "result_panel"
    intent_override: str = ""
    target_step_ids_override: list[int] = Field(default_factory=list)


class DecisionIn(BaseModel):
    note: str = ""


class AuthIn(BaseModel):
    email: str
    password: str
    display_name: str = ""
