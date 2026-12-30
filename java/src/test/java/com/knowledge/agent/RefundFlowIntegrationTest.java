package com.knowledge.agent;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.controller.HitlController;
import com.knowledge.agent.service.IBlogService;
import com.knowledge.agent.service.IHitlProposalService;
import com.knowledge.agent.service.IVoucherOrderService;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/** 仅在 REFUND_TEST_MYSQL=true 时运行；必须连接隔离的测试数据库。 */
@SpringBootTest(properties = {
        "spring.flyway.enabled=false",
        "jwt.secret=refund-flow-test-secret-with-sufficient-length"
})
@EnabledIfEnvironmentVariable(named = "REFUND_TEST_MYSQL", matches = "true")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class RefundFlowIntegrationTest {

    private static final long USER_ID = 101L;
    private static final long ORDER_ID = 9001L;

    @DynamicPropertySource
    static void testDatabase(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", () -> System.getenv().getOrDefault(
                "REFUND_TEST_JDBC_URL", "jdbc:mysql://127.0.0.1:3307/refund_test?serverTimezone=Asia/Shanghai"));
        registry.add("spring.datasource.username", () -> System.getenv().getOrDefault("REFUND_TEST_DB_USER", "root"));
        registry.add("spring.datasource.password", () -> System.getenv().getOrDefault("REFUND_TEST_DB_PASSWORD", ""));
    }

    @Autowired private JdbcTemplate jdbc;
    @Autowired private IVoucherOrderService orders;
    @Autowired private IHitlProposalService proposals;
    @MockBean private IBlogService blogs;

    @BeforeAll
    void createIsolatedSchema() {
        String database = jdbc.queryForObject("SELECT DATABASE()", String.class);
        if (database == null || !database.startsWith("refund_test")) {
            throw new IllegalStateException("退款集成测试只能使用 refund_test 开头的隔离数据库");
        }
        jdbc.execute("CREATE TABLE IF NOT EXISTS tb_voucher_order ("
                + "id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, voucher_id BIGINT NOT NULL, "
                + "order_type INT, pay_type INT, status INT NOT NULL, "
                + "create_time DATETIME DEFAULT CURRENT_TIMESTAMP, pay_time DATETIME NULL, "
                + "use_time DATETIME NULL, refund_time DATETIME NULL, "
                + "update_time DATETIME DEFAULT CURRENT_TIMESTAMP) ENGINE=InnoDB");
        jdbc.execute("CREATE TABLE IF NOT EXISTS hitl_proposal ("
                + "id BIGINT AUTO_INCREMENT PRIMARY KEY, user_id BIGINT NOT NULL, workspace_id BIGINT NULL, "
                + "operation_type VARCHAR(32) NOT NULL, params_json TEXT NOT NULL, "
                + "summary VARCHAR(255) NOT NULL, status VARCHAR(16) NOT NULL, "
                + "expires_at DATETIME NOT NULL, confirm_step INT NOT NULL, "
                + "created_by VARCHAR(32), confirmed_by VARCHAR(32), failure_reason VARCHAR(500), "
                + "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                + "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP) ENGINE=InnoDB");
    }

    @BeforeEach
    void resetRows() {
        jdbc.execute("DROP TRIGGER IF EXISTS reject_terminal_for_test");
        jdbc.update("DELETE FROM hitl_proposal");
        jdbc.update("DELETE FROM tb_voucher_order");
        jdbc.update("INSERT INTO tb_voucher_order(id,user_id,voucher_id,pay_type,status) VALUES (?,?,?,?,?)",
                ORDER_ID, USER_ID, 501L, 1, 2);
    }

    @AfterAll
    void removeTrigger() {
        jdbc.execute("DROP TRIGGER IF EXISTS reject_terminal_for_test");
    }

    @Test
    void twoDirectRequestsHaveOneWinner() throws Exception {
        List<Object> outcomes = race(() -> orders.refund(ORDER_ID, USER_ID),
                () -> orders.refund(ORDER_ID, USER_ID));
        assertEquals(1, outcomes.stream().filter("退款成功"::equals).count());
        assertEquals(6, orderStatus());
    }

    @Test
    void twoProposalsForOneOrderHaveOneExecutedResult() throws Exception {
        long first = refundProposal("first");
        long second = refundProposal("second");
        proposals.confirm(first, USER_ID, 0);
        proposals.confirm(second, USER_ID, 0);

        List<Object> outcomes = race(() -> proposals.confirm(first, USER_ID, 1),
                () -> proposals.confirm(second, USER_ID, 1));
        assertEquals(1, outcomes.stream().map(v -> (Map<?, ?>) v)
                .filter(v -> "executed".equals(v.get("status"))).count());
        assertEquals(1, outcomes.stream().map(v -> (Map<?, ?>) v)
                .filter(v -> "failed".equals(v.get("status"))).count());
        assertEquals(6, orderStatus());
        long loser = "failed".equals(proposals.getStatusForUser(first, USER_ID).get("status")) ? first : second;
        assertTrue(((String) proposals.getStatusForUser(loser, USER_ID).get("failureReason"))
                .contains("订单不可退款或已处理"));
    }

    @Test
    void directAndProposalCompeteForSameOrder() throws Exception {
        long proposal = refundProposal("against-direct");
        proposals.confirm(proposal, USER_ID, 0);

        List<Object> outcomes = race(() -> orders.refund(ORDER_ID, USER_ID),
                () -> proposals.confirm(proposal, USER_ID, 1));
        long winners = outcomes.stream().filter(v -> "退款成功".equals(v)
                || (v instanceof Map && "executed".equals(((Map<?, ?>) v).get("status")))).count();
        assertEquals(1, winners);
        assertEquals(6, orderStatus());
    }

    @Test
    void repeatedFirstStageDoesNotCountAsSecond() {
        long proposal = refundProposal("repeat-first");
        assertEquals("pending", proposals.confirm(proposal, USER_ID, 0).get("status"));
        assertEquals("conflict", proposals.confirm(proposal, USER_ID, 0).get("status"));
        assertEquals(1, proposals.getStatusForUser(proposal, USER_ID).get("confirmStep"));
        assertEquals(2, orderStatus());
        assertEquals("executed", proposals.confirm(proposal, USER_ID, 1).get("status"));
        assertEquals(6, orderStatus());
        assertEquals("conflict", proposals.confirm(proposal, USER_ID, 1).get("status"));
    }

    @Test
    void cancelledAndExpiredProposalsCannotRefund() {
        long cancelled = refundProposal("cancelled");
        proposals.confirm(cancelled, USER_ID, 0);
        proposals.cancel(cancelled, USER_ID);
        assertEquals("conflict", proposals.confirm(cancelled, USER_ID, 1).get("status"));

        long expired = refundProposal("expired");
        jdbc.update("UPDATE hitl_proposal SET expires_at=? WHERE id=?", LocalDateTime.now().minusMinutes(1), expired);
        assertEquals("expired", proposals.confirm(expired, USER_ID, 0).get("status"));
        assertEquals(2, orderStatus());
    }

    @Test
    void cancellationRacingWithFinalConfirmationHasOneConsistentOutcome() throws Exception {
        long proposal = refundProposal("cancel-race");
        proposals.confirm(proposal, USER_ID, 0);
        race(() -> {
            try {
                proposals.cancel(proposal, USER_ID);
            } catch (RuntimeException ignored) {
                // 第二阶段先取得执行权时，取消按现有接口返回冲突。
            }
            return "cancel-attempted";
        }, () -> proposals.confirm(proposal, USER_ID, 1));
        String status = (String) proposals.getStatusForUser(proposal, USER_ID).get("status");
        assertTrue("cancelled".equals(status) || "executed".equals(status));
        assertEquals("executed".equals(status) ? 6 : 2, orderStatus());
    }

    @Test
    void orderOwnershipIsEnforcedByConditionalUpdate() {
        assertEquals("无权操作该订单", orders.refund(ORDER_ID, USER_ID + 1));
        assertEquals(2, orderStatus());
        long proposal = refundProposal("private-status");
        assertEquals(null, proposals.getStatusForUser(proposal, USER_ID + 1));
    }

    @Test
    void blogStillNeedsOneConfirmation() {
        when(blogs.save(any())).thenReturn(true);
        long proposal = proposals.createProposal(USER_ID, null, "PUBLISH_BLOG",
                "{\"shop_id\":1,\"title\":\"标题\",\"content\":\"正文\"}", "发布点评");
        assertEquals("executed", proposals.confirm(proposal, USER_ID, 0).get("status"));
        assertEquals("conflict", proposals.confirm(proposal, USER_ID, 0).get("status"));
        verify(blogs, times(1)).save(any());
    }

    @Test
    void terminalWriteFailureRollsBackOrderAndProposal() {
        long proposal = refundProposal("rollback-test");
        proposals.confirm(proposal, USER_ID, 0);
        jdbc.execute("CREATE TRIGGER reject_terminal_for_test BEFORE UPDATE ON hitl_proposal "
                + "FOR EACH ROW BEGIN IF OLD.summary = 'rollback-test' AND NEW.status = 'executed' "
                + "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'injected terminal failure'; "
                + "END IF; END");
        try {
            assertThrows(RuntimeException.class, () -> proposals.confirm(proposal, USER_ID, 1));
            assertEquals(2, orderStatus());
            Map<String, Object> state = proposals.getStatusForUser(proposal, USER_ID);
            assertEquals("pending", state.get("status"));
            assertEquals(1, state.get("confirmStep"));
        } finally {
            jdbc.execute("DROP TRIGGER IF EXISTS reject_terminal_for_test");
        }
    }

    @Test
    void missingExpectedStepIsRejectedBeforeExecution() {
        Result result = new HitlController().confirm(1L, null);
        assertFalse(result.getSuccess());
        assertTrue(result.getErrorMsg().contains("expectedStep"));
    }

    private long refundProposal(String summary) {
        return proposals.createProposal(USER_ID, null, "REFUND", "{\"order_id\":" + ORDER_ID + "}", summary);
    }

    private int orderStatus() {
        return jdbc.queryForObject("SELECT status FROM tb_voucher_order WHERE id=?", Integer.class, ORDER_ID);
    }

    private List<Object> race(Callable<Object> first, Callable<Object> second) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(2);
        CountDownLatch ready = new CountDownLatch(2);
        CountDownLatch start = new CountDownLatch(1);
        try {
            Callable<Object> runFirst = () -> { ready.countDown(); start.await(); return first.call(); };
            Callable<Object> runSecond = () -> { ready.countDown(); start.await(); return second.call(); };
            Future<Object> a = pool.submit(runFirst);
            Future<Object> b = pool.submit(runSecond);
            assertTrue(ready.await(5, TimeUnit.SECONDS));
            start.countDown();
            return List.of(a.get(10, TimeUnit.SECONDS), b.get(10, TimeUnit.SECONDS));
        } finally {
            start.countDown();
            pool.shutdownNow();
        }
    }
}
