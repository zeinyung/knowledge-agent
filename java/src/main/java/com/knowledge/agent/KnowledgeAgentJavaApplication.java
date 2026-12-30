package com.knowledge.agent;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication
@MapperScan("com.knowledge.agent.mapper")
public class KnowledgeAgentJavaApplication {

    public static void main(String[] args) {
        SpringApplication.run(KnowledgeAgentJavaApplication.class, args);
    }

}
