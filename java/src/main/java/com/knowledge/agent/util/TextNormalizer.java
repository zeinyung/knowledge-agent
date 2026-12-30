package com.knowledge.agent.util;

import java.util.regex.Pattern;

/**
 * 文本归一化工具（店铺名等模糊匹配前统一处理）。
 *
 * 两条规则（与 Python 侧 app/services/text_normalizer.py 保持一致；规则与用例声明在
 * contracts/shop_api.yaml 的 normalization 段，两侧测试读同一组用例校验，防止实现漂移）：
 *   - normalize(raw)   ：全角→半角 + 去空白 + 小写 —— 用于完整比对
 *   - coreKeyword(raw) ：全角→半角 + 去掉括号及其内容（保留主体内的空格）—— 用于 SQL LIKE
 *
 * 为什么要 coreKeyword：库里店铺名带分店后缀且全角/半角括号混用
 * （如「海底捞火锅(水晶城购物中心店）」），而用户通常只说主体（"海底捞火锅"）。
 * 取"括号前的主体"做 LIKE，可同时命中两种括号写法，且无需给 name 列加归一化列（免 DDL）。
 */
public final class TextNormalizer {

    /** 括号对（半角与全角混用也要能配对）：连同内容一起去掉 */
    private static final Pattern BRACKET_PATTERN = Pattern.compile("[（(][^）)]*[）)]");

    private TextNormalizer() {
    }

    /** 全角 ASCII → 半角；全角空格 → 普通空格。其余字符原样保留 */
    private static String toHalfWidth(String raw) {
        StringBuilder sb = new StringBuilder(raw.length());
        for (char c : raw.toCharArray()) {
            if (c >= '\uFF01' && c <= '\uFF5E') {
                sb.append((char) (c - 0xFEE0));
            } else if (c == '\u3000') {
                sb.append(' ');
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }

    /** 归一化：全角→半角、去空白、小写 */
    public static String normalize(String raw) {
        if (raw == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(raw.length());
        for (char c : toHalfWidth(raw).trim().toCharArray()) {
            if (Character.isWhitespace(c)) {
                continue;
            }
            sb.append(c);
        }
        return sb.toString().toLowerCase();
    }

    /** 查询关键词：全角→半角 + 去掉括号及其内容 + 空白压缩（"海底捞火锅(水晶城购物中心店)" → "海底捞火锅"） */
    public static String coreKeyword(String raw) {
        if (raw == null) {
            return "";
        }
        String withoutBracket = BRACKET_PATTERN.matcher(toHalfWidth(raw).trim()).replaceAll("");
        return withoutBracket.replaceAll("\\s+", " ").trim();
    }
}
