package com.knowledge.agent.util;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.Test;
import org.yaml.snakeyaml.Yaml;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 文本归一化契约测试（Java 侧）。
 *
 * 读的是 **Python 项目里的同一份用例**（contracts/shop_api.yaml 的 normalization.cases），
 * 与 Python 侧 tests/contract/test_tool_api_contract.py 校验同一组期望值——
 * 这样"归一化规则在两端各写一遍、慢慢漂移"就会被测试抓住。
 */
class TextNormalizerTest {

    /** 契约文件位置：默认按项目目录结构定位（java 的同级 python）；
     *  可用 -Dcontracts.dir=... 覆盖（CI 可显式指定） */
    private static Path contractPath() {
        String override = System.getProperty("contracts.dir");
        Path base = override != null
                ? Path.of(override)
                : Path.of("..", "python", "contracts");
        return base.resolve("shop_api.yaml");
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> loadCases() throws IOException {
        Path path = contractPath();
        assertTrue(Files.exists(path), "契约文件不存在：" + path.toAbsolutePath());
        try (InputStream in = Files.newInputStream(path)) {
            Map<String, Object> root = new Yaml().load(in);
            Map<String, Object> contracts = (Map<String, Object>) root.get("contracts");
            Map<String, Object> shop = (Map<String, Object>) contracts.get("shop");
            Map<String, Object> normalization = (Map<String, Object>) shop.get("normalization");
            return (List<Map<String, Object>>) normalization.get("cases");
        }
    }

    @Test
    void normalizationCasesMatchContract() throws IOException {
        List<Map<String, Object>> cases = loadCases();
        assertTrue(!cases.isEmpty(), "契约里没有任何归一化用例");
        for (Map<String, Object> c : cases) {
            String raw = String.valueOf(c.get("raw"));
            assertEquals(String.valueOf(c.get("normalize")), TextNormalizer.normalize(raw),
                    "normalize 与契约不一致，raw=" + raw);
            assertEquals(String.valueOf(c.get("core_keyword")), TextNormalizer.coreKeyword(raw),
                    "coreKeyword 与契约不一致，raw=" + raw);
        }
    }
}
