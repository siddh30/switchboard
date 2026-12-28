"""SQLite state, so a restart keeps everything: harness, sessions, tasks, waiting messages."""

import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY, active TEXT NOT NULL DEFAULT 'hermes',
    repo TEXT, status_message_id TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    thread_id TEXT, harness TEXT, session_id TEXT NOT NULL,
    PRIMARY KEY (thread_id, harness)
);
CREATE TABLE IF NOT EXISTS notes (thread_id TEXT, harness TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open', repo TEXT, base TEXT, summary TEXT, title TEXT, log TEXT
);
CREATE TABLE IF NOT EXISTS joined (thread_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS state (
    thread_id TEXT, key TEXT, value TEXT NOT NULL, PRIMARY KEY (thread_id, key)
);
CREATE TABLE IF NOT EXISTS buttons (
    message_id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, at INTEGER NOT NULL
);
"""


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table, column in (("tasks", "title TEXT"), ("tasks", "log TEXT"),
                              ("threads", "private INTEGER")):
            names = [r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")]
            if column.split()[0] not in names:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    def _row(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def thread(self, thread_id):
        self.db.execute("INSERT OR IGNORE INTO threads (thread_id) VALUES (?)", (thread_id,))
        return self._row("SELECT * FROM threads WHERE thread_id=?", thread_id)

    def set_thread(self, thread_id, column, value):
        assert column in ("active", "repo", "status_message_id")
        self.thread(thread_id)
        self.db.execute(f"UPDATE threads SET {column}=? WHERE thread_id=?", (value, thread_id))

    def session(self, thread_id, harness):
        row = self._row("SELECT session_id FROM sessions WHERE thread_id=? AND harness=?",
                        thread_id, harness)
        return row[0] if row else None

    def set_session(self, thread_id, harness, session_id):
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)",
                        (thread_id, harness, session_id))

    def drop_session(self, thread_id, harness):
        self.db.execute("DELETE FROM sessions WHERE thread_id=? AND harness=?",
                        (thread_id, harness))
        self.db.execute("DELETE FROM notes WHERE thread_id=? AND harness=?", (thread_id, harness))

    def forget_chat(self, thread_id):
        """Start over: the chat's own and the open task's conversations, notes and questions.

        Older tasks keep theirs, so they can still be picked back up."""
        task = self.open_task(thread_id)
        keys = [thread_id] + ([f"{thread_id}#{task['id']}"] if task else [])
        for table in ("sessions", "notes", "state"):
            for key in keys:
                self.db.execute(f"DELETE FROM {table} WHERE thread_id=?", (key,))

    def add_note(self, thread_id, harness, text):
        self.db.execute("INSERT INTO notes VALUES (?, ?, ?)", (thread_id, harness, text))

    def notes(self, thread_id, harness):
        return [r[0] for r in self.db.execute(
            "SELECT text FROM notes WHERE thread_id=? AND harness=? ORDER BY rowid",
            (thread_id, harness))]

    def clear_notes(self, thread_id, harness):
        self.db.execute("DELETE FROM notes WHERE thread_id=? AND harness=?", (thread_id, harness))

    def open_task(self, thread_id):
        return self._row("SELECT * FROM tasks WHERE thread_id=? AND state='open' "
                         "ORDER BY id DESC", thread_id)

    def new_task(self, thread_id, repo):
        return self.db.execute("INSERT INTO tasks (thread_id, repo) VALUES (?, ?)",
                               (thread_id, repo)).lastrowid

    def set_base(self, task_id, base):
        self.db.execute("UPDATE tasks SET base=? WHERE id=?", (base, task_id))

    def set_private(self, thread_id, private):
        self.thread(thread_id)
        self.db.execute("UPDATE threads SET private=? WHERE thread_id=?", (int(private), thread_id))

    def unsorted(self):
        """Joined chats not yet known to be a DM or a server channel."""
        return [r[0] for r in self.db.execute(
            "SELECT joined.thread_id FROM joined LEFT JOIN threads USING (thread_id) "
            "WHERE threads.private IS NULL")]

    def shared(self, thread_id):
        """Chats that share one task memory. A DM, or one not known to be a server chat, is alone."""
        if self.thread(thread_id)["private"] != 0:
            return [thread_id]
        return [r[0] for r in self.db.execute("SELECT thread_id FROM threads WHERE private=0")]

    def task(self, thread_id, task_id):
        row = self._row("SELECT * FROM tasks WHERE id=?", task_id)
        return row if row and row["thread_id"] in self.shared(thread_id) else None

    def tasks(self, thread_id, limit=10):
        """This chat's tasks first, then those of the chats that share its memory."""
        chats = self.shared(thread_id)
        marks = ",".join("?" * len(chats))
        return self.db.execute(
            f"SELECT * FROM tasks WHERE thread_id IN ({marks}) AND base IS NOT NULL "
            "ORDER BY thread_id != ?, id DESC LIMIT ?", (*chats, thread_id, limit)).fetchall()

    def move_task(self, task_id, old, new):
        """Bring a task, and its saved conversations, to another chat."""
        self.db.execute("UPDATE tasks SET thread_id=?, state='parked' WHERE id=?", (new, task_id))
        for table in ("sessions", "notes"):
            self.db.execute(f"UPDATE {table} SET thread_id=? WHERE thread_id=?",
                            (f"{new}#{task_id}", f"{old}#{task_id}"))

    def set_title(self, task_id, title):
        self.db.execute("UPDATE tasks SET title=? WHERE id=? AND title IS NULL", (title, task_id))

    def add_log(self, task_id, text):
        """The latest things asked of a task, so it can be found again."""
        self.db.execute("UPDATE tasks SET log=substr(coalesce(log || ' | ', '') || ?, -800) "
                        "WHERE id=?", (text[:200], task_id))

    def reopen(self, task_id):
        self.db.execute("UPDATE tasks SET state='open' WHERE id=?", (task_id,))

    def last_harness(self, key):
        row = self._row("SELECT harness FROM sessions WHERE thread_id=? "
                        "ORDER BY rowid DESC LIMIT 1", key)
        return row[0] if row else None

    def close_task(self, task_id, state, summary=None):
        self.db.execute("UPDATE tasks SET state=?, summary=? WHERE id=?", (state, summary, task_id))

    def join(self, thread_id):
        self.db.execute("INSERT OR IGNORE INTO joined VALUES (?)", (thread_id,))

    def joined(self, thread_id):
        return self._row("SELECT 1 FROM joined WHERE thread_id=?", thread_id) is not None

    def get(self, thread_id, key, default=None):
        row = self._row("SELECT value FROM state WHERE thread_id=? AND key=?", thread_id, key)
        return json.loads(row[0]) if row else default

    def put(self, thread_id, key, value):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?)",
                        (thread_id, key, json.dumps(value)))

    def take(self, thread_id, key, default=None):
        value = self.get(thread_id, key, default)
        self.db.execute("DELETE FROM state WHERE thread_id=? AND key=?", (thread_id, key))
        return value

    def append(self, thread_id, key, *items):
        self.put(thread_id, key, self.get(thread_id, key, []) + list(items))

    def threads_with(self, *keys):
        marks = ",".join("?" * len(keys))
        return [r[0] for r in self.db.execute(
            f"SELECT DISTINCT thread_id FROM state WHERE key IN ({marks})", keys)]

    def keep_buttons(self, message_id, kind, data):
        self.db.execute("INSERT OR REPLACE INTO buttons VALUES (?, ?, ?, ?)",
                        (str(message_id), kind, json.dumps(data), int(time.time())))

    def drop_buttons(self, message_id):
        self.db.execute("DELETE FROM buttons WHERE message_id=?", (str(message_id),))

    def buttons(self, max_age=7 * 86400):
        self.db.execute("DELETE FROM buttons WHERE at<?", (int(time.time()) - max_age,))
        return [(int(r["message_id"]), r["kind"], json.loads(r["data"]))
                for r in self.db.execute("SELECT * FROM buttons")]
