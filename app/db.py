import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS macro_reports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at INTEGER, score INTEGER, bias TEXT, summary TEXT,
  factors TEXT, headlines TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS strategies(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id TEXT, created_at INTEGER, source TEXT, market_view TEXT,
  name TEXT, timeframe TEXT, side TEXT,
  entry_low REAL, entry_high REAL, tp1 REAL, tp2 REAL, sl REAL, init_sl REAL,
  leverage INTEGER, confidence INTEGER, valid_until INTEGER, reasons TEXT, margin REAL,
  status TEXT, entry_price REAL, opened_at INTEGER, closed_at INTEGER, exit_price REAL,
  remaining REAL DEFAULT 1, realized REAL DEFAULT 0, fees REAL DEFAULT 0,
  tp1_hit INTEGER DEFAULT 0, result TEXT
);
CREATE INDEX IF NOT EXISTS idx_strat_status ON strategies(status);
CREATE INDEX IF NOT EXISTS idx_strat_batch ON strategies(batch_id);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ai_calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at INTEGER, kind TEXT, model TEXT, ok INTEGER, latency_ms INTEGER,
  prompt_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER, error TEXT,
  prompt TEXT, response TEXT
);
CREATE INDEX IF NOT EXISTS idx_ai_created ON ai_calls(created_at);
CREATE TABLE IF NOT EXISTS analysis_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at INTEGER, trigger TEXT, source TEXT, price REAL, macro_score INTEGER,
  market_view TEXT, decisions TEXT, summary TEXT, entered INTEGER, error TEXT
);
"""

STRAT_COLS = [
    "batch_id", "created_at", "source", "market_view", "name", "timeframe", "side",
    "entry_low", "entry_high", "tp1", "tp2", "sl", "init_sl", "leverage", "confidence",
    "valid_until", "reasons", "margin", "status", "entry_price", "opened_at", "closed_at",
    "exit_price", "remaining", "realized", "fees", "tp1_hit", "result", "entry_type", "risk_pct", "risk_usdt", "funding",
]
MUTABLE_COLS = [
    "sl", "status", "margin", "leverage", "risk_pct", "risk_usdt", "entry_price", "opened_at", "closed_at", "exit_price",
    "remaining", "realized", "fees", "funding", "tp1_hit", "result",
]


class DB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # tăng mỗi khi bảng strategies đổi -> làm mất hiệu lực cache (chỉ 1 tiến trình ghi nên đủ chính xác)
        self.version = 0
        self._memo: dict = {}
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(strategies)")}
        if "entry_type" not in cols:
            self.conn.execute("ALTER TABLE strategies ADD COLUMN entry_type TEXT DEFAULT 'limit'")
        for col in ("risk_pct", "risk_usdt", "funding"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE strategies ADD COLUMN {col} REAL")
        self.conn.commit()

    def memo(self, name: str, fn, extra=()):
        """Cache kết quả `fn()` cho tới khi dữ liệu strategies đổi (hoặc `extra` đổi)."""
        key = (self.version, extra)
        hit = self._memo.get(name)
        if hit and hit[0] == key:
            return hit[1]
        val = fn()
        self._memo[name] = (key, val)
        return val

    def _q(self, sql: str, args=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # ---------- settings ----------
    def get_settings(self) -> dict:
        return {r["key"]: json.loads(r["value"]) for r in self._q("SELECT key, value FROM settings")}

    def set_settings(self, values: dict):
        self.conn.executemany(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [(k, json.dumps(v)) for k, v in values.items()],
        )
        self.conn.commit()

    def reset_paper(self):
        """Xoá toàn bộ lịch sử chiến thuật / lệnh giả lập và nhật ký phân tích."""
        self.conn.execute("DELETE FROM strategies")
        self.conn.execute("DELETE FROM analysis_runs")
        self.conn.commit()
        self.version += 1

    # ---------- nhật ký gọi AI (prompt/response thô, token, độ trễ) ----------
    AI_KEEP_FULL = 100        # chỉ giữ nguyên văn prompt/response của N lượt gần nhất
    AI_KEEP_DAYS = 30         # xoá hẳn bản ghi cũ hơn N ngày

    def add_ai_call(self, r: dict) -> int:
        cur = self.conn.execute(
            "INSERT INTO ai_calls(created_at,kind,model,ok,latency_ms,prompt_tokens,output_tokens,total_tokens,error,prompt,response)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (int(time.time()), r.get("kind"), r.get("model"), 1 if r.get("ok") else 0, r.get("latency_ms"),
             r.get("prompt_tokens"), r.get("output_tokens"), r.get("total_tokens"), r.get("error"),
             r.get("prompt"), r.get("response")),
        )
        new_id = cur.lastrowid
        # dọn: bỏ nội dung nặng của bản ghi cũ, xoá bản ghi quá hạn (số liệu token/độ trễ vẫn giữ 30 ngày)
        self.conn.execute("UPDATE ai_calls SET prompt=NULL, response=NULL WHERE id <= ? AND prompt IS NOT NULL",
                          (new_id - self.AI_KEEP_FULL,))
        self.conn.execute("DELETE FROM ai_calls WHERE created_at < ?", (int(time.time()) - self.AI_KEEP_DAYS * 86400,))
        self.conn.commit()
        return new_id

    def list_ai_calls(self, limit: int = 30) -> list[dict]:
        return self._q(
            "SELECT id,created_at,kind,model,ok,latency_ms,prompt_tokens,output_tokens,total_tokens,error,"
            "(prompt IS NOT NULL) AS has_text FROM ai_calls ORDER BY id DESC LIMIT ?", (int(limit),))

    def get_ai_call(self, call_id: int) -> dict | None:
        rows = self._q("SELECT * FROM ai_calls WHERE id=?", (int(call_id),))
        return rows[0] if rows else None

    def ai_usage(self, since: int) -> dict:
        r = self._q(
            "SELECT COUNT(*) n, COALESCE(SUM(ok),0) ok, COALESCE(SUM(total_tokens),0) tokens,"
            " AVG(latency_ms) avg_ms, COALESCE(MAX(id),0) last_id FROM ai_calls WHERE created_at >= ?", (since,))[0]
        last_err = self._q("SELECT error FROM ai_calls WHERE ok=0 ORDER BY id DESC LIMIT 1")
        return {
            "calls_24h": r["n"], "ok_24h": r["ok"], "tokens_24h": r["tokens"],
            "avg_ms": round(r["avg_ms"]) if r["avg_ms"] is not None else None,
            "last_id": self._q("SELECT COALESCE(MAX(id),0) m FROM ai_calls")[0]["m"],
            "last_error": last_err[0]["error"] if last_err else None,
        }

    # ---------- nhật ký phân tích ----------
    def add_run(self, r: dict) -> int:
        cur = self.conn.execute(
            "INSERT INTO analysis_runs(created_at,trigger,source,price,macro_score,market_view,decisions,summary,entered,error)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (r["created_at"], r["trigger"], r["source"], r["price"], r.get("macro_score"), r.get("market_view"),
             json.dumps(r.get("decisions", []), ensure_ascii=False), r.get("summary"), r.get("entered", 0), r.get("error")),
        )
        self.conn.commit()
        return cur.lastrowid

    def list_runs(self, limit: int = 50, before_id: int | None = None) -> list[dict]:
        sql, args = "SELECT * FROM analysis_runs", []
        if before_id:
            sql += " WHERE id < ?"
            args.append(before_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        rows = self._q(sql, args)
        for r in rows:
            r["decisions"] = json.loads(r["decisions"] or "[]")
        return rows

    def last_run_id(self) -> int:
        row = self.conn.execute("SELECT MAX(id) FROM analysis_runs").fetchone()
        return row[0] or 0

    # ---------- macro ----------
    def save_macro(self, m: dict):
        self.conn.execute(
            "INSERT INTO macro_reports(created_at,score,bias,summary,factors,headlines,source) VALUES(?,?,?,?,?,?,?)",
            (m["created_at"], m["score"], m["bias"], m["summary"],
             json.dumps(m["factors"], ensure_ascii=False),
             json.dumps(m["headlines"], ensure_ascii=False), m["source"]),
        )
        self.conn.commit()

    def latest_macro(self) -> dict | None:
        rows = self._q("SELECT * FROM macro_reports ORDER BY id DESC LIMIT 1")
        if not rows:
            return None
        r = rows[0]
        r["factors"] = json.loads(r["factors"] or "[]")
        r["headlines"] = json.loads(r["headlines"] or "[]")
        return r

    # ---------- strategies ----------
    @staticmethod
    def _decode(rows: list[dict]) -> list[dict]:
        for r in rows:
            r["reasons"] = json.loads(r.get("reasons") or "[]")
        return rows

    def insert_strategy(self, s: dict) -> dict:
        vals = [json.dumps(s["reasons"], ensure_ascii=False) if c == "reasons" else s.get(c) for c in STRAT_COLS]
        cur = self.conn.execute(
            f"INSERT INTO strategies({','.join(STRAT_COLS)}) VALUES({','.join('?' * len(STRAT_COLS))})", vals
        )
        self.conn.commit()
        self.version += 1
        s["id"] = cur.lastrowid
        return s

    def update_strategy(self, s: dict):
        self.conn.execute(
            f"UPDATE strategies SET {','.join(c + '=?' for c in MUTABLE_COLS)} WHERE id=?",
            [s.get(c) for c in MUTABLE_COLS] + [s["id"]],
        )
        self.conn.commit()
        self.version += 1

    def cancel_pending(self):
        self.conn.execute(
            "UPDATE strategies SET status='cancelled', result='CANCELLED', closed_at=? WHERE status='pending'",
            (int(time.time()),),
        )
        self.conn.commit()
        self.version += 1

    def active_strategies(self) -> list[dict]:
        return self._decode(self._q("SELECT * FROM strategies WHERE status IN ('pending','open') ORDER BY id"))

    def latest_batch(self) -> dict | None:
        rows = self._q("SELECT batch_id, created_at, source, market_view FROM strategies ORDER BY id DESC LIMIT 1")
        return rows[0] if rows else None

    def visible_strategies(self) -> list[dict]:
        b = self.latest_batch()
        bid = b["batch_id"] if b else ""
        return self._decode(self._q(
            "SELECT * FROM strategies WHERE status IN ('pending','open') OR batch_id=? ORDER BY "
            "CASE status WHEN 'open' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, id DESC",
            (bid,),
        ))

    def closed_trades(self, limit: int | None = None, newest_first=False) -> list[dict]:
        order = "DESC" if newest_first else "ASC"
        sql = f"SELECT * FROM strategies WHERE status='closed' ORDER BY closed_at {order}, id {order}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self._decode(self._q(sql))
