"""SQLite state, so a restart keeps the open harness and its sessions."""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    active TEXT NOT NULL,
    status_message_id TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    thread_id TEXT, harness TEXT, session_id TEXT NOT NULL,
    PRIMARY KEY (thread_id, harness)
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open',
    summary TEXT,
    sessions TEXT
);
CREATE TABLE IF NOT EXISTS joined (thread_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS echo_log (session_id TEXT, text TEXT);
"""


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.executescript(SCHEMA)

    def _one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        return row[0] if row else None

    def active(self, thread_id):
        return self._one("SELECT active FROM threads WHERE thread_id=?", thread_id)

    def set_active(self, thread_id, harness):
        self.db.execute(
            "INSERT INTO threads (thread_id, active) VALUES (?, ?) "
            "ON CONFLICT(thread_id) DO UPDATE SET active=excluded.active",
            (thread_id, harness),
        )

    def join(self, thread_id):
        self.db.execute("INSERT OR IGNORE INTO joined VALUES (?)", (thread_id,))

    def joined(self, thread_id):
        return self._one("SELECT 1 FROM joined WHERE thread_id=?", thread_id) is not None

    def status_message(self, thread_id):
        return self._one("SELECT status_message_id FROM threads WHERE thread_id=?", thread_id)

    def set_status_message(self, thread_id, message_id):
        self.db.execute("UPDATE threads SET status_message_id=? WHERE thread_id=?",
                        (message_id, thread_id))

    def session(self, thread_id, harness):
        return self._one("SELECT session_id FROM sessions WHERE thread_id=? AND harness=?",
                         thread_id, harness)

    def sessions(self, thread_id):
        return dict(self.db.execute(
            "SELECT harness, session_id FROM sessions WHERE thread_id=?", (thread_id,)))

    def set_session(self, thread_id, harness, session_id):
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)",
                        (thread_id, harness, session_id))

    def clear_sessions(self, thread_id, keep):
        self.db.execute("DELETE FROM sessions WHERE thread_id=? AND harness<>?",
                        (thread_id, keep))

    def open_task(self, thread_id):
        return self._one("SELECT id FROM tasks WHERE thread_id=? AND state='open' "
                         "ORDER BY id DESC", thread_id)

    def new_task(self, thread_id):
        return self.db.execute("INSERT INTO tasks (thread_id) VALUES (?)", (thread_id,)).lastrowid

    def close_task(self, task_id, state, summary, sessions):
        self.db.execute("UPDATE tasks SET state=?, summary=?, sessions=? WHERE id=?",
                        (state, summary, sessions, task_id))

    def echo_append(self, session_id, text):
        self.db.execute("INSERT INTO echo_log VALUES (?, ?)", (session_id, text))

    def echo_history(self, session_id):
        return [r[0] for r in self.db.execute(
            "SELECT text FROM echo_log WHERE session_id=? ORDER BY rowid", (session_id,))]
