"""Member persistence for SQLite development and MariaDB deployment."""

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import CheckConstraint, Column, DateTime, Integer, MetaData, String, Table, create_engine, func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL, make_url


class MemberStore:
    def __init__(self, local_path, remote_url=None):
        if remote_url:
            url = make_url(remote_url)
            if url.get_backend_name() not in ("mysql", "mariadb") or not url.database:
                raise ValueError("URFUND_MEMBERS_URL must identify a MariaDB database.")
        else:
            path = Path(local_path).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            url = URL.create("sqlite", database=str(path))
        backend = url.get_backend_name()
        self.remote = backend != "sqlite"
        endpoint = url.query.get("unix_socket") or ((url.host or "localhost").lower(), url.port or 3306)
        identity = ("mariadb", endpoint, url.database) if self.remote else ("sqlite", url.database)
        self.session_scope = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        self.engine = create_engine(url, pool_pre_ping=True)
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

    def verify_schema(self):
        with self.engine.connect() as connection:
            connection.execute(select(self.members).limit(0))
            connection.execute(select(self.attempts).limit(0))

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
