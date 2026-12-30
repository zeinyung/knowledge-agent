package com.knowledge.agent.service.impl;

import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.knowledge.agent.entity.Voucher;
import com.knowledge.agent.mapper.VoucherMapper;
import com.knowledge.agent.service.IVoucherService;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import javax.annotation.Resource;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

@Service
public class VoucherServiceImpl extends ServiceImpl<VoucherMapper, Voucher> implements IVoucherService {

    @Resource
    private JdbcTemplate jdbcTemplate;

    @Override
    public List<Voucher> listOfShopWithSeckill(Long shopId) {
        List<Voucher> vouchers = query()
                .eq("shop_id", shopId)
                .eq("status", 1)
                .list();
        if (vouchers.isEmpty()) {
            return vouchers;
        }
        // 秒杀券填充秒杀起止时间（tb_seckill_voucher 与 tb_voucher 一对一）
        List<Long> ids = vouchers.stream().map(Voucher::getId).collect(Collectors.toList());
        String inSql = ids.stream().map(String::valueOf).collect(Collectors.joining(","));
        List<Map<String, Object>> rows = jdbcTemplate.queryForList(
                "SELECT voucher_id, begin_time, end_time FROM tb_seckill_voucher WHERE voucher_id IN (" + inSql + ")");
        Map<Long, Map<String, Object>> byVoucher = rows.stream()
                .collect(Collectors.toMap(r -> ((Number) r.get("voucher_id")).longValue(), r -> r));
        for (Voucher v : vouchers) {
            Map<String, Object> row = byVoucher.get(v.getId());
            if (row != null) {
                Object begin = row.get("begin_time");
                Object end = row.get("end_time");
                if (begin != null) {
                    v.setSeckillBeginTime(((java.sql.Timestamp) begin).toLocalDateTime());
                }
                if (end != null) {
                    v.setSeckillEndTime(((java.sql.Timestamp) end).toLocalDateTime());
                }
            }
        }
        return vouchers;
    }
}
