"""按 uid 串行化 —— 同一用户的并发请求排队，而不是并发跑。

## 为什么需要

**已实测**：同一 thread 并发两次图执行，`Annotated[list, add]` / `add_messages` 这类 reducer
本应把两次更新累积起来，但最终 state 只剩一份 —— 两个 run 各自基于同一份旧 checkpoint 读取，
后写覆盖前写（静默丢数据，不报错）。LangGraph 的 `astream` 跨大量 await，被抢占的位置就在
「读 checkpoint」与「写回 checkpoint」之间。

## 为什么键取 uid 而不是 thread_id

并发写有**两条**路径，键不同：

| 路径 | 键 |
|---|---|
| 会话 checkpoint | `thread_id`，形如 `<uid>:<tid>`（见 query_service.normalize_thread_id） |
| 长期记忆 | `user_id`（memory/{user_id}.json） |

只按 thread_id 加锁会漏掉记忆那条（同一用户开两个会话仍会并发）。而 thread 键**本身含 uid**，
所以一把按 uid 的锁同时覆盖两条路径。代价是同一用户的所有会话串行 —— 正确性优先。

## 为什么用 WeakValueDictionary 而不是引用计数

引用计数清理有竞态：计数归零、准备 `pop` 的那一瞬间，另一个协程可能刚 `setdefault` 拿到
同一个锁对象，`pop` 掉就让它持有一个**孤立锁**（后续请求拿到的是新锁，两边互不排队）。
弱引用版本无需任何清理代码，无人持有时自动回收，也就没有这个竞态。

「持有期间不会被回收」由局部变量保证：`setdefault` 的返回值赋给 `lock`，在 `async with`
整个作用域内都是强引用。

## 边界

**只在单进程内有效**。多实例部署时每个进程有自己的 `_locks`，彼此看不见 —— 需要把「谁在处理
这个会话」放进共享存储（PostgreSQL 带过期时间的登记表 + thread_id 主键冲突；
见 learning/面试/面试-Agent-RAG 项目深挖.md:273）。
"""

import asyncio
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

# 键 = uid（不是 thread_id，理由见模块 docstring）
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

# 等锁上限：超过就放弃并让调用方回一条「稍后再试」。取 90s 是因为单轮链路含多次 LLM 调用，
# 正常一轮可能几十秒；设得太小会把「正常排队」误判成超时。
DEFAULT_QUEUE_TIMEOUT = 90.0


class QueueTimeout(RuntimeError):
    """等锁超时 —— 调用方应转成一条 type=error 的 SSE 事件，而不是 500"""


@asynccontextmanager
async def serialize_for(uid: str, timeout: float = DEFAULT_QUEUE_TIMEOUT):
    """按 uid 串行化：进入前先排队拿到锁，退出时释放。

    ⚠️ 调用方必须把**整段**「读 checkpoint → 跑链路 → 写回 checkpoint」放进本上下文，
    只锁"写回"那一步等于白锁 —— 另一个请求早在锁外把 state 读走了。

    ⚠️ 且必须在自己的 `try` **之内**进入本上下文（`query_service.query` 即如此）：
    若在 try 之外获取锁，一旦 setup 阶段或等锁自身抛异常，锁就不会释放，该 uid 永久卡死。
    """
    # 无 await 区：setdefault 在单线程事件循环里是原子的，两个协程不可能各拿到一把新锁
    lock = _locks.setdefault(uid, asyncio.Lock())
    try:
        await asyncio.wait_for(lock.acquire(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise QueueTimeout("上一条消息仍在处理，请稍后再试") from exc
    try:
        yield
    finally:
        # 正常结束 / 抛异常 / 客户端断开（CancelledError、GeneratorExit）都会走到这里。
        # 不设"持有超时"：asyncio 无法安全强杀一个正在等待 IO 的任务，靠 finally + 进程重启兜底。
        lock.release()
