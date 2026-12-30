"""
Rerank 客户端管理器

负责按配置初始化 Rerank 服务客户端，并为文档召回的候选片段重排序
提供统一访问入口。Rerank 服务是本地 TEI 实例（和 embedding 同架构），走 /rerank 接口。
"""

import asyncio
from typing import Optional

import httpx

from app.conf.app_config import RerankConfig, app_config


class RerankClientManager:
    """管理 Rerank 服务客户端的初始化与复用"""

    def __init__(self, config: RerankConfig):
        self.client: Optional[httpx.AsyncClient] = None
        self.config = config

    def _get_url(self) -> str:
        """拼接 Rerank 服务地址"""
        return f"http://{self.config.host}:{self.config.port}/rerank"

    def init(self):
        """显式初始化客户端，避免模块导入时立即建立外部连接"""
        self.client = httpx.AsyncClient(timeout=30.0, trust_env=False)

    async def arerank(self, query: str, texts: list[str]) -> list[dict]:
        """对候选文本重排序，返回 [{"index": i, "score": s}, ...]，按分数降序"""
        resp = await self.client.post(
            self._get_url(),
            json={"query": query, "texts": texts},
        )
        resp.raise_for_status()
        return resp.json()

    async def close(self):
        """释放 HTTP 连接池"""
        if self.client is not None:
            await self.client.aclose()
            self.client = None


# 模块级单例，供整个项目复用同一套 Rerank 客户端管理器
rerank_client_manager = RerankClientManager(app_config.rerank)


if __name__ == "__main__":
    rerank_client_manager.init()

    async def test():
        """执行一次最小化重排序调用，验证服务是否可用"""
        result = await rerank_client_manager.arerank(
            "销假流程是什么",
            ["请假需要填写请假单并提交审批", "公司年假每年有十天", "报销需要提交发票"],
        )
        print(result)
        await rerank_client_manager.close()

    asyncio.run(test())
