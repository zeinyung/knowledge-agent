"""决策链追踪（Trace）

目的：让系统能回答「为什么给出这个答案」——把一次请求的关键决策（路由技能、检索候选与
分数、重排保留、上下文规模、是否拒答）落成 jsonl，用于事后归因。

设计取舍：
- **轻量**：只记 id / 分数 / 计数，不记正文全文，避免日志爆炸（单条请求约几百字节）；
- **不阻塞主链路**：由 API 服务在流式返回结束后统一落盘，节点只负责在 state.trace 里 append；
- **默认关闭**：环境变量 `TRACE_ENABLED=true` 才写盘，平时零开销；
- 与 SSE 的 progress 消息互补：progress 给前端看进度，trace 给运维/评测做归因。

落盘位置：logs/trace/YYYY-MM-DD.jsonl（每行一个请求）
"""

import json
import os
import time
from pathlib import Path

from app.core.context import request_id_ctx_var
from app.core.log import logger

TRACE_DIR = Path(__file__).parents[2] / "logs" / "trace"


def trace_enabled() -> bool:
    """开关：环境变量 TRACE_ENABLED 为 1/true/yes 时开启"""
    return os.environ.get("TRACE_ENABLED", "").strip().lower() in ("1", "true", "yes")


def make_event(node: str, **detail) -> dict:
    """构造一条决策记录（节点内调用，放进返回值里的 trace 列表）"""
    return {"node": node, "ts": round(time.time(), 3), **detail}


def write_trace(
    query: str,
    events: list | None,
    *,
    answer_len: int = 0,
    elapsed_ms: int | None = None,
    error: str | None = None,
) -> None:
    """把一次请求的决策链落盘（失败只告警，绝不影响主流程）"""
    if not trace_enabled():
        return
    try:
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        events = events or []
        # 把事件列表压成 {节点名: 记录} 便于肉眼扫读，同时保留原始顺序列表
        rec = {
            "request_id": request_id_ctx_var.get(),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "query": query,
            "n_events": len(events),
            "by_node": {e.get("node"): {k: v for k, v in e.items() if k not in ("node", "ts")} for e in events},
            "events": events,
            "answer_len": answer_len,
            "elapsed_ms": elapsed_ms,
            "error": error,
        }
        path = TRACE_DIR / f"{time.strftime('%Y-%m-%d')}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"trace 落盘失败：{e}")
