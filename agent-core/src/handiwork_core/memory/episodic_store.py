"""Local storage for skills, their private replay context, and app-scoped memory."""

import asyncio
import json
import os
import re
import sqlite3
import time
from difflib import SequenceMatcher
from pathlib import Path
from uuid import uuid4

from handiwork_core import paths
from handiwork_core.compiler.skill_schema import Skill


def stamp():
    return int(time.time() * 1000)


def terms(text):
    return " OR ".join(f'"{word}"' for word in dict.fromkeys(re.findall(r"\w+", text.casefold())))


# Words that reverse an operation. A request and a trigger that differ by one of these pairs, or
# by a negation, ask for opposite things even when nearly every other word matches.
OPPOSITES = [
    ("on", "off"),
    ("enable", "disable"),
    ("enabled", "disabled"),
    ("show", "hide"),
    ("open", "close"),
    ("lock", "unlock"),
    ("mute", "unmute"),
    ("add", "remove"),
    ("start", "stop"),
    ("allow", "block"),
    ("accept", "decline"),
    ("subscribe", "unsubscribe"),
    ("follow", "unfollow"),
    ("pin", "unpin"),
    ("star", "unstar"),
    ("select", "deselect"),
    ("check", "uncheck"),
    ("increase", "decrease"),
    ("expand", "collapse"),
    ("connect", "disconnect"),
    ("archive", "unarchive"),
    ("hidden", "visible"),
    ("light", "dark"),
    ("up", "down"),
    ("max", "min"),
]
NEGATIONS = {"not", "don", "dont", "never", "no", "without"}


def opposed(prompt, trigger):
    """Whether two wordings ask for opposite operations ("turn on" vs "turn off")."""
    a = set(re.findall(r"\w+", prompt.casefold().replace("'", "")))
    b = set(re.findall(r"\w+", trigger.casefold().replace("'", "")))
    for x, y in OPPOSITES:
        if (x in a - b and y in b - a) or (y in a - b and x in b - a):
            return True
    return bool((a ^ b) & NEGATIONS)


