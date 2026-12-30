"""P12：槽位（slots）的共享判定 —— 只把「已归一化」的值注入给下游 LLM。

为什么单独一个模块：tool_call 子图与 generate_sql 节点要用**同一条**判定，
放在任一侧都会让另一侧跨模块引用私有名。

形态契约（与 `app/agent/state.py` 的 `slots` 字段注释一致）：
    int  = 已归一化（纯十进制数字，或实体解析命中的 id）→ **唯一可注入**的形态
    str  = 一切未归一化值（not_found 放行原文、语义槽位自由文本、LLM 原始抽取的额外键）
    None = 仅可能来自未经 `_check_slots` 规整的额外键
"""


def known_slots_text(slots: dict | None) -> str | None:
    """把**已归一化**的槽位拼成给 LLM 的已知信息；没有可注入项时返回 None（调用方保持原行为）。

    只认 `type(v) is int`，两个刻意的选择：
    - 不用 `isinstance(v, int)`：bool 是 int 的子类（`isinstance(True, int)` 为 True），
      LLM 的额外键若原样透传 true/false，会拼出 "key=True" 这种伪已知信息；
    - 不注入 str：未归一化原文（如 not_found 放行的"海底捞"）本就该由工具拿名称
      走远端兜底，注入「已确定」会让 LLM 直接把它当 id 传参。
    """
    known = {k: v for k, v in (slots or {}).items() if type(v) is int}
    if not known:
        return None
    return "、".join(f"{k}={v}" for k, v in known.items())
