"""Password verification and verified database connections."""

import ssl

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from werkzeug.security import check_password_hash

MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128

_PASSWORDS = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
_COMMON_PASSWORDS = frozenset({
    "123456789012345", "1234567890123456", "12345678901234567890",
    "passwordpassword", "password12345678", "qwertyuiopasdfgh",
    "qwerty123456789", "abcd1234abcd1234", "letmeinletmeinletmein",
    "iloveyouiloveyou", "adminadminadmin", "changemechangeme",
})


def load_password_blocklist(path):
    if not path:
        return _COMMON_PASSWORDS
    with open(path, encoding="utf-8") as source:
        return _COMMON_PASSWORDS.union(line.rstrip("\r\n").casefold() for line in source)


def password_error(password, username, blocklist):
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        return f"비밀번호를 {MIN_PASSWORD_LENGTH}~{MAX_PASSWORD_LENGTH}자로 입력해 주세요."
    normalized = password.casefold()
    if normalized in blocklist or normalized == username or len(set(normalized)) == 1:
        return "쉽게 추측할 수 있는 비밀번호예요. 다른 비밀번호를 입력해 주세요."
    return None


def hash_password(password):
    return _PASSWORDS.hash(password)


def verify_password(stored_hash, password):
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    if stored_hash.startswith("$argon2id$"):
        try:
            return _PASSWORDS.verify(stored_hash, password)
        except (VerificationError, InvalidHashError):
            return False
    # Accept the existing Werkzeug format until the next successful login.
    try:
        return check_password_hash(stored_hash, password)
    except ValueError:
        return False


def needs_password_rehash(stored_hash):
    return not stored_hash.startswith("$argon2id$") or _PASSWORDS.check_needs_rehash(stored_hash)


def remote_db_engine(url, *, require_tls=False, ca_file=None):
    url = make_url(url)
    if not require_tls or url.query.get("unix_socket"):
        return create_engine(url, pool_pre_ping=True)
    if url.drivername not in ("mysql+pymysql", "mariadb+pymysql") or not url.host:
        raise ValueError("운영 MariaDB는 호스트가 지정된 PyMySQL 연결을 사용하세요.")
    context = ssl.create_default_context(cafile=ca_file or url.query.get("ssl_ca"))
    if cert := url.query.get("ssl_cert"):
        context.load_cert_chain(cert, url.query.get("ssl_key"), url.query.get("ssl_key_password"))
    tls_options = [option for option in url.query if option == "ssl" or option.startswith("ssl_")]
    return create_engine(url.difference_update_query(tls_options), pool_pre_ping=True, connect_args={"ssl": context})
