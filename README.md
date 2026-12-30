# 本地生活客服 Agent

**同一个客服入口，既能解释退款规则，也能查询订单、发起退款。** 当用户说“帮我退掉订单 9001”，Python 工具只提交申请。Java 保存订单号快照，在用户完成两次确认后校验订单归属与可退状态，最后更新订单。

[运行演示](#退款演示) · [系统架构](#系统架构) · [检索评测](#检索评测) · [本地运行](docs/run.md) · [回归测试](docs/run.md#回归测试)

## 退款演示

**重复点击第一次确认，会不会直接退款？** 第 3 行重发 `expectedStep=0`，进度仍是 1/2。第 4 行才将订单从已支付改为已退款。最后重发第二次确认，订单状态保持不变。

![订单 9001 的五次实测请求、确认进度与订单状态](docs/refund.gif)

[查看逐步记录](docs/refund-trace.json) · [查看并发与回滚测试](java/src/test/java/com/knowledge/agent/RefundFlowIntegrationTest.java)

这段回放由本地实测数据生成。测试账号登录后，直接调用 Python `refund.invoke`，向 Spring Boot 提交申请，再逐步调用确认接口、回查提议和隔离 MySQL 中的订单。演示使用模拟订单，未调用大模型或支付渠道。

## 我的工作

- **让答案能回到制度原文。** 我把复合问题拆成子需求，分别分配检索预算，再合并关键词和向量候选。模型根据证据覆盖情况完整回答、只回答有依据的部分，或拒答。[预算分配](python/app/services/budget_allocator.py) · [证据评估](python/app/agent/nodes/assess_evidence.py)
- **让两端使用同一套身份和工具约定。** Python 向 Java 核验令牌，从服务端获得用户、角色与部门。文档权限在检索时过滤、召回后复核。两端测试共用一份店铺名称归一化用例。[身份解析](python/app/services/query_service.py) · [文档可见性](python/app/services/document_visibility.py) · [共享契约](python/contracts/shop_api.yaml)
- **分别处理重复确认和多笔申请竞争。** 我在提议层用当前阶段、状态和过期时间约束更新，在订单层用用户 ID 和可退状态约束更新。第二次确认、更新订单及写入提议终态同事务提交，终态写入失败时一并回滚。[提议服务](java/src/main/java/com/knowledge/agent/service/impl/HitlProposalServiceImpl.java) · [订单条件更新](java/src/main/java/com/knowledge/agent/mapper/VoucherOrderMapper.java)

## 系统架构

![客服工作台通过 FastAPI 和 LangGraph 分流到制度问答、数仓查询和 Java 业务工具](docs/architecture.svg)

[Python 编排入口](python/app/agent/graph.py) · [Java 业务接口](java/src/main/java/com/knowledge/agent/controller) · [工作台页面](java/src/main/resources/static/index.html)

### 写操作如何执行

```mermaid
sequenceDiagram
    participant U as 用户工作台
    participant P as Python 退款工具
    participant J as Java 提议服务
    participant D as MySQL
    P->>J: 携带用户令牌提交订单号
    J->>D: 保存参数快照，pending，step=0
    J-->>P: 返回提议编号
    U->>J: 第一次确认，expectedStep=0
    J->>D: 条件更新至 step=1
    J-->>U: 等待第二次确认
    U->>J: 重发第一次确认，expectedStep=0
    J-->>U: 阶段已变化，拒绝重发
    U->>J: 第二次确认，expectedStep=1
    J->>D: 事务内认领、按快照更新订单、记录终态
    D-->>J: 提交结果
    J-->>U: 返回执行结果
```

退款提议 5 分钟后过期。发布点评只需一次确认。双确认适用于 Agent 发起的退款，业务系统还保留用户直接退款接口，两条路径共用订单级条件更新。

## 检索评测

在 **40 份模拟制度文档、398 个片段、160 道固定单轮题** 上，完整策略比 BM25 多找齐了 **36 道题** 的标注证据。严格 Recall@5 要求前五个片段包含一道题所需的全部正例。

| 检索策略 | 找齐证据的题数 | 严格 Recall@5 |
| --- | ---: | ---: |
| BM25 | 106 / 160 | 66.25% |
| 向量检索 | 125 / 160 | 78.13% |
| 双路召回 + RRF | 132 / 160 | 82.50% |
| 查询扩展 + 双路融合 + Cross-Encoder 重排 | **142 / 160** | **88.75%** |

以上为历史离线检索实验。可用[固定标注](python/tests/eval/data/V3/retrieval_v3.json)和[归档 Top‑5](python/tests/eval/data/V3/top5.json)逐题复算。该指标只衡量检索覆盖，无法推断线上回答准确率。原始模型权重、索引和语料未随仓库分发。

```bash
cd python
uv sync --locked
uv run python -m pytest -q tests/eval/test_judgement.py -k archived_recall
```

完整启动依赖和测试库隔离要求见[本地运行指南](docs/run.md)。
