package com.prototipo.auth;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication
@EnableScheduling
public class AuthComponentApplication {

	public static void main(String[] args) {
		SpringApplication.run(AuthComponentApplication.class, args);
	}

}
