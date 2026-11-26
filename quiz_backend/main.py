import csv, io, json, os, secrets, sqlite3, time
from contextlib import closing
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

ADMIN_KEY = os.getenv("ADMIN_KEY", "change-me")   # set a real key before the event
DB, TIME_PER_Q = os.getenv("QUIZ_DB", "quiz.db"), 20
QUESTIONS = json.load(open("questions.json", encoding="utf-8"))  # answers stay on the server
MAX_R2 = sum(q["m"] for q in QUESTIONS)

DATABASE_URL = os.getenv("DATABASE_URL")   # set on Render to use Postgres; if empty, a local SQLite file is used

if DATABASE_URL:
    import psycopg
    from psycopg.rows import dict_row
    def run(sql, args=()):
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as c:
            cur = c.execute(sql.replace("?", "%s"), args)
            return cur.fetchall() if cur.description else []
else:
    def run(sql, args=()):
        with closing(sqlite3.connect(DB)) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute(sql, args).fetchall()
            c.commit()
        return rows

PK = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
run(f"""CREATE TABLE IF NOT EXISTS participant(
 id {PK}, name TEXT, roll TEXT UNIQUE, token TEXT, started_at DOUBLE PRECISION,
 submitted INTEGER DEFAULT 0, round1 DOUBLE PRECISION DEFAULT 0, round2 DOUBLE PRECISION DEFAULT 0,
 correct INTEGER DEFAULT 0, seconds DOUBLE PRECISION)""")
app = FastAPI()

def auth(k):
    if not secrets.compare_digest(k.encode(), ADMIN_KEY.encode()):
        raise HTTPException(401, "Wrong admin key.")

class Reg(BaseModel): name: str; roll: str
class Sub(BaseModel): token: str; answers: dict[str, int]
class R1(BaseModel): roll: str; name: str = ""; round1: float

@app.post("/api/start")
def start(r: Reg):
    name, roll = r.name.strip()[:40], r.roll.strip().upper()[:30]
    if not name or not roll: raise HTTPException(400, "Enter your name and register number.")
    old = run("SELECT token FROM participant WHERE roll=?", (roll,))
    if old and old[0]["token"]: raise HTTPException(409, "This register number has already taken the quiz.")
    token, now = secrets.token_hex(16), time.time()
    if old: run("UPDATE participant SET name=?, token=?, started_at=? WHERE roll=?", (name, token, now, roll))
    else: run("INSERT INTO participant(name,roll,token,started_at) VALUES(?,?,?,?)", (name, roll, token, now))
    qs = [{"id": i, "cat": q["cat"], "m": q["m"], "q": q["q"], "o": q["o"]} for i, q in enumerate(QUESTIONS)]
    return {"token": token, "time": TIME_PER_Q, "questions": qs}

@app.post("/api/submit")
def submit(s: Sub):
    rows = run("SELECT * FROM participant WHERE token=?", (s.token,))
    if not rows: raise HTTPException(404, "Unknown attempt.")
    p = rows[0]
    if p["submitted"]: raise HTTPException(409, "Already submitted.")
    secs = round(time.time() - p["started_at"], 1)
    correct = marks = 0
    for i, q in enumerate(QUESTIONS):
        if s.answers.get(str(i), -1) == q["a"]: correct += 1; marks += q["m"]
    answered = sum(1 for v in s.answers.values() if v >= 0)
    run("UPDATE participant SET submitted=1, round2=?, correct=?, seconds=? WHERE id=?", (marks, correct, secs, p["id"]))
    return {"round2": marks, "max": MAX_R2, "correct": correct, "wrong": max(0, answered - correct),
            "skipped": max(0, len(QUESTIONS) - answered), "seconds": secs}

ORDER = "ORDER BY round1+round2 DESC, COALESCE(seconds, 99999) ASC"
@app.get("/api/admin/board")
def admin_board(x_admin_key: str = Header("")):
    auth(x_admin_key)
    return [dict(r) for r in run(f"SELECT name, roll, round1, round2, round1+round2 AS total, correct, seconds FROM participant {ORDER}")]

@app.post("/api/admin/round1")   # enter or update Round 1 marks (out of 85)
def round1(r: R1, x_admin_key: str = Header("")):
    auth(x_admin_key)
    roll = r.roll.strip().upper()
    if not roll or not 0 <= r.round1 <= 85: raise HTTPException(400, "Enter a register number and Round 1 marks from 0 to 85.")
    run("INSERT INTO participant(name,roll,round1) VALUES(?,?,?) ON CONFLICT(roll) DO UPDATE SET round1=excluded.round1",
        (r.name.strip() or roll, roll, r.round1))
    return {"ok": True}

@app.delete("/api/admin/participant/{roll}")   # lets a person retake Round 2; keeps Round 1 marks
def reset(roll: str, x_admin_key: str = Header("")):
    auth(x_admin_key)
    run("UPDATE participant SET token=NULL, started_at=NULL, submitted=0, round2=0, correct=0, seconds=NULL WHERE roll=?", (roll.upper(),))
    return {"ok": True}

@app.delete("/api/admin/remove/{roll}")   # removes one person completely (Round 1 and Round 2)
def remove(roll: str, x_admin_key: str = Header("")):
    auth(x_admin_key)
    run("DELETE FROM participant WHERE roll=?", (roll.strip().upper(),))
    return {"ok": True}

@app.delete("/api/admin/all")   # wipes every participant and all marks; use to clear test data
def wipe(x_admin_key: str = Header("")):
    auth(x_admin_key)
    run("DELETE FROM participant")
    return {"ok": True}

@app.get("/api/admin/export")
def export(x_admin_key: str = Header("")):
    auth(x_admin_key)
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["Rank", "Name", "Register no", "Round 1 (85)", "Round 2 (15)", "Total (100)", "Seconds"])
    for k, r in enumerate(run(f"SELECT name, roll, round1, round2, round1+round2 AS total, seconds FROM participant {ORDER}"), 1):
        w.writerow([k] + [r[c] for c in r.keys()])
    return PlainTextResponse(out.getvalue(), media_type="text/csv")

@app.get("/")
def index(): return FileResponse("static/index.html")
@app.get("/admin")
def admin(): return FileResponse("static/admin.html")