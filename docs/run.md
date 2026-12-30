# 本地运行指南

本仓库用于本地开发和面试演示。运行时从仓库根目录分别进入 `python/` 和 `java/`，两端通过 HTTP 通信。Java 提供登录页和工作台，无需另起前端开发服务器。

## 先跑离线验证

需要 Python 3.14 和 uv。下列 PowerShell 命令在新终端中执行，测试占位值仅在该终端有效。

```powershell
cd python
uv sync --locked
$env:DB_PASSWORD = 'offline'
$env:LLM_API_KEY = 'offline'
uv run python -m pytest -q tests
```

这一组覆盖工具契约、身份隔离、重复提交、引用判定、检索预算和历史指标复算。无需启动 MySQL、向量库或模型服务。

## 启动业务服务

1. 准备 JDK 17 或 21、Docker Compose v2 和 uv。首次执行 Maven Wrapper 需要下载 Maven 和依赖。
2. 复制 [环境变量模板](../python/.env.example) 到 `python/.env`。分别填入随机的 `DB_PASSWORD` 和 `MYSQL_ROOT_PASSWORD`，建议各用至少 32 字节随机数的十六进制表示。需要自然语言问答时，再配置 `LLM_API_KEY`。模型与接口地址见 [app_config.yaml](../python/conf/app_config.yaml)。
3. 在仓库根目录执行以下命令。首次初始化只使用全新的本地数据卷。SQL 脚本包含建表和重建表语句，勿在已有业务库上运行。

```powershell
docker compose --env-file python/.env -f python/docker/docker-compose.yaml up -d mysql redis
docker compose --env-file python/.env -f python/docker/docker-compose.yaml logs mysql
```

MySQL 容器初次启动时建立 `knowledge_agent`、`dw`、`meta`，默认应用用户为 `agent`。初始化结束后，在新终端执行以下命令。Java 不会自动读取 Python 的 `.env` 文件。

```powershell
cd java
$env:DB_PASSWORD = Read-Host '输入与 python/.env 一致的 DB_PASSWORD' -MaskInput
$env:JWT_SECRET = Read-Host '输入独立生成的随机 JWT 签名密钥' -MaskInput
.\mvnw.cmd spring-boot:run
```

上例使用 PowerShell 7.1+。macOS 或 Linux 可在 shell 中设置同名环境变量，再执行 `./mvnw spring-boot:run`。Flyway 以初始结构 V3 为基线，启动时执行 V4 至 V10。仅使用随仓库提供的全新结构，旧库可能有不同的迁移校验值。

打开 [登录页](http://127.0.0.1:8084/login.html)，用测试号码注册，部门栏可填“演示”。本地注册不发短信。点击发送验证码后，从仓库根目录执行下列命令读取测试验证码，再回到页面完成注册。

```powershell
$phone = Read-Host '输入注册时使用的测试号码'
docker compose --env-file python/.env -f python/docker/docker-compose.yaml exec redis redis-cli GET "login:code:$phone"
```

新用户默认为消费者。业务库不包含预设账号、店铺或订单。需要上传制度文档时，可在专用本地演示库中将自己的测试用户设为管理员，重新登录后生效。先查出测试用户 ID，再以数据库管理员执行 `UPDATE knowledge_agent.user SET role='admin', workspace_id=NULL WHERE id=<测试用户ID>;`。请先替换占位符，并确认仅匹配该测试账号。

## 启动检索和问答

从仓库根目录准备下列本地资源。权重文件和二进制插件不在 Git 中。

| 资源 | 目标位置 |
| --- | --- |
| Elasticsearch 8.19.10 匹配版本的 IK 插件 | `python/docker/elasticsearch/plugins/elasticsearch-analysis-ik-8.19.10.zip` |
| BAAI/bge-large-zh-v1.5 完整模型目录 | `python/docker/embedding/bge-large-zh-v1.5/` |
| BAAI/bge-reranker-base 完整模型目录 | `python/docker/reranker/bge-reranker-base/` |

```powershell
docker compose --env-file python/.env -f python/docker/docker-compose.yaml up -d --build elasticsearch qdrant embedding rerank
cd python
uv sync --locked
uv run python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

等检索与模型服务就绪后再构建数仓元数据。通过 [工作台](http://127.0.0.1:8084/) 上传自备 Markdown 或 PDF，选择部门或公开范围后提问。跨域源限本机工作台。用户输入与召回内容可能发送到配置的模型服务，演示时仅使用模拟数据。

## 回归测试

**Java 共享契约**只需要 JDK 和 Maven 依赖。在 `java/` 执行 `.\mvnw.cmd -Dtest=TextNormalizerTest test`。

**完整 Java 回归**还需要前述初始化过的本地业务库，以及一个单独的空 MySQL 测试库。示例在独立的 3307 实例上使用 `refund_test_demo`，由测试账号拥有该库的建表、读写和触发器权限。测试会清理该库的提议和订单表。仅用一次性实例，严禁指向业务库。

```powershell
# 在 java/ 下，保留上文 DB_PASSWORD 和 JWT_SECRET
$env:REFUND_TEST_MYSQL = 'true'
$env:REFUND_TEST_JDBC_URL = 'jdbc:mysql://127.0.0.1:3307/refund_test_demo?serverTimezone=Asia/Shanghai'
$env:REFUND_TEST_DB_USER = Read-Host '隔离库测试用户'
$env:REFUND_TEST_DB_PASSWORD = Read-Host '隔离库测试口令' -MaskInput
.\mvnw.cmd test
```

[退款集成测试](../java/src/test/java/com/knowledge/agent/RefundFlowIntegrationTest.java)验证重复确认、两笔提议抢同一订单、直接退款与提议竞争、取消与确认竞争、过期、归属校验和终态写入失败回滚。未启用 `REFUND_TEST_MYSQL` 时会跳过这组测试。

[返回项目首页](../README.md)
