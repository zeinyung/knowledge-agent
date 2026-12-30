"""
技能注册表

定义 Agent 支持的全部技能。路由节点根据注册表生成意图分类提示词，
把用户问题分到对应子图。新增技能只需在这里登记，并在父图中挂载对应子图。

V3 路由改造（问题 3）后，注册表从「name/description/examples」升级为
「intent/anti_examples/requires/deny_if」五元组，并自 P13 起增加两个**声明类**字段：
- intent          ：归属意图（knowledge / lookup / analytics / out_of_scope），供粗分类校验
- anti_examples   ：反例 —— 这些问法【不属于】本技能，用于压制描述撞词导致的误判
- requires        ：必填槽位（**类型化**）—— 每项：
                      name       槽位名，须与工具参数/实体解析对齐
                      type       参数类型（int 表示可直接当数字用于查询）
                      resolve_by 可解析的实体类型（如 "shop" → 走 EntityResolver 别名资产）；
                                 为 None 表示该槽位只接受数字编号（如订单/券）
- deny_if         ：拒选条件 —— 问题含这些词、且未给出任何具体对象（编号或名称）时才参考本项
- subgraph        ：该技能分发到哪个子图（缺省 = 技能名）；tool_call 类技能必须显式声明
- tools           ：本技能**意图覆盖**的工具名（用于「技能↔工具」覆盖对齐检查，
                    见 tests/contract/test_skill_tool_coverage.py）—— 走 SQL / 文档链路的技能为 []

为什么 requires 要类型化：槽位校验从"有没有值"升级为"值能不能用"——
「shop_id: 103茶餐厅」是非空却不可用的值（会被 LLM 猜成数字 103）。
类型化后由 router 的 `_check_slots` 判定：能解析 → 归一化成 id；解析不了 → 澄清。
"""

