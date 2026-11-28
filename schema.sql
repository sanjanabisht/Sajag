-- Optional: run this in MySQL Workbench / mysql CLI to create the database and user.
-- The tables themselves are created by:  flask --app run init-db

CREATE DATABASE IF NOT EXISTS notice_assistant
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'notice_user'@'localhost' IDENTIFIED BY 'your_password';
GRANT ALL PRIVILEGES ON notice_assistant.* TO 'notice_user'@'localhost';
FLUSH PRIVILEGES;

-- For reference, this is what init-db creates:
--
-- CREATE TABLE notices (
--   id INT AUTO_INCREMENT PRIMARY KEY,
--   title TEXT NOT NULL,
--   url VARCHAR(1000) NOT NULL,
--   url_hash CHAR(64) NOT NULL,
--   published DATE NOT NULL,
--   kind VARCHAR(10),
--   audience VARCHAR(20),
--   first_seen DATETIME,
--   processed BOOLEAN NOT NULL DEFAULT 0,
--   UNIQUE KEY uq_notice_url_date (url_hash, published),
--   KEY ix_notices_published (published),
--   KEY ix_notices_audience (audience)
-- );
-- CREATE TABLE notice_feeds (
--   notice_id INT NOT NULL,
--   feed VARCHAR(30) NOT NULL,
--   PRIMARY KEY (notice_id, feed),
--   FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE
-- );
