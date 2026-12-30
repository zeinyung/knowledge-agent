"""
澄清节点（问题 3 步骤 4 + P2：**按原因分化话术**）

router 判定为 lookup 类意图（查某一条具体店铺 / 订单 / 优惠券记录），
但其必填槽位"不可用"时，不再跳进 tool_call 子图去反问，而是由本节点直接返回澄清问句；
连续达到 `router.MAX_CLARIFY_ROUNDS` 轮仍未补齐时，由 router 改判走知识问答
（宁可给不完美答案，也不让用户卡住）。

P2 之后，"不可用"有三种原因，话术分三套（让用户知道系统卡在哪一步，而不是笼统要编号）：
- `missing`       没给值        → "请提供订单编号（例如「订单 3」）…"
- `unresolvable`  给了但解析不出 → "我没能确认「50 元代金券」指的是哪一条记录…"
- `ambiguous`     多候选        → "「KTV」匹配到多家，请确认是哪一家：1) … 2) …"

设计原则（见 `V3-问题3-解决方案详解.md` §1.6）：
- 一次只问一个缺失项（问多了用户不知先回哪个）；
- 给出示例格式，降低用户回答成本；
- 说明用途，让用户知道为什么要这个信息。

Trace：记录澄清轮次、槽位、原因与候选，用于统计「澄清触发准确率」并排查死循环。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.trace import make_event

# 槽位名 → (人类可读说法, 示例格式, 用途说明)
_SLOT_SPECS = {
    "voucher_id": ("优惠券编号", "例如「1 号券」", "这样才能帮您查到它的面额、门槛和有效期"),
    "order_id": ("订单编号", "例如「订单 3」", "这样才能帮您查到它的状态和支付信息"),
    "shop_id": ("店铺编号或完整名称", "例如「1 号店铺」或「海底捞」", "这样才能帮您查到它的地址、评分和营业时间"),
}


def build_clarify_question(
    slot: str,
    reason: str = "missing",
    value: str = "",
    candidates: list | None = None,
) -> str:
    """按（槽位, 原因）生成澄清问句；ambiguous 时直接列出候选，比让用户报编号更省事"""
    name, example, purpose = _SLOT_SPECS.get(
        slot, ("编号", "例如「1 号」", "这样才能帮您查询对应的记录")
    )
    if reason == "ambiguous" and candidates:
        options = "；".join(
            f"{i}) {c.get('name') or c.get('canonical') or c.get('id')}"
            for i, c in enumerate(candidates, 1)
        )
        return f"「{value}」匹配到多家，请确认是哪一家：{options}。"
    if reason == "unresolvable":
        return f"我没能确认「{value}」指的是哪一条记录。请提供{name}（{example}），{purpose}。"
    return f"我需要先知道您指的是哪一条记录。请提供{name}（{example}），{purpose}。"


async def clarify(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """槽位不可用：返回澄清问句，零检索零生成"""

    writer = runtime.stream_writer
    step = "澄清"
    writer({"type": "progress", "step": step, "status": "running"})

    slot = state.get("missing_slot") or ""
    reason = state.get("clarify_reason") or "missing"
    value = state.get("clarify_value") or ""
    candidates = state.get("clarify_candidates") or []
    round_no = int(state.get("clarify_round") or 0) + 1
    question = build_clarify_question(slot, reason, value, candidates)

    logger.info(f"澄清（第 {round_no} 轮，槽位={slot} 原因={reason}）：{state['query']} -> {question}")

    writer({"type": "progress", "step": step, "status": "success"})
    writer({"type": "result", "data": {"answer": question, "sources": []}})
    return {
        "answer": question,
        "answer_sources": [],
        "clarify_round": round_no,
        "trace": [make_event("clarify", slot=slot, reason=reason, value=value or None,
                             candidates=candidates, round=round_no, question=question)],
    }
