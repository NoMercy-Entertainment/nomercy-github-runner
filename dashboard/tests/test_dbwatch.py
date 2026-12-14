import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from dbwatch import DatabaseChanges


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux inotify")
class TestDatabaseChanges(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "control.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE events (id INTEGER)")
        self.watch = DatabaseChanges(self.path)
        self.addCleanup(self.watch.close)

    def test_selects_and_other_database_do_not_feed_the_watcher(self):
        for _ in range(10):
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("SELECT * FROM events").fetchall()
        self.path.with_name("history.db").write_bytes(b"unrelated")
        self.assertFalse(self.watch.wait(0.1))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO events VALUES (1)")
            db.rollback()
            self.assertFalse(self.watch.wait(0.1))
            for value in (2, 3):
                db.execute("INSERT INTO events VALUES (?)", (value,))
                db.commit()
                self.assertTrue(self.watch.wait(1))
        self.assertFalse(self.watch.wait(0.1))

    def test_users_and_replaced_database_still_wake_the_watch(self):
        self.path.with_name("users.json").write_text("{}")
        self.assertTrue(self.watch.wait(1))
        replacement = self.path.with_name("replacement")
        with closing(sqlite3.connect(replacement)) as db:
            db.execute("CREATE TABLE fresh (id INTEGER)")
        replacement.replace(self.path)
        self.assertTrue(self.watch.wait(1))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO fresh VALUES (1)")
            db.commit()
        self.assertTrue(self.watch.wait(1))
        self.assertFalse(self.watch.wait(0.1))

    def test_write_notification_can_arrive_just_before_commit_is_visible(self):
        from unittest.mock import patch
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("INSERT INTO events VALUES (1)")
            writer.commit()
            # Consume all queued inotify records before SQLite publishes the
            # new version. The writer stays open through both waits.
            with patch.object(self.watch, "_version_changed", return_value=False):
                self.assertFalse(self.watch.wait(0))
            self.assertTrue(self.watch.wait(1))
            self.assertFalse(self.watch.wait(0.1))
