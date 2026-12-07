import sqlite3
import tempfile
import unittest
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from src.fund_compare.member_db import MemberStore
from src.fund_compare.security import hash_password, needs_password_rehash, verify_password


class MemberMigrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.source = root / "legacy.sqlite3"
        self.target = MemberStore(root / "target.sqlite3")
        self.addCleanup(self.target.engine.dispose)
        with sqlite3.connect(self.source) as connection:
            connection.execute("""CREATE TABLE members (
                id INTEGER PRIMARY KEY, username TEXT UNIQUE, display_name TEXT, password_hash TEXT,
                role TEXT, active INTEGER, session_version INTEGER, created_at TEXT
            )""")
            connection.executemany("INSERT INTO members VALUES (?,?,?,?,?,?,?,?)", [
                (2, "test_admin", "테스트 관리자", generate_password_hash("fake-test-admin"),
                 "admin", 1, 3, "2026-12-01 02:03:04"),
                (7, "old_member", "이전 회원", generate_password_hash("fake-test-member"),
                 "member", 0, 8, "2026-12-02 04:05:06"),
            ])

    def test_migration_preserves_account_details_and_is_idempotent(self):
        self.assertEqual(self.target.import_sqlite_members(self.source), (2, 0))
        store = self.target
        admin = store.find(store.members.c.id == 2)
        self.assertTrue(check_password_hash(admin["password_hash"], "fake-test-admin"))
        self.assertEqual((admin["display_name"], admin["role"], admin["session_version"]), ("테스트 관리자", "admin", 3))
        self.assertEqual(admin["created_at"].isoformat(), "2026-12-01T02:03:04")
        member = store.find(store.members.c.id == 7)
        self.assertEqual((member["active"], member["session_version"]), (0, 8))
        self.assertEqual(store.import_sqlite_members(self.source), (0, 2))

    def test_conflict_rolls_back_preceding_accounts(self):
        self.target.add("old_member", "기존 대상 회원", "fixture-only")
        with self.assertRaisesRegex(ValueError, "충돌"):
            self.target.import_sqlite_members(self.source)
        self.assertEqual([row["username"] for row in self.target.list_members()], ["old_member"])

    def test_session_expiration_and_revocation_are_per_session(self):
        self.target.import_sqlite_members(self.source)
        first = self.target.create_session(2, 3, now=100, lifetime=300, idle_timeout=120)
        second = self.target.create_session(2, 3, now=100, lifetime=300, idle_timeout=120)
        self.assertEqual(self.target.member_for_session(first, now=101, idle_timeout=120)["id"], 2)
        self.target.revoke_session(first)
        self.assertIsNone(self.target.member_for_session(first, now=101, idle_timeout=120))
        self.assertIsNotNone(self.target.member_for_session(second, now=161, idle_timeout=120))
        self.assertIsNotNone(self.target.member_for_session(second, now=250, idle_timeout=120))
        self.assertIsNone(self.target.member_for_session(second, now=370, idle_timeout=120))

    def test_password_helper_supports_existing_hashes_and_argon2id(self):
        password = "migration-test-password"
        legacy_hash = generate_password_hash(password)
        self.assertTrue(verify_password(legacy_hash, password))
        self.assertTrue(needs_password_rehash(legacy_hash))
        modern_hash = hash_password(password)
        self.assertTrue(modern_hash.startswith("$argon2id$"))
        self.assertTrue(verify_password(modern_hash, password))
        self.assertFalse(verify_password(modern_hash, "wrong-password"))
        self.assertFalse(needs_password_rehash(modern_hash))
