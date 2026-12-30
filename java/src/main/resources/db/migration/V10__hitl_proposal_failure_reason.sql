ALTER TABLE hitl_proposal ADD COLUMN failure_reason VARCHAR(500) NULL
  COMMENT '确认执行失败原因；用于结果回查';
