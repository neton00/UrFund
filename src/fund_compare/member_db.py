"""Member persistence for SQLite development and MariaDB deployment."""

import hashlib
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Integer, LargeBinary, MetaData,
    String, Table, create_engine, func, literal, select,
)
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL, make_url

from .security import remote_db_engine


def session_digest(handle):
    return hashlib.sha256(handle.encode("utf-8")).hexdigest()


class MemberStore:
    def __init__(self, local_path, remote_url=None, *, require_tls=False, ca_file=None):
        if remote_url:
            url = make_url(remote_url)
            if url.get_backend_name() not in ("mysql", "mariadb") or not url.database:
                raise ValueError("URFUND_MEMBERS_URL must identify a MariaDB database.")
        else:
            path = Path(local_path).resolve()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600)
            if os.name == "posix":
                path.chmod(0o600)
            url = URL.create("sqlite", database=str(path))
        backend = url.get_backend_name()
        self.remote = backend != "sqlite"
        endpoint = url.query.get("unix_socket") or ((url.host or "localhost").lower(), url.port or 3306)
        identity = ("mariadb", endpoint, url.database) if self.remote else ("sqlite", url.database)
        self.session_scope = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        self.engine = (remote_db_engine(url, require_tls=require_tls, ca_file=ca_file) if self.remote
                       else create_engine(url, pool_pre_ping=True))
        metadata = MetaData()
        prefix = "urfund_" if self.remote else ""
        self.members = Table(
            prefix + "members", metadata,
            Column("id", Integer, primary_key=True),
            Column("username", String(32), nullable=False, unique=True),
            Column("display_name", String(40), nullable=False),
            Column("password_hash", String(255), nullable=False),
            Column("role", String(6), nullable=False, server_default="member"),
            Column("active", Integer, nullable=False, server_default="1"),
            Column("session_version", Integer, nullable=False, server_default="0"),
            Column("created_at", DateTime, nullable=False, server_default=func.current_timestamp(),
                   default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)),
            CheckConstraint("role IN ('member', 'admin')"), CheckConstraint("active IN (0, 1)"),
            mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin",
        )
        self.attempts = Table(
            prefix + "auth_attempts", metadata,
            Column("action", String(16), primary_key=True),
            Column("client_key", String(64), primary_key=True),
            Column("window", Integer, primary_key=True),
            Column("attempts", Integer, nullable=False),
            mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin",
        )
        self.sessions = Table(
            prefix + "auth_sessions", metadata,
            Column("token_digest", String(64), primary_key=True),
            Column("member_id", ForeignKey(self.members.c.id, ondelete="CASCADE"), nullable=False, index=True),
            Column("session_version", Integer, nullable=False),
            Column("expires_at", BigInteger, nullable=False, index=True),
            Column("idle_expires_at", BigInteger, nullable=False, index=True),
            Column("passkey_challenge", LargeBinary(64)),
            Column("passkey_purpose", String(16)),
            Column("passkey_deadline", BigInteger),
            Column("passkey_verified_until", BigInteger, nullable=False, server_default="0"),
            mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin",
        )
        self.passkeys = Table(
            prefix + "admin_passkeys", metadata,
            Column("member_id", ForeignKey(self.members.c.id, ondelete="CASCADE"), primary_key=True),
            Column("credential_digest", String(64), nullable=False, unique=True),
            Column("credential_id", LargeBinary(1024), nullable=False),
            Column("public_key", LargeBinary(8192), nullable=False),
            Column("sign_count", BigInteger, nullable=False),
            mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin",
        )
        # MariaDB tables are provisioned by the database operator, so the app only needs data permissions.
        if not self.remote:
            metadata.create_all(self.engine)

    def find(self, *conditions):
        with self.engine.connect() as connection:
            return connection.execute(select(self.members).where(*conditions)).mappings().one_or_none()

    def add(self, username, display_name, password_hash, role="member"):
        with self.engine.begin() as connection:
            connection.execute(self.members.insert(), {
                "username": username, "display_name": display_name,
                "password_hash": password_hash, "role": role,
            })

    def update(self, *conditions, **changes):
        with self.engine.begin() as connection:
            return connection.execute(self.members.update().where(*conditions).values(changes)).rowcount

    def list_members(self):
        members = self.members.c
        with self.engine.connect() as connection:
            return connection.execute(select(
                members.id, members.username, members.display_name, members.role, members.active, members.created_at,
            ).order_by(members.id)).mappings().all()

    def create_session(self, member_id, version, now, lifetime, idle_timeout):
        handle = secrets.token_urlsafe(32)
        table = self.sessions
        with self.engine.begin() as connection:
            connection.execute(table.delete().where(table.c.idle_expires_at <= now))
            connection.execute(table.insert().values(
                token_digest=session_digest(handle), member_id=member_id, session_version=version,
                expires_at=now + lifetime, idle_expires_at=now + min(lifetime, idle_timeout),
            ))
        return handle

    def member_for_session(self, handle, now, idle_timeout):
        if not isinstance(handle, str) or len(handle) != 43:
            return None
        sessions, members = self.sessions.c, self.members.c
        digest = session_digest(handle)
        active_session = self.sessions.join(self.members, sessions.member_id == members.id)
        with self.engine.begin() as connection:
            row = connection.execute(select(self.members, sessions.expires_at, sessions.idle_expires_at,
                                            sessions.passkey_verified_until)
                                     .select_from(active_session).where(
                                         sessions.token_digest == digest, sessions.expires_at > now,
                                         sessions.idle_expires_at > now, members.active == 1,
                                         sessions.session_version == members.session_version,
                                     )).mappings().one_or_none()
            if row is not None:
                expires = min(row["expires_at"], now + idle_timeout)
                if expires - row["idle_expires_at"] >= min(60, max(1, idle_timeout // 2)):
                    connection.execute(self.sessions.update().where(
                        sessions.token_digest == digest, sessions.idle_expires_at > now,
                        sessions.idle_expires_at < expires,
                    ).values(idle_expires_at=expires))
            return row

    def revoke_session(self, handle):
        if isinstance(handle, str) and len(handle) == 43:
            with self.engine.begin() as connection:
                connection.execute(self.sessions.delete().where(self.sessions.c.token_digest == session_digest(handle)))

    def begin_passkey(self, handle, purpose, challenge, now, lifetime):
        table = self.sessions
        with self.engine.begin() as connection:
            connection.execute(table.update().where(
                table.c.token_digest == session_digest(handle), table.c.idle_expires_at > now,
            ).values(passkey_purpose=purpose, passkey_challenge=challenge, passkey_deadline=now + lifetime))

    def take_passkey_challenge(self, handle, purpose, now):
        table = self.sessions
        scope = (table.c.token_digest == session_digest(handle), table.c.passkey_purpose == purpose,
                 table.c.passkey_deadline > now, table.c.idle_expires_at > now)
        with self.engine.begin() as connection:
            challenge = connection.scalar(select(table.c.passkey_challenge).where(*scope))
            if challenge is None:
                return None
            changed = connection.execute(table.update().where(*scope, table.c.passkey_challenge == challenge).values(
                passkey_purpose=None, passkey_challenge=None, passkey_deadline=None,
            )).rowcount
            return challenge if changed else None

    def mark_passkey_verified(self, handle, now, lifetime):
        table = self.sessions
        with self.engine.begin() as connection:
            connection.execute(table.update().where(
                table.c.token_digest == session_digest(handle), table.c.idle_expires_at > now,
            ).values(passkey_verified_until=now + lifetime))

    def find_passkey(self, member_id):
        statement = select(self.passkeys).where(self.passkeys.c.member_id == member_id)
        with self.engine.connect() as connection:
            return connection.execute(statement).mappings().one_or_none()

    def add_passkey(self, member_id, version, credential_id, public_key, sign_count):
        members = self.members.c
        values = select(members.id, literal(hashlib.sha256(credential_id).hexdigest()), literal(credential_id),
                        literal(public_key), literal(sign_count)).where(
            members.id == member_id, members.session_version == version, members.active == 1, members.role == "admin",
        )
        with self.engine.begin() as connection:
            return connection.execute(self.passkeys.insert().from_select(
                ["member_id", "credential_digest", "credential_id", "public_key", "sign_count"], values,
            )).rowcount == 1

    def update_passkey_counter(self, member_id, credential_id, old_count, sign_count):
        table = self.passkeys
        with self.engine.begin() as connection:
            return connection.execute(table.update().where(
                table.c.member_id == member_id, table.c.credential_id == credential_id, table.c.sign_count == old_count,
            ).values(sign_count=sign_count)).rowcount == 1

    def reset_passkey(self, member_id):
        members = self.members.c
        with self.engine.begin() as connection:
            connection.execute(self.members.update().where(members.id == member_id, members.role == "admin").values(
                session_version=members.session_version + 1,
            ))
            connection.execute(self.sessions.delete().where(self.sessions.c.member_id == member_id))
            connection.execute(self.passkeys.delete().where(self.passkeys.c.member_id == member_id))

    def take_attempt(self, action, client_key, window, limit):
        table = self.attempts
        values = {"action": action, "client_key": client_key, "window": window, "attempts": 0}
        if self.remote:
            ensure_bucket = mysql_insert(table).values(values).on_duplicate_key_update(attempts=table.c.attempts)
        else:
            ensure_bucket = sqlite_insert(table).values(values).on_conflict_do_nothing()
        with self.engine.begin() as connection:
            connection.execute(ensure_bucket)
            count = connection.execute(table.update().where(
                table.c.action == action, table.c.client_key == client_key,
                table.c.window == window, table.c.attempts < limit,
            ).values(attempts=table.c.attempts + 1)).rowcount
            connection.execute(table.delete().where(
                table.c.action == action, table.c.client_key == client_key,
                table.c.window < window - 1,
            ))
        return count == 1

    def clear_attempts(self, action, client_key):
        table = self.attempts
        with self.engine.begin() as connection:
            connection.execute(table.delete().where(table.c.action == action, table.c.client_key == client_key))

    def verify_schema(self):
        with self.engine.connect() as connection:
            connection.execute(select(self.members).limit(0))
            connection.execute(select(self.attempts).limit(0))
            connection.execute(select(self.sessions).limit(0))
            connection.execute(select(self.passkeys).limit(0))

    def import_sqlite_members(self, source_path):
        path = Path(source_path).resolve(strict=True)
        if not path.is_file():
            raise ValueError("SQLite 회원 DB 파일을 지정하세요.")
        if not self.remote and self.engine.url.database == str(path):
            raise ValueError("원본과 대상 회원 DB가 같습니다.")
        uri = quote(path.as_posix(), safe="/:")
        source = create_engine(f"sqlite:///file:{uri}?mode=ro&uri=true")
        try:
            members = Table("members", MetaData(), autoload_with=source)
            with source.connect() as connection:
                records = [dict(row) for row in connection.execute(
                    select(*(members.c[column.name] for column in self.members.columns)).order_by(members.c.id)
                ).mappings()]
        finally:
            source.dispose()

        imported = skipped = 0
        table = self.members
        with self.engine.begin() as connection:
            for row in records:
                if isinstance(row["created_at"], str):
                    row["created_at"] = datetime.fromisoformat(row["created_at"])
                conflicts = connection.execute(select(table).where(
                    (table.c.id == row["id"]) | (table.c.username == row["username"])
                )).mappings().all()
                if conflicts:
                    if len(conflicts) != 1 or dict(conflicts[0]) != row:
                        raise ValueError("대상 DB에서 회원 ID 또는 아이디가 충돌합니다. 이관을 취소했습니다.")
                    skipped += 1
                else:
                    connection.execute(table.insert(), row)
                    imported += 1
        return imported, skipped
