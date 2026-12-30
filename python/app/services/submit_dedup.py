"""重复提交识别 —— 同一用户短时间内重发同一条问题就地拒绝。

## 职责边界（与 uid_lock 的分工）

| 层 | 管什么 | 行为 |
|---|---|---|
| `uid_lock.serialize_for` | **并发执行** | 排队：后到的等前一个跑完 |
| 本模块 | **内容重复** | 拒绝：直接回"这条消息刚发过" |

两者不冲突。原方案里"同一 thread 只许一个，其余 429"会把这两个职责混在一起：它既与排队
互斥（排队永远轮不到），也会把"用户连着问两个不同问题"误拒。

## 关键约束

**检查与写入之间不能有 await**（本模块全是同步代码，天然满足）：单线程事件循环里无 await
的连续几步是原子的，所以两个并发请求不可能同时通过"未提交过"的检查。

## 边界

- **单进程内存**：多实例部署时每个进程各有一份，跨实例的重复提交拦不住。这与 `uid_lock`
  的边界相同（都需要共享存储才能跨实例）。
- **进程重启即清空**：只影响去重、不影响正确性。
- 有意连问两遍同一问题会被误拒，窗口取 5 秒把误拒压到可忽略（理由见测试文件 docstring）。
"""

from hashlib import sha256

# 时间窗：真重复（双击、网络重发、前端未及时禁用）几乎都在数秒内
DEFAULT_WINDOW_SECONDS = 5.0

# 惰性清理阈值：每次调用都全表扫描太浪费，累计到该规模再顺手回收过期项
_CLEANUP_THRESHOLD = 256

# 兜底上限：正常情况下过期项会被惰性清理掉；若清理后仍异常膨胀（例如 uid 极端分散），
# 直接整表清空 —— 去重是"尽力而为"的优化，绝不能变成内存泄漏。
MAX_ENTRIES = 10_000

# 键 = (uid, query 指纹) → 首次成功提交的时间戳
_seen: dict[tuple[str, str], float] = {}


def _fingerprint(uid: str, query: str) -> tuple[str, str]:
    """用问题文本的哈希而非原文做键：避免把用户问题长时间留在内存里"""
    return (uid, sha256(query.strip().encode("utf-8")).hexdigest())


def _evict_expired(now: float, window: float) -> None:
    expired = [k for k, ts in _seen.items() if now - ts > window]
    for k in expired:
        del _seen[k]


def check_and_record(uid: str, query: str, window: float = DEFAULT_WINDOW_SECONDS, now: float | None = None) -> float:
    """检查是否重复提交；不重复则**记下本次提交**并返回 0.0。

    返回值语义：
    - `0.0`：放行（首次提交，或已过时间窗）；
    - `>0`：命中重复，值为**剩余等待秒数**（供前端提示"请 X 秒后再试"）。

    ⚠️ **命中重复时不更新时间戳**：否则用户每次重试都会把窗口顺延，被无限期锁住。
    窗口始终从"首次成功放行"那一刻起算。

    `now` 可注入，便于测试（生产传 None，取当前时间）。
    """
    import time

    ts_now = time.monotonic() if now is None else now

    # 惰性清理：借每次调用顺手回收过期项，避免额外的后台任务
    if len(_seen) > _CLEANUP_THRESHOLD:
        _evict_expired(ts_now, window)

    key = _fingerprint(uid, query)
    last = _seen.get(key)
    if last is not None:
        elapsed = ts_now - last
        if elapsed < window:
            return window - elapsed  # 命中重复，拒（不更新时间戳）

    # 写入与上面的读取之间没有 await → 原子
    _seen[key] = ts_now
    if len(_seen) > MAX_ENTRIES:
        _seen.clear()  # 兜底：去重是尽力而为，不允许它变成内存泄漏
    return 0.0


def reset_for_tests() -> None:
    """仅供测试隔离使用（清空内存表）"""
    _seen.clear()
