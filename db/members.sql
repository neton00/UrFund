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

CREATE TABLE IF NOT EXISTS urfund_auth_sessions (
    token_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    member_id INT NOT NULL,
    session_version INT NOT NULL,
    expires_at BIGINT NOT NULL,
    idle_expires_at BIGINT NOT NULL,
    passkey_challenge VARBINARY(64),
    passkey_purpose VARCHAR(16),
    passkey_deadline BIGINT,
    passkey_verified_until BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (token_digest),
    INDEX urfund_auth_sessions_member_id (member_id),
    INDEX urfund_auth_sessions_expires_at (expires_at),
    INDEX urfund_auth_sessions_idle_expires_at (idle_expires_at),
    FOREIGN KEY (member_id) REFERENCES urfund_members (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

CREATE TABLE IF NOT EXISTS urfund_admin_passkeys (
    member_id INT NOT NULL,
    credential_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    credential_id VARBINARY(1024) NOT NULL,
    public_key BLOB NOT NULL,
    sign_count BIGINT NOT NULL,
    PRIMARY KEY (member_id),
    UNIQUE KEY urfund_admin_passkeys_digest (credential_digest),
    FOREIGN KEY (member_id) REFERENCES urfund_members (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
