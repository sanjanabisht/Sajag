-- NoticeIQ: tables needed for register, login and the student profile page.
-- Requires MySQL 8.0.16 or newer (older versions ignore CHECK constraints).
-- Run in MySQL Workbench, or:  mysql -u root -p < schema_accounts.sql

CREATE DATABASE IF NOT EXISTS notice_assistant
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE notice_assistant;


-- 1. USERS: login accounts (created by the Register page)
CREATE TABLE IF NOT EXISTS users (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    email         VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,      -- hash only, never the password
    consented_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,  -- when they agreed to data use
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;


-- 2. STUDENT PROFILES: one row per user (created by the Profile page)
CREATE TABLE IF NOT EXISTS student_profiles (
    id      BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL UNIQUE,           -- one profile per user

    -- personal
    full_name VARCHAR(120) NOT NULL,
    gender    VARCHAR(20)  NOT NULL,          -- girls' hostel, girl-student scholarships

    -- optional and sensitive: used only to match scholarship notices
    category           VARCHAR(10) NULL,      -- General / OBC / SC / ST / EWS / Other
    family_income_band VARCHAR(20) NULL,

    -- academic
    institution_type VARCHAR(12) NOT NULL,    -- utd | affiliated
    course           VARCHAR(20) NOT NULL,
    department       VARCHAR(80) NOT NULL,
    semester         SMALLINT NULL,           -- NULL for Ph.D.
    admission_year   SMALLINT NOT NULL,       -- batch / passing-out notices
    residence        VARCHAR(10) NOT NULL,    -- hostel | day_bus | day_own
    has_backlogs     BOOLEAN NOT NULL DEFAULT FALSE,  -- re-appear notices

    -- preference
    email_reminders BOOLEAN NOT NULL DEFAULT TRUE,

    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_profile_user
        FOREIGN KEY (user_id) REFERENCES users(id)
        ON DELETE CASCADE,

    CONSTRAINT chk_profile_semester
        CHECK (semester IS NULL OR semester BETWEEN 1 AND 8),

    INDEX idx_profile_course (course),
    INDEX idx_profile_semester (semester)
) ENGINE=InnoDB;
