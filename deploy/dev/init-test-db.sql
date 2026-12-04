-- Dijalankan sekali saat volume MariaDB dev pertama kali dibuat.
-- Database test terpisah: test suite mengosongkannya (conftest hanya menerima nama *_test).
CREATE DATABASE IF NOT EXISTS drdarsobot_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
GRANT ALL PRIVILEGES ON drdarsobot_test.* TO 'drdarsobot'@'%';