# 技能列表：name 是路由分发 key，description/examples 用来生成 LLM 分类提示词
SKILL_REGISTRY = [
    {
        "name": "data_query",
        "intent": "analytics",
        "tools": [],   # 走 SQL 链路，不经 Function Calling
        "description": "电商数据查询：回答销量、销售额、订单量、品类排名、退货率等结构化数据的统计问题，需要生成并执行 SQL",
        "examples": ["各品类本月销量排名", "统计华北地区销售额", "最近一个月退货率是多少"],
        "anti_examples": [
            "退换货需要什么条件 → 问的是政策规则，属 knowledge/doc_qa",
            "订单 1 现在什么状态 → 查单条订单记录，属 lookup/query_order",
            "门店 3 最近销量怎么样 → 查单店实时销量，属 lookup/query_shop",
        ],
        # P4 契约补全：analytics 同样需要"可执行前提"——统计范围（统计维度，或可定位的实体）。
        # type=semantic 表示"值由 LLM 抽取、规则只判是否为空"（判据见 prompts/router_classify 规则 5）；
        # 缺了不硬跑 SQL 而是澄清：缺可执行前提的 analytics 会去跑全表统计，风险高于缺编号的 lookup。
        # ⚠️ desc 会被 _build_skill_text() 渲染进 prompt，措辞必须中性：
        #    不得出现「哪家店」这类与 query_shop 描述撞车的词（否则会把单店问题吸到 analytics）。
        "requires": [{"name": "scope", "type": "semantic",
                      "desc": "统计范围：问题限定到的统计维度或可定位实体；指代不明的实体视为未指明"}],
        "deny_if": [],
    },
    {
        "name": "doc_qa",
        "intent": "knowledge",
        "tools": [],   # 文档子图自行检索，不经 Function Calling
        "description": "电商业务文档问答：回答退换货政策、售后流程、操作规范等文档内容问题，从知识库文档中检索答案",
        "examples": ["退货截止日期怎么算", "退换货需要什么条件", "售后流程怎么走"],
        "anti_examples": [
            "优惠券 1 是什么规则 → 有具体券编号，属 lookup/query_voucher",
            "订单 1 现在什么状态 → 查单条订单记录，属 lookup/query_order",
            "优惠券 6 可以和其他优惠叠加吗 → 有具体券编号，属 lookup/query_voucher",
            "8 号优惠券领取需要什么条件 → 有具体券编号，属 lookup/query_voucher",
            "优惠券 9 退货后还能继续用吗 → 有具体券编号，属 lookup/query_voucher",
        ],
        "requires": [],
        "deny_if": [],
    },
    {
        "name": "query_shop",  # 意图名：查店铺
        "intent": "lookup",
        "subgraph": "tool_call",
        "tools": ["query_shop"],
        "description": "查询【某一家指定】店铺的实时信息：店铺名称、地址、商圈、评分、销量、营业时间等单条店铺记录",
        "examples": ["帮我查一下 1 号店铺", "茶百道怎么样"],
        "anti_examples": [
            "门店平时几点开门 → 问通用营业时间规则，属 knowledge/doc_qa",
        ],
        # 店铺有别名资产（data/entity_aliases.yaml）→ 名称可解析成 id
        "requires": [{"name": "shop_id", "type": "int", "resolve_by": "shop"}],
        "deny_if": ["几点", "开门", "通用", "平时"],
    },
    {
        "name": "query_shops",  # 意图名：按条件筛选多家店铺（P13 新增）
        "intent": "lookup",
        "subgraph": "tool_call",
        "tools": ["query_shops"],
        "description": "按条件**筛选/列出多家店铺**：按评分、销量、人均价格、商圈、品类筛选或排序，返回一组店铺（不是单条记录）",
        # ⚠️ examples 与探测集 tests/eval/data/recommend_probe.json 用词**刻意不同**，
        #    避免"拿同一批题做验证"退化成背答案式自我实现。
        "examples": ["附近评价不错的川菜馆都有哪些", "人均 80 以下的日料店有哪些",
                     "按评分从高到低列出附近的咖啡店"],
        "anti_examples": [
            "帮我查一下 1 号店铺 → 查单条记录，属 query_shop",
            "统计各品类的销售额 → 数据聚合，属 analytics/data_query",
            "门店平时几点开门 → 问通用规则，属 knowledge/doc_qa",
        ],
        # ⚠️ 不设必填槽位：无条件筛选（「推荐几家店」）也应能执行 → 返回默认排序列表。
        #    若设 requires，这类请求会掉进 clarify（探测集 RC-002/RC-007 的历史现象）。
        #    已知代价：低置信（<0.6）会被置信度闸门回退 doc_qa（router.py 的既有安全网）。
        "requires": [],
        "deny_if": [],
    },
    {
        "name": "query_order",
        "intent": "lookup",
        "subgraph": "tool_call",
        "tools": ["query_order"],
        "description": "订单查询：查询【某一个指定】订单的状态、支付方式、下单时间等单条业务记录",
        "examples": ["帮我查一下订单 1", "订单 5 现在什么状态"],
        "anti_examples": [
            "退款申请要在收货后多久提 → 问退款规则，属 knowledge/doc_qa",
        ],
        # 订单只接受数字编号（无别名词典）
        "requires": [{"name": "order_id", "type": "int", "resolve_by": None}],
        "deny_if": ["多久", "规则", "流程", "条件", "怎么", "如何"],
    },
    {
        "name": "query_voucher",
        "intent": "lookup",
        "subgraph": "tool_call",
        "tools": ["query_voucher"],
        "description": "优惠券查询：查询【某一张指定】优惠券的标题、使用规则、抵扣金额、状态等单条记录",
        "examples": ["帮我查一下 1 号优惠券", "这张 50 元代金券什么规则"],
        "anti_examples": [
            "日常优惠券要满多少钱才能用 → 问通用使用门槛，属 knowledge/doc_qa",
            "优惠券核销要满多少金额才行 → 问规则，属 knowledge/doc_qa",
        ],
        # 券目前只接受数字编号；若要支持"50 元那张券"，需给 tb_voucher 建别名资产后把
        # resolve_by 改成 "voucher"（见 data/entity_aliases.yaml 的 entities.voucher 占位）
        "requires": [{"name": "voucher_id", "type": "int", "resolve_by": None}],
        "deny_if": ["怎么", "如何", "规定", "标准", "流程", "哪些", "多少", "满"],
    },
    {
        "name": "refuse",
        "intent": "out_of_scope",
        "tools": [],   # 直接返回固定话术，不进子图
        "description": "拒答：用户问题与业务无关（闲聊、天气、写诗等）或超出本 Agent 能力范围时使用，直接返回固定话术",
        "examples": ["今天天气怎么样", "讲个笑话", "帮我写一首诗"],
        "anti_examples": [
            "投影投不出来画面咋办 → 设备故障排查，属 knowledge/doc_qa",
            "你们都收集我啥信息啊 → 隐私政策问题，属 knowledge/doc_qa",
            "第一天上班先去哪儿报到 → 入职流程问题，属 knowledge/doc_qa",
        ],
        "requires": [],
        "deny_if": [],
    },
]
