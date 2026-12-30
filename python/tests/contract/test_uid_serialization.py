"""契约测试：按 uid 串行化（同 thread 并发 run 不互相覆盖）

⚠️ 本文件基于**实测**，不是推断。两条实测结论（见末尾 test_checkpoint_*）：

1. **checkpoint 侧确实会丢更新**。同 thread 并发两次 `ainvoke`，`Annotated[list, add]` 的
   reducer 本应累积出 2 条，最终 state 只剩 1 条 —— 两个 run 各自基于同一份旧 state 读取，
   后写覆盖前写。这是**真实缺陷**，锁要解决的就是它。
   （`messages: Annotated[..., add_messages]` 与之同构，多轮历史同理。）

2. **长期记忆侧在单进程下不会丢**。`add_facts` 是**同步**函数（`load → 改 → save` 内部无
   await），而 asyncio 是单线程 —— 单次调用天然原子，实测并发两次两条事实均保留。
   因此锁覆盖它不是为了修单进程的 bug，而是：① 顺带覆盖多进程/多实例场景
   （`改造路线图.md:324` 说的"生产多实例"才是真会有竞态的地方）；② 与 checkpoint 同键，
   不必在代码里区分两条路径。

锁的键取 **uid** 而非 thread_id：并发写有两条路径、键不同（checkpoint 用 `<uid>:<tid>`，
记忆用 `user_id`），而 thread 键本身含 uid，一把锁同时覆盖两条。

本文件锁死 serialize_for 的契约：
1. 同 uid 串行（并在结束时给出"checkpoint 不丢"的端到端证据）；
2. 异 uid 不互相阻塞；
3. 等锁超时抛 QueueTimeout，且**锁不泄漏**；
4. 异常路径与客户端断开都能释放；
5. 用完即回收（WeakValueDictionary，无无限增长）。
"""

import asyncio
import gc
import os
import sys
import tempfile
from operator import add
from pathlib import Path
from typing import Annotated, TypedDict

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.uid_lock import QueueTimeout, _locks, serialize_for  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_lock_table():
    """每个用例前清空锁表。

    原因：`_locks` 是模块级表，而每个用例各自 `asyncio.run`（各自一个事件循环）。
    `asyncio.Lock` 虽惰性绑定循环，但锁对象若跨用例残留，新用例拿到的是**绑定旧循环**的锁。
    生产环境只有一个循环、不存在该问题；测试里必须隔离。
    """
    _locks.clear()
    yield
    _locks.clear()


# ---------------- ① 同 uid 串行 ----------------

def test_same_uid_never_overlaps():
    """用计数器证明"同时在锁内"的峰值恒为 1 —— 这是串行化的定义"""
    inside = 0
    peak = 0

    async def worker():
        nonlocal inside, peak
        async with serialize_for("7", timeout=5.0):
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.02)
            inside -= 1

    async def main():
        await asyncio.gather(*[worker() for _ in range(5)])

    asyncio.run(main())
    assert peak == 1, f"同 uid 同时只应有 1 个在锁内，实际峰值 {peak}"


def test_same_uid_entries_do_not_interleave():
    """进入/退出必须成对出现，不能交错（交错即意味着读改写在锁外）"""
    events: list[str] = []

    async def worker(tag: str):
        async with serialize_for("7", timeout=5.0):
            events.append(f"in:{tag}")
            await asyncio.sleep(0.02)
            events.append(f"out:{tag}")

    async def main():
        await asyncio.gather(worker("A"), worker("B"))

    asyncio.run(main())
    assert events[1] == f"out:{events[0].split(':')[1]}", f"同 uid 的进入/退出必须成对，实际 {events}"


# ---------------- ② 异 uid 不阻塞 ----------------

def test_different_uid_do_not_block():
    """A(uid=7) 持锁期间 B(uid=8) 必须能立刻进入 —— 否则不同用户互相拖慢"""
    marks: list[str] = []

    async def hold_a():
        async with serialize_for("7", timeout=5.0):
            marks.append("A-enter")
            await asyncio.sleep(0.15)
            marks.append("A-exit")

    async def b_enters_immediately():
        await asyncio.sleep(0.02)  # 让 A 先拿到锁
        async with serialize_for("8", timeout=5.0):
            marks.append("B-enter")

    async def main():
        await asyncio.gather(hold_a(), b_enters_immediately())

    asyncio.run(main())
    assert marks == ["A-enter", "B-enter", "A-exit"], f"异 uid 不应排队，实际 {marks}"


# ---------------- ③ 超时与不泄漏 ----------------

def test_timeout_raises_queue_timeout():
    async def main():
        async with serialize_for("7", timeout=5.0):
            with pytest.raises(QueueTimeout):
                async with serialize_for("7", timeout=0.05):
                    pass

    asyncio.run(main())


