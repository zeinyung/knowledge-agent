"""契约测试：重复提交识别（同一用户短时间内重发同一条问题 → 拒绝）

## 这一层解决什么、不解决什么

第 3 层（uid_lock）是**排队**：后到的请求等前一个跑完。它拦不住"用户把同一条问题发了两遍"
—— 第二个请求会老老实实排队，然后**再跑一遍整条链路**（可能几十秒的 LLM 调用），产生两份
几乎相同的多轮历史。

本层只认「内容重复」：同一 uid + 同一问题文本，在时间窗内再次提交 → 直接拒绝。
它与排队不冲突（一个拒"重复内容"，一个管"并发执行"），这与原方案里"同 thread 只许一个 → 429"
的职责不同 —— 那种写法会与排队互斥，且会把"用户连着问两个不同问题"也误拒。

## 关键实现约束

**检查与写入之间不能有 await**：单线程事件循环里无 await 的连续几步天然原子，所以不会有两个
并发请求同时通过检查。若中间插入 await，两个请求可能都读到"未提交过"而双双放行。

## 取舍（诚实记录）

用户**有意**连问两遍同一个问题会被误拒。窗口取 5 秒是把误拒压到可忽略的折中：
真重复（双击、网络重发、前端未及时禁用）几乎都在数秒内，而有意的重复提问通常间隔更久。
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.submit_dedup import (  # noqa: E402
    DEFAULT_WINDOW_SECONDS,
    check_and_record,
    reset_for_tests,
)


@pytest.fixture(autouse=True)
def _clean_slate():
    reset_for_tests()
    yield
    reset_for_tests()


# ---------------- ① 首次放行、窗口内重复拒绝 ----------------

def test_first_submission_passes():
    assert check_and_record("7", "门店营业时间", now=1000.0) == 0.0, "首次提交必须放行"


def test_duplicate_within_window_is_rejected():
    check_and_record("7", "门店营业时间", now=1000.0)
    remaining = check_and_record("7", "门店营业时间", now=1000.0 + 1.0)
    assert remaining > 0, "窗口内重复提交必须被拒，并给出剩余等待秒数"


def test_remaining_seconds_decreases():
    """剩余秒数要随时间递减，前端才能提示「请 X 秒后再试」"""
    check_and_record("7", "门店营业时间", now=1000.0)
    early = check_and_record("7", "门店营业时间", now=1000.0 + 1.0)
    later = check_and_record("7", "门店营业时间", now=1000.0 + 3.0)
    assert 0 < later < early, f"剩余秒数应递减：early={early}, later={later}"


# ---------------- ② 不该被误拒的三类 ----------------

def test_different_query_passes():
    """换一个问题必须放行 —— 用户连问两件事是正常用法"""
    check_and_record("7", "门店营业时间", now=1000.0)
    assert check_and_record("7", "退款怎么申请", now=1000.0 + 0.1) == 0.0


def test_different_uid_passes():
    """不同用户问同样的问题互不影响"""
    check_and_record("7", "门店营业时间", now=1000.0)
    assert check_and_record("8", "门店营业时间", now=1000.0 + 0.1) == 0.0


def test_after_window_passes():
    """超出时间窗后允许重发（用户可能就是想再问一遍）"""
    check_and_record("7", "门店营业时间", now=1000.0)
    assert check_and_record("7", "门店营业时间", now=1000.0 + DEFAULT_WINDOW_SECONDS + 0.1) == 0.0


def test_whitespace_variation_counts_as_same():
    """前后空白不算"新问题"——真实重复提交常带不可见差异"""
    check_and_record("7", "门店营业时间", now=1000.0)
    assert check_and_record("7", "  门店营业时间  ", now=1000.0 + 0.5) > 0


# ---------------- ③ 键的构造 ----------------

def test_rejected_then_window_resets_after_new_submission():
    """被拒的提交不应顺延窗口（否则用户会被无限期锁住）"""
    check_and_record("7", "门店营业时间", now=1000.0)
    check_and_record("7", "门店营业时间", now=1000.0 + 1.0)  # 被拒
    # 窗口仍从**首次成功提交**起算：到 +5.1s 就该放行
    assert check_and_record("7", "门店营业时间", now=1000.0 + DEFAULT_WINDOW_SECONDS + 0.1) == 0.0


# ---------------- ④ 内存不无限增长 ----------------

def test_table_does_not_grow_unbounded():
    """过期条目要被回收：长时间运行后表大小应与活跃项数同阶，而非历史请求总数"""
    from app.services.submit_dedup import _CLEANUP_THRESHOLD, _seen

    # 写入量必须超过惰性清理阈值，否则测的是"没触发清理"而不是"清理有效"
    count = _CLEANUP_THRESHOLD + 50
    for i in range(count):
        check_and_record(f"u{i}", f"问题{i}", now=1000.0)
    assert len(_seen) > _CLEANUP_THRESHOLD, "前置条件：此时表里全是未过期项"

    # 时间窗全部过去后再触发一次 → 过期项应被回收
    check_and_record("fresh", "新问题", now=1000.0 + DEFAULT_WINDOW_SECONDS + 10)

    assert len(_seen) == 1, f"过期条目应被清理，只留本次新记录，实际残留 {len(_seen)} 条"
