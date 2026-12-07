-- Provision these tables in the same MariaDB database as urfund_products.
CREATE TABLE IF NOT EXISTS urfund_members (
    id INT NOT NULL AUTO_INCREMENT,
    username VARCHAR(32) NOT NULL,
    display_name VARCHAR(40) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(6) NOT NULL DEFAULT 'member',
    active INT NOT NULL DEFAULT 1,
    session_version INT NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY urfund_members_username (username),
    CHECK (role IN ('member', 'admin')),
    CHECK (active IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

CREATE TABLE IF NOT EXISTS urfund_auth_attempts (
    action VARCHAR(16) NOT NULL,
    client_key VARCHAR(64) NOT NULL,
    `window` INT NOT NULL,
    attempts INT NOT NULL,
    PRIMARY KEY (action, client_key, `window`)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