def test_lock_not_leaked_after_timeout():
    """超时不能把锁弄坏：随后仍必须能正常获取"""
    order: list[str] = []

    async def main():
        async with serialize_for("7", timeout=5.0):
            try:
                async with serialize_for("7", timeout=0.05):
                    pass
            except QueueTimeout:
                order.append("timeout-ok")
        async with serialize_for("7", timeout=5.0):
            order.append("reacquired")

    asyncio.run(main())
    assert order == ["timeout-ok", "reacquired"], f"超时后锁应可再次获取，实际 {order}"


# ---------------- ④ 异常与断开都要释放 ----------------

def test_released_on_exception_inside_body():
    """正文抛异常（如 LLM 调用失败）必须释放，否则该 uid 永久卡死"""
    async def main():
        with pytest.raises(ValueError):
            async with serialize_for("7", timeout=5.0):
                raise ValueError("模拟链路异常")
        async with serialize_for("7", timeout=1.0):
            pass

    asyncio.run(main())


def test_released_on_client_disconnect():
    """客户端断开：生成器被 aclose/cancel，`async with` 的 finally 仍会执行"""
    entered = asyncio.Event()

    async def streaming():
        async with serialize_for("7", timeout=5.0):
            entered.set()
            await asyncio.sleep(10)  # 模拟仍在跑的长链路
            yield "never"

    async def main():
        agen = streaming()
        task = asyncio.create_task(agen.__anext__())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with serialize_for("7", timeout=1.0):
            pass  # 断开后必须已释放

    asyncio.run(main())


# ---------------- ⑤ 回收 ----------------

def test_locks_are_reclaimed():
    """WeakValueDictionary：无人持有时自动回收，无需 refcount 清理（也就没有清理竞态）"""
    async def main():
        for uid in ("7", "8", "9"):
            async with serialize_for(uid, timeout=1.0):
                pass

    asyncio.run(main())
    gc.collect()
    assert len(_locks) == 0, f"锁应被回收，实际残留 {list(_locks)}"


# ---------------- ⑥ 端到端证据：checkpoint 不再丢更新 ----------------

class _S(TypedDict):
    log: Annotated[list, add]


async def _slow_node(state: _S):
    await asyncio.sleep(0.12)  # 模拟节点内 LLM 调用（跨 await，正是被抢占的位置）
    return {"log": ["x"]}


def _build_graph(saver):
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(_S)
    g.add_node("slow", _slow_node)
    g.add_edge(START, "slow")
    g.add_edge("slow", END)
    return g.compile(checkpointer=saver)


def test_checkpoint_concurrent_runs_lose_update_without_lock():
    """**反例（对照）**：不加锁时同 thread 并发 → reducer 累积出的 2 条只剩 1 条。

    这条测试记录的是缺陷本身（实测复现），它同时也是"锁确实在解决问题"的对照基准：
    若某天它不再丢，说明 LangGraph 语义变了，本方案应重新审视。
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async def main():
        db = os.path.join(tempfile.mkdtemp(), "cp.db")
        async with AsyncSqliteSaver.from_conn_string(db) as saver:
            app = _build_graph(saver)
            cfg = {"configurable": {"thread_id": "7:default"}}
            await asyncio.gather(
                app.ainvoke({"log": []}, cfg),
                app.ainvoke({"log": []}, cfg),
                return_exceptions=True,
            )
            snap = await app.aget_state(cfg)
            return snap.values.get("log", [])

    logs = asyncio.run(main())
    assert len(logs) == 1, f"未加锁时预期复现丢失（1 条），实际 {logs} —— 若不再是 1 条请重新审视本方案"


def test_checkpoint_concurrent_runs_kept_with_lock():
    """**正例**：用 serialize_for 包住整个 run → 两个 run 的更新都保留（reducer 累积 2 条）。

    这正是接线的语义：锁必须覆盖「读 checkpoint → 跑链路 → 写回」全程，
    只锁写回那一步等于白锁（另一个 run 早在锁外把 state 读走了）。
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async def one_run(app, cfg):
        async with serialize_for("7", timeout=10.0):
            await app.ainvoke({"log": []}, cfg)

    async def main():
        db = os.path.join(tempfile.mkdtemp(), "cp.db")
        async with AsyncSqliteSaver.from_conn_string(db) as saver:
            app = _build_graph(saver)
            cfg = {"configurable": {"thread_id": "7:default"}}
            await asyncio.gather(one_run(app, cfg), one_run(app, cfg))
            snap = await app.aget_state(cfg)
            return snap.values.get("log", [])

    logs = asyncio.run(main())
    assert logs == ["x", "x"], f"加锁后两个 run 的更新都应保留，实际 {logs}"
