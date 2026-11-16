"""短期记忆：append-only 上下文事件留存 + 会话快照。

呼应 harness 的事件溯源方法：模型可见的事实都写进同一条事件流，
LangGraph 的 checkpointer 负责图状态，这里负责可查、可复盘、可交接的持久留存。
"""
from __future__ import annotations

from . import db


def append(task_id: str, event_type: str, source: str, content: str) -> None:
    db.execute(
        "INSERT INTO context_events(task_id, event_type, source, content) VALUES (?, ?, ?, ?)",
        (task_id, event_type, source, content),
    )


def get_events(task_id: str, limit: int = 200):
    rows = db.fetch_all(
        "SELECT * FROM context_events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
        (task_id, limit),
    )
    return list(reversed(rows))


def snapshot(task_id: str, limit: int = 30) -> str:
    events = get_events(task_id, limit)
    if not events:
        return ""
    lines = [f"[{e['event_type']}] {e['source']}: {e['content']}" for e in events]
    return "\n".join(lines[-limit:])


def transitions(task_id: str):
    return db.fetch_all(
        "SELECT * FROM context_events WHERE task_id = ? AND event_type = 'node/transition' ORDER BY id",
        (task_id,),
    )