class Store:
    def __init__(self, path):
        if str(path) != ":memory:":
            database = Path(path)
            if database.resolve() == paths.default_db().resolve():
                paths.private_dir(database.parent)
            else:
                database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(database, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS skills (
                bundle_id TEXT, skill_id TEXT, task_id TEXT, document TEXT, context TEXT,
                PRIMARY KEY(bundle_id, skill_id), UNIQUE(bundle_id, task_id));
            CREATE VIRTUAL TABLE IF NOT EXISTS skill_search USING fts5(bundle_id UNINDEXED, triggers);
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY, bundle_id TEXT, window_context TEXT, task_summary TEXT,
                mistakes_or_quirks TEXT, resolution TEXT, ts INTEGER);
            CREATE INDEX IF NOT EXISTS episode_context ON episodes(bundle_id,window_context,task_summary);
            CREATE VIRTUAL TABLE IF NOT EXISTS episode_search USING fts5(summary, quirks, resolution);
            CREATE TRIGGER IF NOT EXISTS forget_episode AFTER DELETE ON episodes BEGIN
                DELETE FROM episode_search WHERE rowid=OLD.id;
            END;
            CREATE TABLE IF NOT EXISTS user_habits (
                bundle_id TEXT, habit_key TEXT, habit_rule TEXT, confidence REAL, last_seen INTEGER,
                PRIMARY KEY(bundle_id,habit_key));
            CREATE VIRTUAL TABLE IF NOT EXISTS habit_search USING fts5(rule);
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY, bundle_id TEXT, task_id TEXT, arm TEXT, ok INTEGER,
                tokens INTEGER, latency_ms REAL, document TEXT);
            CREATE INDEX IF NOT EXISTS run_history ON runs(bundle_id,task_id,ok);
            CREATE INDEX IF NOT EXISTS run_ids ON runs(json_extract(document,'$.run_id'));
        """)

        with self.db:
            self.trim_episodes()

    def trim_episodes(self):
        self.db.execute(
            "DELETE FROM episodes WHERE id IN "
            "(SELECT id FROM episodes ORDER BY ts DESC, id DESC LIMIT -1 OFFSET 500)"
        )

    def save(self, skill, task_id, context):
        Skill.model_validate(skill)
        with self.db:
            self.db.execute(
                """
                INSERT INTO skills VALUES (?,?,?,?,?)
                ON CONFLICT(bundle_id,skill_id) DO UPDATE SET task_id=excluded.task_id,
                document=excluded.document, context=excluded.context
            """,
                (skill["bundle_id"], skill["skill_id"], task_id, json.dumps(skill), json.dumps(context)),
            )
            key = self.db.execute(
                "SELECT rowid FROM skills WHERE bundle_id=? AND skill_id=?",
                (skill["bundle_id"], skill["skill_id"]),
            ).fetchone()[0]
            self.db.execute("DELETE FROM skill_search WHERE rowid=?", (key,))
            self.db.execute(
                "INSERT INTO skill_search(rowid,bundle_id,triggers) VALUES (?,?,?)",
                (key, skill["bundle_id"], " ".join(skill["intent_triggers"])),
            )

    def lookup(self, bundle, key, explicit=False):
        column = "skill_id" if explicit else "task_id"
        row = self.db.execute(
            f"SELECT * FROM skills WHERE bundle_id=? AND {column}=?", (bundle, key)
        ).fetchone()
        return self.unpack(row) if row else None

    @staticmethod
    def unpack(row):
        return Skill.model_validate_json(row["document"]).root, json.loads(row["context"]), row["task_id"]

    def match(self, bundle, prompt, window_title=None):
        query = terms(prompt)
        if not query:
            return None
        rows = self.db.execute(
            """
            SELECT s.* FROM skill_search f JOIN skills s ON s.rowid=f.rowid
            WHERE skill_search MATCH ? AND s.bundle_id=? ORDER BY rank LIMIT 20
        """,
            (query, bundle),
        )
        best = None
        for row in rows:
            item = self.unpack(row)

            def score(trigger):
                a, b = re.findall(r"\w+", prompt.casefold()), re.findall(r"\w+", trigger.casefold())
                return max(
                    SequenceMatcher(None, a, b).ratio(), len(set(a) & set(b)) / max(1, len(set(a) | set(b)))
                )

            similarity = max(
                (score(t) for t in item[0]["intent_triggers"] if not opposed(prompt, t)), default=0
            )
            rank = (similarity, item[0].get("window_context") == window_title)
            if similarity >= 0.80 and (best is None or rank > best[0]):
                best = rank, item
        return best[1] if best else None

    def skills(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT document FROM skills ORDER BY rowid DESC")]

    def available_skill_id(self, base):
        candidate = base
        while self.db.execute("SELECT 1 FROM skills WHERE skill_id=?", (candidate,)).fetchone():
            candidate = f"{base}_{uuid4().hex[:8]}"
        return candidate

    def clear(self, *, skills=False, memory=False, runs=False, skill_id=None, bundle_id=None):
        with self.db:
            if skill_id is not None:
                rows = self.db.execute(
                    "SELECT rowid FROM skills WHERE skill_id=? AND (? IS NULL OR bundle_id=?)",
                    (skill_id, bundle_id, bundle_id),
                ).fetchall()
                if len(rows) == 1:
                    self.db.execute("DELETE FROM skill_search WHERE rowid=?", (rows[0][0],))
                    self.db.execute("DELETE FROM skills WHERE rowid=?", (rows[0][0],))
                return len(rows)
            if skills:
                self.db.execute("DELETE FROM skill_search")
                self.db.execute("DELETE FROM skills")
            if memory:
                for table in ("episode_search", "habit_search", "episodes", "user_habits"):
                    self.db.execute(f"DELETE FROM {table}")
            if runs:
                self.db.execute("DELETE FROM runs")

    def episode(self, bundle, title, summary, quirks, resolution):
        with self.db:
            row = self.db.execute(
                "INSERT INTO episodes VALUES (NULL,?,?,?,?,?,?)",
                (bundle, title, summary, quirks, resolution, stamp()),
            )
            self.db.execute(
                "INSERT INTO episode_search(rowid,summary,quirks,resolution) VALUES (?,?,?,?)",
                (row.lastrowid, summary, quirks, resolution),
            )

            self.trim_episodes()

    async def learn(self, bundle, task_id, prompt, steps, corrected=False, stuck_line=None):
        # Ground habit extraction in acknowledged actions. It stays zero-token on compiled replay.
        await asyncio.sleep(0)
        labels = [s.get("label") or s["action"] for s in steps if s["ok"]]
        if not labels:
            return
        qualifier = "after a correction" if corrected else "in this app"
        rule = stuck_line or f"For “{prompt.rstrip('.')}”, the user finishes {qualifier} with “{labels[-1]}”."
        with self.db:
            self.db.execute(
                """
                INSERT INTO user_habits VALUES (?,?,?,0.6,?)
                ON CONFLICT(bundle_id,habit_key) DO UPDATE SET habit_rule=excluded.habit_rule,
                confidence=min(0.99,user_habits.confidence+0.1),last_seen=excluded.last_seen
            """,
                (bundle, task_id, rule, stamp()),
            )
            row = self.db.execute(
                "SELECT rowid FROM user_habits WHERE bundle_id=? AND habit_key=?", (bundle, task_id)
            ).fetchone()
            self.db.execute("DELETE FROM habit_search WHERE rowid=?", (row[0],))
            self.db.execute("INSERT INTO habit_search(rowid,rule) VALUES (?,?)", (row[0], rule))

    def recall(self, bundle, prompt):
        query = terms(prompt)
        found = []
        for base, search, content, ts in (
            ("episodes", "episode_search", "resolution", "ts"),
            ("user_habits", "habit_search", "habit_rule", "last_seen"),
        ):
            rows = (
                self.db.execute(
                    f"""
                SELECT b.*, rank FROM {search} JOIN {base} b ON b.rowid={search}.rowid
                WHERE {search} MATCH ? AND b.bundle_id=? ORDER BY rank LIMIT 3
            """,
                    (query, bundle),
                ).fetchall()
                if query
                else []
            )
            fresh = self.db.execute(
                f"SELECT * FROM {base} WHERE bundle_id=? ORDER BY {ts} DESC LIMIT 3", (bundle,)
            ).fetchall()
            for r in [*rows, *fresh]:
                line = r[content]
                if base == "episodes":
                    line = f"{r['task_summary']} — {line}"
                found.append((r["rank"] if "rank" in r.keys() else 1, -r[ts], line))
        return list(dict.fromkeys(line for _, _, line in sorted(found)))[:3]

    def memory(self):
        return {
            name: [dict(r) for r in self.db.execute(f"SELECT * FROM {name} ORDER BY {ts} DESC LIMIT 100")]
            for name, ts in (("episodes", "ts"), ("user_habits", "last_seen"))
        }

    def run_result(self, run_id):
        row = self.db.execute(
            "SELECT document FROM runs WHERE json_extract(document,'$.run_id')=? ORDER BY id DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if row:
            result = json.loads(row[0])
            for key in ("price_unknown", "tokens_saved", "ms_saved"):
                result.pop(key, None)
            return result
        return None

    def log_run(self, result, bundle, price_unknown=False):
        t = result["telemetry"]
        count, latency = t["input_tokens"] + t["output_tokens"], t["total_latency_ms"]
        baseline = self.db.execute(
            """
            SELECT tokens,latency_ms FROM runs WHERE bundle_id=? AND task_id=? AND ok=1 AND
            (arm='arm_b_hybrid_ax_vlm' OR (arm='arm_c_compiled_self_heal' AND
             json_extract(document,'$.compiled')=1)) ORDER BY id DESC LIMIT 1
        """,
            (bundle, result["task_id"]),
        ).fetchone()
        entry = result | {
            "price_unknown": price_unknown,
            "tokens_saved": baseline[0] - count if baseline else None,
            "ms_saved": baseline[1] - latency if baseline else None,
        }
        with self.db:
            self.db.execute(
                "INSERT INTO runs VALUES(NULL,?,?,?,?,?,?,?)",
                (bundle, result["task_id"], result["arm"], result["ok"], count, latency, json.dumps(entry)),
            )

    def replay_savings(self):
        # Compare each successful replay with the latest *preceding* successful baseline.
        # The window spans the whole history, including databases from before this dashboard.
        row = self.db.execute("""
            WITH history AS (
                SELECT *, max(CASE WHEN ok AND (arm='arm_b_hybrid_ax_vlm' OR
                    (arm='arm_c_compiled_self_heal' AND json_extract(document,'$.compiled')))
                    THEN id END) OVER (PARTITION BY bundle_id,task_id ORDER BY id
                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS baseline
                FROM runs
            )
            SELECT coalesce(sum(json_extract(b.document,'$.telemetry.vlm_calls') -
                   json_extract(h.document,'$.telemetry.vlm_calls')),0) AS calls_avoided,
                   coalesce(sum(b.tokens-h.tokens),0) AS tokens_saved,
                   coalesce(sum(b.latency_ms-h.latency_ms),0) AS ms_saved
            FROM history h JOIN runs b ON b.id=h.baseline
            WHERE h.ok AND h.arm='arm_c_compiled_self_heal'
              AND NOT json_extract(h.document,'$.compiled')
              AND json_extract(h.document,'$.skill_id') IS NOT NULL
        """).fetchone()
        return dict(row)

    def recent(self):
        return [
            json.loads(r[0]) for r in self.db.execute("SELECT document FROM runs ORDER BY id DESC LIMIT 25")
        ]
