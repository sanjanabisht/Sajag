-- NoticeIQ: complete MySQL schema, aligned with app/models.py and the scraper.
-- Requires MySQL 8.0.16 or newer (older versions ignore CHECK constraints).
-- Run in MySQL Workbench, or:  mysql -u root -p < schema_full.sql
--
-- Use EITHER this file OR `flask --app run init-db`, never both on the same database.
-- This file replaces schema_accounts.sql (it contains the same two account tables).

CREATE DATABASE IF NOT EXISTS notice_assistant
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE notice_assistant;


-- 1. USERS: login accounts (Register page)
CREATE TABLE IF NOT EXISTS users (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    email         VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    consented_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;


-- 2. STUDENT PROFILES: one row per user (Profile page)
CREATE TABLE IF NOT EXISTS student_profiles (
    id      BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL UNIQUE,

    full_name VARCHAR(120) NOT NULL,
    gender    VARCHAR(20)  NOT NULL,

    category           VARCHAR(10) NULL,
    family_income_band VARCHAR(20) NULL,

    institution_type VARCHAR(12) NOT NULL,
    course           VARCHAR(20) NOT NULL,
    department       VARCHAR(80) NOT NULL,
    semester         SMALLINT NULL,
    admission_year   SMALLINT NOT NULL,
    residence        VARCHAR(10) NOT NULL,
    has_backlogs     BOOLEAN NOT NULL DEFAULT FALSE,

    email_reminders BOOLEAN NOT NULL DEFAULT TRUE,

    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_profile_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT chk_profile_semester
        CHECK (semester IS NULL OR semester BETWEEN 1 AND 8),

    INDEX idx_profile_course (course),
    INDEX idx_profile_semester (semester)
) ENGINE=InnoDB;


-- 3. NOTICES: scraped notices plus what the AI extracted from them.
--    Column names match the scraper (url, published, first_seen).
CREATE TABLE IF NOT EXISTS notices (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,

    -- from the scraper
    title      TEXT NOT NULL,
    url        VARCHAR(1000) NOT NULL,            -- official link, always shown to students
    url_hash   CHAR(64) NOT NULL,                 -- SHA-256 of url
    published  DATE NOT NULL,
    kind       VARCHAR(10) NULL,                  -- pdf | image | page (image needs OCR)
    audience   VARCHAR(20) NULL,                  -- student | phd | recruitment | vendor
    first_seen DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen  DATETIME NULL,

    -- from text extraction
    notice_text  LONGTEXT NULL,
    content_hash CHAR(64) NULL,                   -- SHA-256 of the file, detects a silently replaced PDF

    -- from the LLM (all NULL until processed)
    category            VARCHAR(30) NULL,         -- examination | scholarship | academic | placement | admission | event | general
    summary             TEXT NULL,
    required_action     TEXT NULL,
    required_documents  JSON NULL,                -- ["Marksheet", "Fee receipt"]
    deadline            DATE NULL,                -- NULL = none found, never a guess
    deadline_evidence   TEXT NULL,                -- the line of the notice the date came from
    extraction_method   VARCHAR(10) NULL,         -- text | ocr | none
    structured_facts    JSON NULL,                -- every verified date/audience/action with quotes
    eligibility_summary TEXT NULL,
    needs_verification  BOOLEAN NOT NULL DEFAULT FALSE,
    verification_notes  TEXT NULL,

    -- pipeline state (replaces a separate "processed" flag)
    processing_status VARCHAR(20) NOT NULL DEFAULT 'pending',  -- pending | done | failed | skipped
    processing_error  TEXT NULL,
    processed_at      DATETIME NULL,

    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    -- the university re-uses one file link on different dates, so URL alone is not unique
    UNIQUE KEY uq_notice_url_date (url_hash, published),

    INDEX idx_notice_published (published),
    INDEX idx_notice_audience (audience),
    INDEX idx_notice_category (category),
    INDEX idx_notice_deadline (deadline),
    INDEX idx_notice_status (processing_status)
) ENGINE=InnoDB;


-- 4. NOTICE FEEDS: which source page(s) a notice was seen on
CREATE TABLE IF NOT EXISTS notice_feeds (
    notice_id BIGINT NOT NULL,
    feed      VARCHAR(30) NOT NULL,               -- archive_all | live_all | live_exam
    PRIMARY KEY (notice_id, feed),
    CONSTRAINT fk_feed_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE
) ENGINE=InnoDB;


-- 5. NOTICE APPLICABILITY: who a notice is for. One row per (course, department, semester)
--    combination. NULL in a column means "any". Check for an existing row before inserting
--    (MySQL treats NULLs as distinct, so a UNIQUE key cannot stop duplicates here).
CREATE TABLE IF NOT EXISTS notice_applicability (
    id        BIGINT AUTO_INCREMENT PRIMARY KEY,
    notice_id BIGINT NOT NULL,

    institution_type VARCHAR(12) NULL,            -- utd | affiliated
    course           VARCHAR(20) NULL,
    department       VARCHAR(80) NULL,
    semester         SMALLINT NULL,
    admission_year   SMALLINT NULL,               -- batch notices

    CONSTRAINT fk_applicability_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE,
    CONSTRAINT chk_applicability_semester
        CHECK (semester IS NULL OR semester BETWEEN 1 AND 8),

    INDEX idx_app_notice (notice_id),
    INDEX idx_app_course (course, semester)
) ENGINE=InnoDB;


-- 6. NOTICE ELIGIBILITY: conditions beyond course/semester (scholarship rules, residence...)
CREATE TABLE IF NOT EXISTS notice_eligibility (
    id        BIGINT AUTO_INCREMENT PRIMARY KEY,
    notice_id BIGINT NOT NULL,

    criterion_type  VARCHAR(30) NOT NULL,         -- category | income | gender | residence | backlog | other
    criterion_value VARCHAR(255) NULL,            -- e.g. "OBC", "below 2.5 lakh"
    condition_text  TEXT NULL,                    -- the sentence it came from

    is_mandatory              BOOLEAN NOT NULL DEFAULT TRUE,   -- must-have vs. preference
    needs_manual_verification BOOLEAN NOT NULL DEFAULT FALSE,  -- the AI was unsure

    CONSTRAINT fk_eligibility_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE,

    INDEX idx_elig_notice (notice_id),
    INDEX idx_elig_type (criterion_type)
) ENGINE=InnoDB;


-- 7. USER NOTICE STATUS: read / saved / dismissed
CREATE TABLE IF NOT EXISTS user_notice_status (
    user_id   BIGINT NOT NULL,
    notice_id BIGINT NOT NULL,

    is_read      BOOLEAN NOT NULL DEFAULT FALSE,
    is_saved     BOOLEAN NOT NULL DEFAULT FALSE,
    is_dismissed BOOLEAN NOT NULL DEFAULT FALSE,

    read_at    DATETIME NULL,
    saved_at   DATETIME NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (user_id, notice_id),
    CONSTRAINT fk_status_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_status_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE,

    INDEX idx_status_saved (user_id, is_saved)
) ENGINE=InnoDB;


-- 8. STUDENT TASKS: deadlines to act on (from a notice, or added by the student)
CREATE TABLE IF NOT EXISTS student_tasks (
    id        BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id   BIGINT NOT NULL,
    notice_id BIGINT NULL,                        -- NULL = personal task

    title       VARCHAR(255) NOT NULL,
    description TEXT NULL,
    due_date    DATE NULL,

    status       VARCHAR(20) NOT NULL DEFAULT 'pending',   -- pending | done
    completed_at DATETIME NULL,

    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_task_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_task_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE SET NULL,
    -- a notice becomes at most one task per student (personal tasks have NULL, so are not limited)
    UNIQUE KEY uq_task_user_notice (user_id, notice_id),

    INDEX idx_task_user_due (user_id, due_date),
    INDEX idx_task_status (status)
) ENGINE=InnoDB;


-- 9. NOTIFICATIONS: in-app and email reminders
CREATE TABLE IF NOT EXISTS notifications (
    id        BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id   BIGINT NOT NULL,
    task_id   BIGINT NULL,
    notice_id BIGINT NULL,

    kind        VARCHAR(30) NOT NULL,             -- new_notice | deadline_reminder | notice_changed
    dedupe_key  VARCHAR(100) NOT NULL,            -- e.g. "task:12:1day"; stops sending the same reminder twice
    title       VARCHAR(255) NOT NULL,
    message     TEXT NOT NULL,

    channel         VARCHAR(10) NOT NULL DEFAULT 'email',    -- email | in_app
    delivery_status VARCHAR(10) NOT NULL DEFAULT 'pending',  -- pending | sent | failed
    scheduled_at    DATETIME NULL,
    sent_at         DATETIME NULL,
    is_read         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_notification_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_notification_task
        FOREIGN KEY (task_id) REFERENCES student_tasks(id) ON DELETE SET NULL,
    CONSTRAINT fk_notification_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE SET NULL,
    UNIQUE KEY uq_notification_dedupe (user_id, dedupe_key),

    INDEX idx_notification_user (user_id, is_read),
    INDEX idx_notification_due (delivery_status, scheduled_at)
) ENGINE=InnoDB;


-- 10. CHATBOT CONVERSATIONS
CREATE TABLE IF NOT EXISTS chatbot_conversations (
    id      BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    title   VARCHAR(255) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_conversation_user
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    INDEX idx_conversation_user (user_id, updated_at)
) ENGINE=InnoDB;


-- 11. CHATBOT MESSAGES
CREATE TABLE IF NOT EXISTS chatbot_messages (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    conversation_id BIGINT NOT NULL,
    role            VARCHAR(10) NOT NULL,         -- user | assistant
    content         TEXT NOT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_message_conversation
        FOREIGN KEY (conversation_id) REFERENCES chatbot_conversations(id) ON DELETE CASCADE,
    CONSTRAINT chk_message_role CHECK (role IN ('user', 'assistant')),
    INDEX idx_message_conversation (conversation_id, created_at)
) ENGINE=InnoDB;


-- 12. CHATBOT MESSAGE SOURCES: the notices an answer was based on (an answer can cite several)
CREATE TABLE IF NOT EXISTS chatbot_message_sources (
    message_id BIGINT NOT NULL,
    notice_id  BIGINT NOT NULL,
    PRIMARY KEY (message_id, notice_id),
    CONSTRAINT fk_source_message
        FOREIGN KEY (message_id) REFERENCES chatbot_messages(id) ON DELETE CASCADE,
    CONSTRAINT fk_source_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE
) ENGINE=InnoDB;


-- 13. SCRAPING RUNS: one row per feed per run, for the admin page
CREATE TABLE IF NOT EXISTS scraping_runs (
    id    BIGINT AUTO_INCREMENT PRIMARY KEY,
    feed  VARCHAR(30) NOT NULL,
    url   VARCHAR(1000) NOT NULL,

    started_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at DATETIME NULL,
    status      VARCHAR(10) NOT NULL DEFAULT 'running',   -- running | ok | failed
    notices_found INT NOT NULL DEFAULT 0,
    notices_added INT NOT NULL DEFAULT 0,
    error_message TEXT NULL,

    INDEX idx_scrape_started (started_at)
) ENGINE=InnoDB;


-- 14. NOTICE FEEDBACK: students report notices the system got wrong
CREATE TABLE IF NOT EXISTS notice_feedback (
    id         BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id    BIGINT NOT NULL,
    notice_id  BIGINT NOT NULL,
    kind       VARCHAR(20) NOT NULL,          -- not_for_me | wrong_info
    comment    VARCHAR(500) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_feedback (user_id, notice_id, kind),
    CONSTRAINT fk_feedback_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_feedback_notice FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
