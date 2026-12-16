import sqlite3

DB_PATH = "game.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            score INTEGER DEFAULT 0,
            correct INTEGER DEFAULT 0,
            total INTEGER DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            image_path TEXT NOT NULL,
            year INTEGER NOT NULL,
            event TEXT NOT NULL,
            keywords TEXT NOT NULL,
            year_tolerance INTEGER DEFAULT 0,
            added_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS answered (
            user_id INTEGER,
            question_id INTEGER,
            PRIMARY KEY (user_id, question_id)
        )
    """)
    conn.commit()
    conn.close()

# ---------- Вопросы ----------

def add_question(image_path, year, event, keywords, year_tolerance=0, added_by=None):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO questions (image_path, year, event, keywords, year_tolerance, added_by)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (image_path, year, event, keywords, year_tolerance, added_by)
    )
    qid = cur.lastrowid
    conn.commit()
    conn.close()
    return qid

def get_question(qid):
    if qid is None:
        return None
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM questions WHERE id=?", (qid,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None

def get_all_questions():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM questions ORDER BY id")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows

def delete_question(qid) -> bool:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM questions WHERE id=?", (qid,))
    deleted = cur.rowcount > 0
    cur.execute("DELETE FROM answered WHERE question_id=?", (qid,))
    conn.commit()
    conn.close()
    return deleted

def count_questions():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM questions")
    n = cur.fetchone()[0]
    conn.close()
    return n

# ---------- Пользователи ----------

def get_user(user_id, username=""):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id, username, score, correct, total FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    if not row:
        cur.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", (user_id, username))
        conn.commit()
        row = (user_id, username, 0, 0, 0)
    conn.close()
    return {"user_id": row[0], "username": row[1], "score": row[2], "correct": row[3], "total": row[4]}

def add_result(user_id, correct: bool, points: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE users SET total = total + 1 WHERE user_id=?", (user_id,))
    if correct:
        cur.execute(
            "UPDATE users SET score = score + ?, correct = correct + 1 WHERE user_id=?",
            (points, user_id)
        )
    conn.commit()
    conn.close()

def mark_answered(user_id, question_id) -> bool:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM answered WHERE user_id=? AND question_id=?", (user_id, question_id))
    already = cur.fetchone() is not None
    if not already:
        cur.execute("INSERT INTO answered (user_id, question_id) VALUES (?, ?)", (user_id, question_id))
        conn.commit()
    conn.close()
    return already

def get_top_users(limit=10):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        SELECT username, score, correct, total FROM users
        WHERE total > 0
        ORDER BY score DESC LIMIT ?
    """, (limit,))
    rows = cur.fetchall()
    conn.close()
    return rows