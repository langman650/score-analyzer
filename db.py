"""SQLite 数据层：用户/会话/验证码 + 考试/成绩/错题/设置。

设计要点：
- 手机号 = 唯一账号（users.phone 唯一索引）。身份永远是 user_id，昵称只用于显示。
- 数据隔离（安全底线）：exams / scores / mistakes 全部挂 user_id，所有查询强制带
  WHERE user_id=当前用户——漏一条就串数据。settings 也按用户分开。
- 老库迁移：现有表自动补 user_id 列（默认 0 = 无主数据），可用 migrate_legacy.py
  把无主数据归到某个账号。
- 错题表带 status：pending(待确认) / confirmed(已确认)。提取结果先以 pending 入库，
  前端「确认/修改」页改完才转 confirmed，识别错误不会直接落成有效数据。
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import config


def _conn() -> sqlite3.Connection:
    config.UPLOAD_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def _db():
    """统一的连接上下文：commit 后一定 close，避免句柄堆积导致 database is locked。"""
    conn = _conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure_column(c: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    """老库自动迁移：缺列就 ALTER TABLE 加上（NOT NULL 必须带默认值）。"""
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    if col not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init_db() -> None:
    with _db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            phone         TEXT NOT NULL UNIQUE,      -- 手机号 = 唯一账号
            password_hash TEXT NOT NULL,             -- pbkdf2: salt$hash
            nickname      TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            is_admin      INTEGER NOT NULL DEFAULT 0, -- 1=管理员（可看用户管理、建号）
            login_count   INTEGER NOT NULL DEFAULT 0  -- 累计登录次数
        );

        CREATE TABLE IF NOT EXISTS sessions (
            token      TEXT PRIMARY KEY,             -- 登录后发 token，后续请求带 token 认身份
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

        -- 登录失败锁定：同手机号连续输错 N 次锁 M 分钟，防止线上慢速爆破密码
        CREATE TABLE IF NOT EXISTS login_attempts (
            phone        TEXT PRIMARY KEY,
            fail_count   INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT                       -- ISO 时间，未锁为 NULL
        );

        CREATE TABLE IF NOT EXISTS sms_codes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            phone      TEXT NOT NULL,
            purpose    TEXT NOT NULL,                -- register / reset，码与用途绑定
            code       TEXT NOT NULL,                -- 6 位纯数字
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used       INTEGER DEFAULT 0,            -- 用完即焚：验证成功即失效
            fail_count INTEGER DEFAULT 0            -- 输错累计，5 次作废
        );
        CREATE INDEX IF NOT EXISTS idx_sms_phone ON sms_codes(phone, purpose);

        CREATE TABLE IF NOT EXISTS exams (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL DEFAULT 0 REFERENCES users(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,                -- 考试名，如「初二上期中」
            exam_date  TEXT NOT NULL,                -- YYYY-MM-DD，按此排序
            note       TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS scores (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL DEFAULT 0 REFERENCES users(id) ON DELETE CASCADE,
            exam_id     INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
            subject     TEXT NOT NULL,               -- 科目，不限（语文/数学/英语/物理…）
            score       REAL NOT NULL,               -- 绝对分
            full_score  REAL NOT NULL,               -- 满分
            rank        INTEGER,                     -- 名次，越小越好
            rank_total  INTEGER,                     -- 排名口径（参与排名总人数）
            score_rate  REAL NOT NULL,               -- 得分率 %，= score/full*100
            UNIQUE(exam_id, subject)
        );

        CREATE TABLE IF NOT EXISTS mistakes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id        INTEGER NOT NULL DEFAULT 0 REFERENCES users(id) ON DELETE CASCADE,
            exam_id        INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
            subject        TEXT NOT NULL,
            question_no    TEXT,                     -- 题号，可能是「第3题」「3」或大题号
            question_text  TEXT,                     -- 题目原文（提取，可空）
            student_answer TEXT,                     -- 学生答案（提取，可空）
            error_type     TEXT,                     -- 计算错误/概念不清/审题失误/空白
            knowledge_point TEXT,                    -- 知识点
            correct_answer TEXT,                     -- 正确答案（提取，可空）
            solution       TEXT,                     -- 解题过程/思路（数理化，提取，可空）
            question_image TEXT,                     -- 题目原图（从试卷按 bbox 裁出的缩略图相对路径，可空）
            status         TEXT DEFAULT 'pending',   -- pending 待确认 / confirmed 已确认
            created_at     TEXT NOT NULL
        );

        -- 用户设置表（警戒线阈值按用户隔离；老的全局 settings 表保留不再使用）
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            key     TEXT NOT NULL,
            value   TEXT NOT NULL,
            PRIMARY KEY (user_id, key)
        );

        -- 错题重练：每道已确认错题一条复习计划（简化艾宾浩斯）
        -- box = 记忆阶段（0~REVIEW_MAX_BOX），做对 +1、做错归 0；
        -- due_date = 下次复习日期（YYYY-MM-DD），≤ 今天即到期进入「今日重练」；
        -- last_review / review_count 记录最近一次复习时间与累计复习次数（统计用）。
        CREATE TABLE IF NOT EXISTS review_plan (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            mistake_id   INTEGER NOT NULL REFERENCES mistakes(id) ON DELETE CASCADE,
            box          INTEGER NOT NULL DEFAULT 0,
            due_date     TEXT NOT NULL,
            last_review  TEXT,
            review_count INTEGER NOT NULL DEFAULT 0,
            UNIQUE(user_id, mistake_id)
        );
        CREATE INDEX IF NOT EXISTS idx_review_due ON review_plan(user_id, due_date);

        -- 学生档案：一个账号可挂多个孩子，业务数据（考试/成绩/错题/复习）都归属到具体学生。
        -- 数据隔离从 user_id 细化到 user_id + student_id——跨学生不串数据。
        CREATE TABLE IF NOT EXISTS students (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,                -- 学生昵称，如「小明」「大宝」
            created_at TEXT NOT NULL,
            UNIQUE(user_id, name)
        );
        CREATE INDEX IF NOT EXISTS idx_students_user ON students(user_id);

        -- ================= ToB 多租户（教培机构/辅导班）=================
        -- 机构 = 租户。机构内成员（老师/管理员）共享机构数据，跨机构完全隔离。
        -- 与 C 端（一个家长一个账号管自己的孩子）互不影响，两张网络独立。
        CREATE TABLE IF NOT EXISTS orgs (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL,                -- 机构名
            owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at    TEXT NOT NULL
        );

        -- 机构成员：一个用户可加入多个机构，一个机构有多个成员。
        -- role：owner(创建者) / admin(管理员) / teacher(老师)。owner 与 orgs.owner_user_id 对应。
        CREATE TABLE IF NOT EXISTS org_members (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id     INTEGER NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role       TEXT NOT NULL DEFAULT 'teacher',
            created_at TEXT NOT NULL,
            UNIQUE(org_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_org_members_org ON org_members(org_id);
        CREATE INDEX IF NOT EXISTS idx_org_members_user ON org_members(user_id);

        -- 班级：属于某机构，老师按班级管理学生。
        CREATE TABLE IF NOT EXISTS classes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id     INTEGER NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,                -- 班名，如「初二数学提高班」
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_classes_org ON classes(org_id);

        -- 机构学生池：机构下的学员，独立于 C 端 students（家长的孩子）。
        CREATE TABLE IF NOT EXISTS org_students (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id     INTEGER NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,                -- 学员姓名
            phone      TEXT DEFAULT '',              -- 可选：家长手机号
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_org_students_org ON org_students(org_id);

        -- 学生入班：机构学生与班级多对多（一个学生可同时上多个班）。
        CREATE TABLE IF NOT EXISTS class_students (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            org_student_id INTEGER NOT NULL REFERENCES org_students(id) ON DELETE CASCADE,
            created_at     TEXT NOT NULL,
            UNIQUE(class_id, org_student_id)
        );
        CREATE INDEX IF NOT EXISTS idx_class_students_class ON class_students(class_id);
        CREATE INDEX IF NOT EXISTS idx_class_students_student ON class_students(org_student_id);

        -- 机构错题：老师给班级学生录入的错题，独立于 C 端 mistakes（家长录的）。
        -- 错因字段与 C 端同口径（四分类），便于未来统一导出/分析。
        CREATE TABLE IF NOT EXISTS org_mistakes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id         INTEGER NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            org_student_id INTEGER NOT NULL REFERENCES org_students(id) ON DELETE CASCADE,
            subject        TEXT NOT NULL,
            question_no    TEXT,
            question_text  TEXT,
            student_answer TEXT,
            error_type     TEXT,                -- 计算错误/概念不清/审题失误/空白/未分类
            knowledge_point TEXT,
            correct_answer TEXT,
            solution       TEXT,
            created_at     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_org_mistakes_class ON org_mistakes(class_id);
        CREATE INDEX IF NOT EXISTS idx_org_mistakes_student ON org_mistakes(org_student_id);
        CREATE INDEX IF NOT EXISTS idx_org_mistakes_org ON org_mistakes(org_id);

        -- 机构成绩：老师给班级学生录入的科目成绩，独立于 C 端 scores。
        CREATE TABLE IF NOT EXISTS org_scores (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id         INTEGER NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            org_student_id INTEGER NOT NULL REFERENCES org_students(id) ON DELETE CASCADE,
            subject        TEXT NOT NULL,
            score          REAL NOT NULL,
            full_score     REAL NOT NULL,
            score_rate     REAL NOT NULL,       -- score/full_score*100
            created_at     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_org_scores_class ON org_scores(class_id);
        CREATE INDEX IF NOT EXISTS idx_org_scores_student ON org_scores(org_student_id);
        CREATE INDEX IF NOT EXISTS idx_org_scores_org ON org_scores(org_id);
        """)
        # 老库迁移：业务表缺 user_id 列就补上（默认 0 = 无主数据）。
        # 必须在建索引之前补列，否则索引引用的 user_id 不存在。
        _ensure_column(c, "exams", "user_id", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "scores", "user_id", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "mistakes", "user_id", "INTEGER NOT NULL DEFAULT 0")
        # 用户表新字段：管理员标识 + 登录次数（老库补列）
        _ensure_column(c, "users", "is_admin", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "users", "login_count", "INTEGER NOT NULL DEFAULT 0")
        # 考试缩略图：识别后压缩留存的原图缩略图相对路径（相对 uploads/<uid>/thumb/），
        # 空字符串 = 没有图（老数据/未上传）。原图不保留，只留压缩版省空间。
        _ensure_column(c, "exams", "image", "TEXT DEFAULT ''")
        # 错题新字段：正确答案 + 解题过程（老库补列）
        _ensure_column(c, "mistakes", "correct_answer", "TEXT")
        _ensure_column(c, "mistakes", "solution", "TEXT")
        _ensure_column(c, "mistakes", "question_image", "TEXT")
        # V2：AI 补写的解题过程（与人工确认过的 solution 分开存，不覆盖）
        _ensure_column(c, "mistakes", "ai_solution", "TEXT")
        _ensure_column(c, "mistakes", "ai_solution_status", "TEXT")
        # 错因验收：判断依据（evidence）+ 错因分类置信度（confidence，REAL 存 0~100 或 NULL）。
        # confidence 是模型对 error_type 分类的把握，只做展示标记，不改 error_type 本身。
        _ensure_column(c, "mistakes", "evidence", "TEXT DEFAULT ''")
        _ensure_column(c, "mistakes", "confidence", "REAL DEFAULT NULL")
        # 多学生档案：业务表加 student_id（默认 0 = 未分配，待迁移归到默认学生）
        _ensure_column(c, "exams", "student_id", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "scores", "student_id", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "mistakes", "student_id", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(c, "review_plan", "student_id", "INTEGER NOT NULL DEFAULT 0")
        c.executescript("""
        CREATE INDEX IF NOT EXISTS idx_exams_user ON exams(user_id);
        CREATE INDEX IF NOT EXISTS idx_exams_student ON exams(user_id, student_id);
        CREATE INDEX IF NOT EXISTS idx_scores_exam ON scores(exam_id);
        CREATE INDEX IF NOT EXISTS idx_scores_user ON scores(user_id);
        CREATE INDEX IF NOT EXISTS idx_scores_student ON scores(user_id, student_id);
        CREATE INDEX IF NOT EXISTS idx_mistakes_exam ON mistakes(exam_id);
        CREATE INDEX IF NOT EXISTS idx_mistakes_user ON mistakes(user_id);
        CREATE INDEX IF NOT EXISTS idx_mistakes_status ON mistakes(status);
        CREATE INDEX IF NOT EXISTS idx_mistakes_student ON mistakes(user_id, student_id);
        """)
        _ensure_settings_row(c)


def _ensure_settings_row(c: sqlite3.Connection) -> None:
    """老 settings 表里的全局阈值迁一份到 id=1 的默认用户设置（存在该用户时）。"""
    c.execute("""CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)""")
    rows = dict(c.execute("SELECT key, value FROM settings").fetchall())
    if rows:
        has_default_user = c.execute("SELECT id FROM users WHERE id=1").fetchone()
        if has_default_user:
            for k, v in rows.items():
                c.execute("INSERT INTO user_settings(user_id,key,value) VALUES(1,?,?) "
                          "ON CONFLICT(user_id,key) DO NOTHING", (k, v))


# ================= 用户 / 会话 / 验证码 =================

def create_user(phone: str, password_hash: str, nickname: str) -> int | None:
    """创建用户。手机号已存在返回 None（调用方先查重，这里再兜一层唯一索引）。"""
    with _db() as c:
        try:
            cur = c.execute(
                "INSERT INTO users(phone, password_hash, nickname, created_at) VALUES(?,?,?,?)",
                (phone, password_hash, nickname, _now()))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


def get_user_by_phone(phone: str) -> dict | None:
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE phone=?", (phone,)).fetchone()
        return dict(row) if row else None


def get_user(uid: int) -> dict | None:
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        return dict(row) if row else None


def is_admin(uid: int) -> bool:
    """判断是否管理员：优先看 users.is_admin 字段，其次兜底 id=1（首个账号默认管理员）。"""
    with _db() as c:
        row = c.execute("SELECT is_admin FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return False
        return bool(row["is_admin"]) or uid == 1


def set_admin(uid: int, is_admin_flag: bool) -> None:
    with _db() as c:
        c.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if is_admin_flag else 0, uid))


def bump_login_count(uid: int) -> None:
    """登录成功后调用：累计登录次数 +1。"""
    with _db() as c:
        c.execute("UPDATE users SET login_count=login_count+1 WHERE id=?", (uid,))


# ---- 登录失败锁定（暴力破解防护）----
# 计数按手机号（不是 uid）：不存在的手机号也计入，避免攻击者换不存在的号试密码。

def login_locked_seconds(phone: str) -> int:
    """返回还需锁定多少秒（0 表示未锁）。锁到期自动清零失败计数。"""
    with _db() as c:
        row = c.execute("SELECT fail_count, locked_until FROM login_attempts WHERE phone=?",
                        (phone,)).fetchone()
        if not row:
            return 0
        if row["locked_until"]:
            left = (datetime.fromisoformat(row["locked_until"]) - datetime.now()).total_seconds()
            if left > 0:
                return int(left) + 1
            c.execute("UPDATE login_attempts SET fail_count=0, locked_until=NULL WHERE phone=?",
                      (phone,))
        return 0


def login_fail(phone: str) -> int:
    """记一次失败，返回当前连续失败次数。达到上限时锁定，返回 -1 表示本次触发锁定。"""
    with _db() as c:
        row = c.execute("SELECT fail_count, locked_until FROM login_attempts WHERE phone=?",
                        (phone,)).fetchone()
        # 锁已过期：从 0 重新计数
        if row and row["locked_until"] and \
                datetime.fromisoformat(row["locked_until"]) <= datetime.now():
            row = None
            c.execute("UPDATE login_attempts SET fail_count=0, locked_until=NULL WHERE phone=?",
                      (phone,))
        fails = (row["fail_count"] if row else 0) + 1
        if fails >= config.LOGIN_MAX_FAILS:
            until = (datetime.now() + timedelta(minutes=config.LOGIN_LOCK_MINUTES)).isoformat()
            c.execute("""INSERT INTO login_attempts(phone,fail_count,locked_until) VALUES(?,?,?)
                         ON CONFLICT(phone) DO UPDATE SET fail_count=excluded.fail_count,
                         locked_until=excluded.locked_until""", (phone, fails, until))
            return -1
        c.execute("""INSERT INTO login_attempts(phone,fail_count,locked_until) VALUES(?,?,NULL)
                     ON CONFLICT(phone) DO UPDATE SET fail_count=excluded.fail_count,
                     locked_until=NULL""", (phone, fails))
        return fails


def login_success(phone: str) -> None:
    """登录成功：清零该手机号的失败计数和锁定。"""
    with _db() as c:
        c.execute("DELETE FROM login_attempts WHERE phone=?", (phone,))


def list_users() -> list[dict]:
    """管理员视角：全部用户（含管理员标识、登录次数）。
    is_admin 用「列值 or id==1」兜底，与 is_admin() 判定一致。"""
    with _db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id, phone, nickname, created_at, is_admin, login_count "
            "FROM users ORDER BY id")]
    for r in rows:
        r["is_admin"] = bool(r["is_admin"]) or r["id"] == 1
    return rows


def update_password(uid: int, password_hash: str) -> None:
    """设新密码后旧密码立即失效（哈希换掉）。"""
    with _db() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, uid))


def clear_sessions(uid: int, except_token: str | None = None) -> None:
    """作废某用户的会话（改密/找回后调用，踢掉拿旧密码换来的登录态）。
    except_token 用于「修改密码」场景：保留当前会话，只踢其他设备。"""
    with _db() as c:
        if except_token:
            c.execute("DELETE FROM sessions WHERE user_id=? AND token!=?", (uid, except_token))
        else:
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))


def update_nickname(uid: int, nickname: str) -> None:
    with _db() as c:
        c.execute("UPDATE users SET nickname=? WHERE id=?", (nickname, uid))


def save_session(token: str, user_id: int, created: datetime, expires: datetime) -> None:
    with _db() as c:
        c.execute("INSERT INTO sessions(token,user_id,created_at,expires_at) VALUES(?,?,?,?)",
                  (token, user_id, created.strftime("%Y-%m-%d %H:%M:%S"),
                   expires.strftime("%Y-%m-%d %H:%M:%S")))


def delete_session(token: str) -> None:
    with _db() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (token,))


def delete_expired_sessions(now: datetime) -> None:
    with _db() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now.strftime("%Y-%m-%d %H:%M:%S"),))


def get_session_user(token: str) -> dict | None:
    with _db() as c:
        row = c.execute(
            "SELECT s.user_id, s.expires_at, u.phone, u.nickname "
            "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
            (token,)).fetchone()
        return dict(row) if row else None


def save_sms_code(phone: str, purpose: str, code: str, now: datetime, ttl: int) -> None:
    exp = (now + timedelta(seconds=ttl)).strftime("%Y-%m-%d %H:%M:%S")
    with _db() as c:
        c.execute("INSERT INTO sms_codes(phone,purpose,code,created_at,expires_at) "
                  "VALUES(?,?,?,?,?)",
                  (phone, purpose, code, now.strftime("%Y-%m-%d %H:%M:%S"), exp))


def sms_recently_sent(phone: str, now: datetime, seconds: int) -> bool:
    since = (now - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")
    with _db() as c:
        row = c.execute("SELECT 1 FROM sms_codes WHERE phone=? AND created_at>? LIMIT 1",
                        (phone, since)).fetchone()
        return row is not None


def sms_sent_today(phone: str, now: datetime) -> int:
    day = now.strftime("%Y-%m-%d")
    with _db() as c:
        return c.execute("SELECT COUNT(*) FROM sms_codes WHERE phone=? AND created_at LIKE ?",
                         (phone, f"{day}%")).fetchone()[0]


def get_active_sms_code(phone: str, purpose: str) -> dict | None:
    """取该手机号+用途下最新的未使用验证码（码与用途绑定，注册的码不能拿去重置密码）。"""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM sms_codes WHERE phone=? AND purpose=? AND used=0 "
            "ORDER BY id DESC LIMIT 1", (phone, purpose)).fetchone()
        return dict(row) if row else None


def last_sms_code(phone: str, purpose: str) -> dict | None:
    """取该手机号+用途下最近一条验证码（含已用/已过期），用于给出准确提示：
    「已使用失效」和「已过期」是两回事，别让用户以为白等 5 分钟。"""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM sms_codes WHERE phone=? AND purpose=? ORDER BY id DESC LIMIT 1",
            (phone, purpose)).fetchone()
        return dict(row) if row else None


def bump_sms_fail(code_id: int) -> None:
    with _db() as c:
        c.execute("UPDATE sms_codes SET fail_count=fail_count+1 WHERE id=?", (code_id,))


def mark_sms_used(code_id: int) -> None:
    with _db() as c:
        c.execute("UPDATE sms_codes SET used=1 WHERE id=?", (code_id,))


# ================= 设置（警戒线阈值，按用户隔离） =================

DEFAULT_SETTINGS = {
    "red_line_score_rate": config.RED_LINE_SCORE_RATE,
    "red_line_rank": config.RED_LINE_RANK,
}


def get_settings(user_id: int) -> dict:
    with _db() as c:
        rows = dict(c.execute(
            "SELECT key, value FROM user_settings WHERE user_id=?", (user_id,)).fetchall())
    return {
        "red_line_score_rate": float(rows.get("red_line_score_rate",
                                              DEFAULT_SETTINGS["red_line_score_rate"])),
        "red_line_rank": int(rows.get("red_line_rank", DEFAULT_SETTINGS["red_line_rank"])),
    }


def set_setting(user_id: int, key: str, value) -> None:
    with _db() as c:
        c.execute("INSERT INTO user_settings(user_id,key,value) VALUES(?,?,?) "
                  "ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value",
                  (user_id, key, str(value)))


# ================= 考试（全部强制带 user_id） =================

def add_exam(user_id: int, student_id: int, name: str, exam_date: str,
             note: str = "", image: str = "") -> int:
    with _db() as c:
        cur = c.execute("INSERT INTO exams(user_id, student_id, name, exam_date, note, image) "
                        "VALUES(?,?,?,?,?,?)",
                        (user_id, student_id, name, exam_date, note, image))
        return cur.lastrowid


def set_exam_image(user_id: int, student_id: int, exam_id: int, image: str) -> bool:
    """把识别后生成的缩略图路径挂到考试上（带属主+学生校验，只更新本人本学生考试）。"""
    with _db() as c:
        cur = c.execute("UPDATE exams SET image=? WHERE id=? AND user_id=? AND student_id=?",
                        (image, exam_id, user_id, student_id))
        return cur.rowcount > 0


def list_exams(user_id: int, student_id: int) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM exams WHERE user_id=? AND student_id=? ORDER BY exam_date ASC",
            (user_id, student_id))]


def get_exam(user_id: int, student_id: int, exam_id: int) -> dict | None:
    """带属主+学生校验的取单条：不是本人/本学生的考试返回 None。"""
    with _db() as c:
        row = c.execute("SELECT * FROM exams WHERE id=? AND user_id=? AND student_id=?",
                        (exam_id, user_id, student_id)).fetchone()
        return dict(row) if row else None


def find_exam(user_id: int, student_id: int, name: str, exam_date: str) -> dict | None:
    """按 用户+学生+考试名+日期 找已有考试，用于入库去重（F6）。
    返回最早那条，附带该考试已有的科目，方便前端提示「覆盖还是新建」。"""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM exams WHERE user_id=? AND student_id=? AND name=? AND exam_date=? "
            "ORDER BY id LIMIT 1",
            (user_id, student_id, name, exam_date)).fetchone()
        if not row:
            return None
        exam = dict(row)
        exam["subjects"] = [r["subject"] for r in c.execute(
            "SELECT subject FROM scores WHERE exam_id=? ORDER BY subject", (exam["id"],))]
        return exam


def delete_exam(user_id: int, student_id: int, exam_id: int) -> bool:
    """删除考试：带属主+学生校验。成绩与错题靠外键 ON DELETE CASCADE 一起清掉
    （_conn() 已开 PRAGMA foreign_keys=ON）。不是本人/本学生的考试返回 False。"""
    with _db() as c:
        cur = c.execute("DELETE FROM exams WHERE id=? AND user_id=? AND student_id=?",
                        (exam_id, user_id, student_id))
        return cur.rowcount > 0


def merge_duplicate_exams(user_id: int | None = None) -> list[dict]:
    """把同名同日期的重复考试合并成一条（F6 收尾：同一次考试不该拆成两张卡片）。

    判定「同一场考试」的口径与入库去重完全一致——同一用户 + 学生 + 考试名 + 考试日期。
    修复前的重复入库留下了脏数据：一场考试两条 exams 记录，页面上并排两张卡片、
    曲线上同一天重复打点、错题也翻倍。

    合并策略（宁保不丢）：
      - 保留 id 最小的一条（最早创建，曲线按日期排序时本来排在最前）；
      - 重复条的成绩并入保留条：同科目冲突时以后写入的那份为准，名次/排名人数
        等可空字段互相补全，绝不因为合并把已有数值抹成空；
      - 错题整体迁移到保留条，再按「科目+题号+题干」去掉完全重复的题；
      - 最后删除多余的 exams 记录（此时成绩与错题都已迁走）。
    user_id 传 None 表示处理全库（启动自愈用）。返回被合并的组，供日志与接口告知。

    重要：分组必须含 student_id——两个孩子在同一天有同名考试（如都叫「期中考试」）
    是完全正常的，绝不能跨学生合并，否则会误删一个孩子的考试、冲掉另一个孩子的成绩。
    """
    sql_where = "" if user_id is None else "WHERE user_id=?"
    params: tuple = () if user_id is None else (user_id,)
    groups: list[dict] = []
    with _db() as c:
        rows = c.execute(
            f"SELECT user_id, student_id, name, exam_date, GROUP_CONCAT(id) AS ids "
            f"FROM exams {sql_where} "
            "GROUP BY user_id, student_id, name, exam_date HAVING COUNT(*) > 1", params).fetchall()
        for g in rows:
            ids = sorted(int(x) for x in g["ids"].split(","))
            keep, dups = ids[0], ids[1:]
            for dup in dups:
                for s in c.execute("SELECT * FROM scores WHERE exam_id=?", (dup,)).fetchall():
                    cur = c.execute("SELECT * FROM scores WHERE exam_id=? AND subject=?",
                                    (keep, s["subject"])).fetchone()
                    if cur is None:
                        c.execute("UPDATE scores SET exam_id=? WHERE id=?", (keep, s["id"]))
                        continue
                    if s["id"] > cur["id"]:
                        # 重复条这份更晚写入 → 以它为准，先删旧的再迁移过来（避开唯一约束）
                        c.execute("DELETE FROM scores WHERE id=?", (cur["id"],))
                        c.execute("UPDATE scores SET exam_id=?, "
                                  "rank=COALESCE(rank, ?), rank_total=COALESCE(rank_total, ?) "
                                  "WHERE id=?", (keep, cur["rank"], cur["rank_total"], s["id"]))
                    else:
                        # 保留条这份更晚 → 留着它，只用重复条补全空着的名次信息
                        c.execute("UPDATE scores SET rank=COALESCE(rank, ?), "
                                  "rank_total=COALESCE(rank_total, ?) WHERE id=?",
                                  (s["rank"], s["rank_total"], cur["id"]))
                        c.execute("DELETE FROM scores WHERE id=?", (s["id"],))
                c.execute("UPDATE mistakes SET exam_id=? WHERE exam_id=?", (keep, dup))
                c.execute("DELETE FROM exams WHERE id=?", (dup,))
            # 迁移后可能留下同一道错题的两份，只保留 id 最大（最近写入）的那条
            c.execute(
                "DELETE FROM mistakes WHERE exam_id=? AND id NOT IN ("
                "  SELECT MAX(id) FROM mistakes WHERE exam_id=? "
                "  GROUP BY subject, COALESCE(question_no,''), COALESCE(question_text,'')"
                ")", (keep, keep))
            groups.append({"user_id": g["user_id"], "student_id": g["student_id"],
                           "name": g["name"], "exam_date": g["exam_date"],
                           "kept": keep, "removed": dups})
    return groups


def update_score(user_id: int, student_id: int, exam_id: int, subject: str,
                 fields: dict) -> bool:
    """改单科成绩（F6）：只改传进来的字段，score_rate 随 score/full_score 重算。
    带属主+学生校验：考试不是本人/本学生 / 该科不存在都返回 False。"""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM scores WHERE exam_id=? AND user_id=? AND student_id=? AND subject=?",
            (exam_id, user_id, student_id, subject)).fetchone()
        if not row:
            return False
        cur = dict(row)
        score = float(fields.get("score", cur["score"]))
        full = float(fields.get("full_score", cur["full_score"]))
        rank = fields.get("rank", cur["rank"])
        rank_total = fields.get("rank_total", cur["rank_total"])
        rate = round(score / full * 100, 2) if full else 0.0
        c.execute("UPDATE scores SET score=?, full_score=?, rank=?, rank_total=?, score_rate=? "
                  "WHERE id=?", (score, full, rank, rank_total, rate, cur["id"]))
        return True


# ================= 成绩 =================

def upsert_scores(user_id: int, student_id: int, exam_id: int, rows: list[dict]) -> int:
    """批量写入一次考试的多科成绩。rows 每项含 subject/score/full_score/rank/rank_total。
    同一 (exam_id, subject) 覆盖写，返回写入条数。"""
    n = 0
    with _db() as c:
        for r in rows:
            score = float(r["score"])
            full = float(r["full_score"])
            rate = round(score / full * 100, 2) if full else 0.0
            c.execute(
                "INSERT INTO scores(user_id,student_id,exam_id,subject,score,full_score,rank,rank_total,score_rate) "
                "VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(exam_id,subject) DO UPDATE SET "
                "user_id=excluded.user_id, student_id=excluded.student_id, "
                "score=excluded.score, full_score=excluded.full_score, "
                "rank=excluded.rank, rank_total=excluded.rank_total, score_rate=excluded.score_rate",
                (user_id, student_id, exam_id, r["subject"], score, full,
                 r.get("rank"), r.get("rank_total"), rate))
            n += 1
    return n


def list_scores(user_id: int, student_id: int, exam_id: int | None = None) -> list[dict]:
    with _db() as c:
        if exam_id is None:
            return [dict(r) for r in c.execute(
                "SELECT * FROM scores WHERE user_id=? AND student_id=?",
                (user_id, student_id))]
        return [dict(r) for r in c.execute(
            "SELECT * FROM scores WHERE user_id=? AND student_id=? AND exam_id=? ORDER BY subject",
            (user_id, student_id, exam_id))]


# ================= 错题 =================

def add_mistakes(user_id: int, student_id: int, exam_id: int, subject: str,
                 items: list[dict], status: str = "pending") -> int:
    """批量写入一次考试某科的错题。items 每项含 question_no/question_text/student_answer/
    error_type/knowledge_point/correct_answer/solution。默认 pending 待确认，确认后才算数。"""
    now = _now()
    n = 0
    with _db() as c:
        for it in items:
            c.execute(
                "INSERT INTO mistakes(user_id,student_id,exam_id,subject,question_no,question_text,"
                "student_answer,error_type,knowledge_point,correct_answer,solution,question_image,"
                "evidence,confidence,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, student_id, exam_id, subject, it.get("question_no"), it.get("question_text"),
                 it.get("student_answer"), it.get("error_type"),
                 it.get("knowledge_point"), it.get("correct_answer"), it.get("solution"),
                 it.get("question_image"), it.get("evidence", ""), it.get("error_confidence"),
                 status, now))
            n += 1
    return n


def confirm_mistakes(user_id: int, student_id: int, ids: list[int]) -> int:
    """把指定错题从 pending 转 confirmed（用户确认后调用）。只动本人本学生的错题。"""
    with _db() as c:
        q = ",".join("?" * len(ids))
        cur = c.execute(
            f"UPDATE mistakes SET status='confirmed' WHERE id IN ({q}) AND user_id=? AND student_id=?",
            [*ids, user_id, student_id])
        return cur.rowcount


def update_mistake(user_id: int, student_id: int, mid: int, fields: dict) -> bool:
    """用户修改某条错题后回写。fields 只更新传入的键。返回是否确实动到了本人本学生的记录。"""
    allowed = {"question_no", "question_text", "student_answer",
               "error_type", "knowledge_point", "correct_answer", "solution",
               "evidence"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return False
    cols = ", ".join(f"{k}=?" for k in sets)
    vals = list(sets.values()) + [mid, user_id, student_id]
    with _db() as c:
        cur = c.execute(f"UPDATE mistakes SET {cols} WHERE id=? AND user_id=? AND student_id=?",
                        vals)
        return cur.rowcount > 0


def delete_mistakes(user_id: int, student_id: int, ids: list[int]) -> int:
    with _db() as c:
        q = ",".join("?" * len(ids))
        cur = c.execute(f"DELETE FROM mistakes WHERE id IN ({q}) AND user_id=? AND student_id=?",
                        [*ids, user_id, student_id])
        return cur.rowcount


def get_mistake(user_id: int, student_id: int, mid: int) -> dict | None:
    """取单条错题（校验归属）。返回 dict 或 None。"""
    with _db() as c:
        row = c.execute("SELECT * FROM mistakes WHERE id=? AND user_id=? AND student_id=?",
                        (mid, user_id, student_id)).fetchone()
        return dict(row) if row else None


def set_mistake_ai_solution(user_id: int, student_id: int, mid: int, ai_solution: str,
                            status: str) -> bool:
    """写入 AI 补写的解题过程（单独字段，不碰人工确认过的 solution）。"""
    with _db() as c:
        cur = c.execute(
            "UPDATE mistakes SET ai_solution=?, ai_solution_status=? "
            "WHERE id=? AND user_id=? AND student_id=?",
            (ai_solution, status, mid, user_id, student_id))
        return cur.rowcount > 0


def list_mistakes(user_id: int, student_id: int, exam_id: int | None = None,
                  status: str | None = None, subject: str | None = None) -> list[dict]:
    conds, params = ["user_id=?", "student_id=?"], [user_id, student_id]
    if exam_id is not None:
        conds.append("exam_id=?")
        params.append(exam_id)
    if status:
        conds.append("status=?")
        params.append(status)
    if subject:
        conds.append("subject=?")
        params.append(subject)
    where = " WHERE " + " AND ".join(conds)
    with _db() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM mistakes{where} ORDER BY id", params)]


# ================= 薄弱点统计 =================

def weak_points(user_id: int, student_id: int, exam_id: int | None = None,
                subject: str | None = None) -> list[dict]:
    """按知识点统计薄弱点：只统计 confirmed 错题。返回 [{knowledge_point, cnt, error_types}]。"""
    conds, params = ["status='confirmed'", "user_id=?", "student_id=?"], [user_id, student_id]
    if exam_id is not None:
        conds.append("exam_id=?")
        params.append(exam_id)
    if subject:
        conds.append("subject=?")
        params.append(subject)
    where = " WHERE " + " AND ".join(conds)
    with _db() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT knowledge_point, COUNT(*) AS cnt FROM mistakes{where} "
            f"GROUP BY knowledge_point ORDER BY cnt DESC", params)]
    return rows


# ================= 错题重练（简化艾宾浩斯） =================

def ensure_review_plans(user_id: int, student_id: int) -> int:
    """为所有已确认（confirmed）错题补建复习计划（缺哪条补哪条，已存在不动）。
    新确认的错题、以及功能上线前就存在的 confirmed 错题，都会在打开「今日重练」时
    被兜底补齐——box=0、due_date=今天（立即进入复习）。返回本次新增的计划数。"""
    today = datetime.now().strftime("%Y-%m-%d")
    n = 0
    with _db() as c:
        rows = c.execute(
            "SELECT id FROM mistakes WHERE user_id=? AND student_id=? AND status='confirmed'",
            (user_id, student_id)).fetchall()
        for r in rows:
            cur = c.execute(
                "INSERT INTO review_plan(user_id, student_id, mistake_id, box, due_date) "
                "VALUES(?,?,?,0,?) "
                "ON CONFLICT(user_id, mistake_id) DO NOTHING",
                (user_id, student_id, r["id"], today))
            n += cur.rowcount
    return n


def list_due_reviews(user_id: int, student_id: int) -> list[dict]:
    """返回该用户该学生今天到期、待复习的错题（含错题详情，JOIN mistakes）。
    按 due_date、id 排序，稳定可预期。"""
    today = datetime.now().strftime("%Y-%m-%d")
    with _db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT rp.id AS plan_id, rp.box, rp.review_count, rp.due_date, "
            "       m.* "
            "FROM review_plan rp JOIN mistakes m ON m.id=rp.mistake_id "
            "WHERE rp.user_id=? AND rp.student_id=? AND rp.due_date<=? AND m.status='confirmed' "
            "ORDER BY rp.due_date, m.id", (user_id, student_id, today))]
    return rows


def answer_review(user_id: int, student_id: int, mistake_id: int, correct: bool) -> dict | None:
    """记录一次复习结果：做对 box+1、做错归 0；按新 box 定下次复习日期。
    返回更新后的计划（含新 box / 新 due_date），供前端即时反馈；
    错题不存在或不是本人本学生返回 None。"""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM review_plan WHERE user_id=? AND student_id=? AND mistake_id=?",
            (user_id, student_id, mistake_id)).fetchone()
        if not row:
            return None
        box = row["box"] + 1 if correct else 0
        if box > config.REVIEW_MAX_BOX:
            box = config.REVIEW_MAX_BOX
        interval = config.REVIEW_INTERVALS[box]
        due = (datetime.now() + timedelta(days=interval)).strftime("%Y-%m-%d")
        c.execute(
            "UPDATE review_plan SET box=?, due_date=?, last_review=?, review_count=review_count+1 "
            "WHERE user_id=? AND student_id=? AND mistake_id=?",
            (box, due, _now(), user_id, student_id, mistake_id))
        return {"box": box, "due_date": due, "interval": interval}


# ================= 学生档案（多孩子） =================

def list_students(user_id: int) -> list[dict]:
    """某账号下的学生档案列表，按创建时间升序。"""
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM students WHERE user_id=? ORDER BY id", (user_id,))]


def get_student(user_id: int, student_id: int) -> dict | None:
    """取单个学生档案（校验归属，不是本人的返回 None）。"""
    with _db() as c:
        row = c.execute("SELECT * FROM students WHERE id=? AND user_id=?",
                        (student_id, user_id)).fetchone()
        return dict(row) if row else None


def add_student(user_id: int, name: str) -> int | None:
    """新建学生档案。同名已存在返回 None（调用方先查重，这里再兜一层唯一约束）。"""
    name = (name or "").strip()
    if not name:
        return None
    with _db() as c:
        try:
            cur = c.execute("INSERT INTO students(user_id, name, created_at) VALUES(?,?,?)",
                            (user_id, name, _now()))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


def rename_student(user_id: int, student_id: int, new_name: str) -> bool:
    """给学生档案改名。校验归属 + 新名非空 + 不与同用户其他学生重名。
    返回是否成功（False = 不存在/不是本人的/新名非法/重名）。"""
    new_name = (new_name or "").strip()
    if not new_name:
        return False
    with _db() as c:
        row = c.execute("SELECT * FROM students WHERE id=? AND user_id=?",
                        (student_id, user_id)).fetchone()
        if not row:
            return False
        # 查重：排除自己，同名（含大小写不敏感）已存在则拒绝
        dup = c.execute(
            "SELECT id FROM students WHERE user_id=? AND name=? AND id!=?",
            (user_id, new_name, student_id)).fetchone()
        if dup:
            return False
        c.execute("UPDATE students SET name=? WHERE id=? AND user_id=?",
                  (new_name, student_id, user_id))
        return True


def delete_student(user_id: int, student_id: int) -> dict | None:
    """删除学生档案及其名下全部数据（考试/成绩/错题/复习计划）。

    安全约束：
      - 校验归属，不是本人的档案返回 None；
      - 该用户至少保留一个学生档案——删最后一个会被拒（返回 {"error": ...}）。
    学生名下的 exams 靠外键级联清掉 scores/mistakes（review_plan 再由 mistakes 级联），
    这里只需删 exams 记录即可；但 student_id 列本身无外键，级联依赖 exams.id 的外键，
    因此顺序是：删 review_plan（按 student_id）→ 删 mistakes（按 student_id）→ 删
    scores（按 student_id）→ 删 exams（按 student_id）→ 删 students 记录。
    返回被删数据的统计，供日志与接口告知。"""
    with _db() as c:
        row = c.execute("SELECT * FROM students WHERE id=? AND user_id=?",
                        (student_id, user_id)).fetchone()
        if not row:
            return None
        cnt = c.execute("SELECT COUNT(*) FROM students WHERE user_id=?",
                        (user_id,)).fetchone()[0]
        if cnt <= 1:
            return {"error": "至少保留一个学生档案，不能删除最后一个"}
        stats = {}
        # 注意：外键 ON DELETE CASCADE 已开启，但 student_id 无外键，故逐表按 student_id 删，
        # 同时删 exams 时会触发 scores/mistakes/review_plan 的 exam_id 外键级联——这里显式
        # 按 student_id 删一遍更稳妥，不依赖隐式级联。
        for table in ("review_plan", "mistakes", "scores", "exams"):
            cur = c.execute(f"DELETE FROM {table} WHERE user_id=? AND student_id=?",
                            (user_id, student_id))
            stats[table] = cur.rowcount
        c.execute("DELETE FROM students WHERE id=? AND user_id=?", (student_id, user_id))
        stats["name"] = row["name"]
        return stats


def ensure_default_student(user_id: int) -> dict:
    """惰性迁移：确保该用户至少有一个学生档案；没有就建一个默认的「我的孩子」，
    并把 student_id=0 的历史数据（考试/成绩/错题/复习计划）全部归到该默认档案。

    这是「首次登录引导创建」的兜底实现：老用户升级后第一次访问业务接口时，
    数据会自动落到一个默认档案里，用户之后可在前端改名/加第二个孩子。
    返回 { student, migrated:{exams,scores,mistakes,review_plan} }。"""
    migrated = {"exams": 0, "scores": 0, "mistakes": 0, "review_plan": 0}
    with _db() as c:
        row = c.execute("SELECT * FROM students WHERE user_id=? ORDER BY id LIMIT 1",
                        (user_id,)).fetchone()
        if not row:
            cur = c.execute("INSERT INTO students(user_id, name, created_at) VALUES(?,?,?)",
                            (user_id, "我的孩子", _now()))
            student_id = cur.lastrowid
            student = {"id": student_id, "user_id": user_id, "name": "我的孩子"}
        else:
            student = dict(row)
            student_id = student["id"]
        # 把 student_id=0 的老数据归到该默认档案（跨表，宁保不丢）
        for table in ("exams", "scores", "mistakes", "review_plan"):
            cur = c.execute(f"UPDATE {table} SET student_id=? "
                            f"WHERE user_id=? AND student_id=0",
                            (student_id, user_id))
            migrated[table] = cur.rowcount
    return {"student": student, "migrated": migrated}


# ================= 迁移工具（老数据归属） =================

def migrate_legacy_data(user_id: int) -> dict:
    """把 user_id=0 的无主老数据归到指定用户。返回各类条数。"""
    out = {}
    with _db() as c:
        for table in ("exams", "scores", "mistakes"):
            cur = c.execute(f"UPDATE {table} SET user_id=? WHERE user_id=0", (user_id,))
            out[table] = cur.rowcount
    return out


# ================= ToB 多租户（教培机构/辅导班）=================

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_TEACHER = "teacher"
ORG_ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_TEACHER)


def _valid_org_role(role: str) -> str:
    """角色白名单收敛：非法值一律落 teacher，绝不落 owner。"""
    role = (role or "").strip().lower()
    return role if role in (ROLE_ADMIN, ROLE_TEACHER) else ROLE_TEACHER


# ---- 机构 ----

def create_org(owner_user_id: int, name: str) -> int | None:
    """创建机构：建 orgs 记录 + 把创建者写进 org_members(role=owner)。重名不唯一约束。"""
    name = (name or "").strip()
    if not name:
        return None
    with _db() as c:
        cur = c.execute("INSERT INTO orgs(name, owner_user_id, created_at) VALUES(?,?,?)",
                        (name, owner_user_id, _now()))
        org_id = cur.lastrowid
        c.execute("INSERT INTO org_members(org_id, user_id, role, created_at) VALUES(?,?,?,?)",
                  (org_id, owner_user_id, ROLE_OWNER, _now()))
        return org_id


def get_org(org_id: int) -> dict | None:
    with _db() as c:
        row = c.execute("SELECT * FROM orgs WHERE id=?", (org_id,)).fetchone()
        return dict(row) if row else None


def list_orgs_for_user(user_id: int) -> list[dict]:
    """当前用户加入的机构列表（含角色）。"""
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT o.id, o.name, o.owner_user_id, o.created_at, m.role "
            "FROM orgs o JOIN org_members m ON m.org_id=o.id "
            "WHERE m.user_id=? ORDER BY o.id", (user_id,))]


def get_org_member(org_id: int, user_id: int) -> dict | None:
    """机构成员校验：不是该机构成员返回 None。"""
    with _db() as c:
        row = c.execute("SELECT * FROM org_members WHERE org_id=? AND user_id=?",
                        (org_id, user_id)).fetchone()
        return dict(row) if row else None


def list_org_members(org_id: int) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT m.id, m.org_id, m.user_id, m.role, m.created_at, u.phone, u.nickname "
            "FROM org_members m JOIN users u ON u.id=m.user_id "
            "WHERE m.org_id=? ORDER BY m.id", (org_id,))]


def add_org_member(org_id: int, user_id: int, role: str) -> bool:
    """加成员。owner 只能由创建机构时生成，不允许手动加 owner；已存在返回 False。"""
    if (role or "").strip().lower() == ROLE_OWNER:
        return False
    role = _valid_org_role(role)
    with _db() as c:
        try:
            c.execute("INSERT INTO org_members(org_id, user_id, role, created_at) VALUES(?,?,?,?)",
                      (org_id, user_id, role, _now()))
            return True
        except sqlite3.IntegrityError:
            return False


def update_org_member_role(org_id: int, user_id: int, role: str) -> bool:
    """改成员角色。owner 不可被改、也不可把别人改成 owner。"""
    if (role or "").strip().lower() == ROLE_OWNER:
        return False
    role = _valid_org_role(role)
    with _db() as c:
        row = c.execute("SELECT role FROM org_members WHERE org_id=? AND user_id=?",
                        (org_id, user_id)).fetchone()
        if not row or row["role"] == ROLE_OWNER:
            return False
        c.execute("UPDATE org_members SET role=? WHERE org_id=? AND user_id=?",
                  (role, org_id, user_id))
        return True


def remove_org_member(org_id: int, user_id: int) -> bool:
    """移除成员。owner 不可移除。"""
    with _db() as c:
        row = c.execute("SELECT role FROM org_members WHERE org_id=? AND user_id=?",
                        (org_id, user_id)).fetchone()
        if not row or row["role"] == ROLE_OWNER:
            return False
        cur = c.execute("DELETE FROM org_members WHERE org_id=? AND user_id=?",
                        (org_id, user_id))
        return cur.rowcount > 0


# ---- 班级 ----

def create_class(org_id: int, name: str) -> int | None:
    name = (name or "").strip()
    if not name:
        return None
    with _db() as c:
        cur = c.execute("INSERT INTO classes(org_id, name, created_at) VALUES(?,?,?)",
                        (org_id, name, _now()))
        return cur.lastrowid


def list_classes(org_id: int) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM classes WHERE org_id=? ORDER BY id", (org_id,))]


def get_class(class_id: int) -> dict | None:
    """取班级（含 org_id，路由层据此做跨机构校验）。"""
    with _db() as c:
        row = c.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        return dict(row) if row else None


# ---- 机构学生池 ----

def create_org_student(org_id: int, name: str, phone: str = "") -> int | None:
    name = (name or "").strip()
    if not name:
        return None
    with _db() as c:
        cur = c.execute("INSERT INTO org_students(org_id, name, phone, created_at) VALUES(?,?,?,?)",
                        (org_id, name, (phone or "").strip(), _now()))
        return cur.lastrowid


def list_org_students(org_id: int) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM org_students WHERE org_id=? ORDER BY id", (org_id,))]


def get_org_student(org_id: int, org_student_id: int) -> dict | None:
    """校验学生属于机构，跨机构取不到。"""
    with _db() as c:
        row = c.execute("SELECT * FROM org_students WHERE id=? AND org_id=?",
                        (org_student_id, org_id)).fetchone()
        return dict(row) if row else None


# ---- 学生入班 ----

def add_student_to_class(class_id: int, org_student_id: int) -> bool:
    """学生入班。校验学生属于该班级所属机构；已入班返回 False。"""
    with _db() as c:
        cls = c.execute("SELECT org_id FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls:
            return False
        stu = c.execute("SELECT org_id FROM org_students WHERE id=?",
                        (org_student_id,)).fetchone()
        if not stu or stu["org_id"] != cls["org_id"]:
            return False
        try:
            c.execute("INSERT INTO class_students(class_id, org_student_id, created_at) VALUES(?,?,?)",
                      (class_id, org_student_id, _now()))
            return True
        except sqlite3.IntegrityError:
            return False


def remove_student_from_class(class_id: int, org_student_id: int) -> bool:
    with _db() as c:
        cur = c.execute("DELETE FROM class_students WHERE class_id=? AND org_student_id=?",
                        (class_id, org_student_id))
        return cur.rowcount > 0


def list_class_students(class_id: int) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(
            "SELECT s.id AS org_student_id, s.name, s.phone, s.created_at, cs.created_at AS joined_at "
            "FROM class_students cs JOIN org_students s ON s.id=cs.org_student_id "
            "WHERE cs.class_id=? ORDER BY cs.id", (class_id,))]


# ---- 机构录入（错题 / 成绩）----

def add_org_mistake(org_id: int, class_id: int, org_student_id: int, subject: str,
                    fields: dict) -> int | None:
    """给机构学生录一条错题。校验学生属于该机构且已入该班。"""
    with _db() as c:
        stu = c.execute("SELECT id FROM org_students WHERE id=? AND org_id=?",
                        (org_student_id, org_id)).fetchone()
        if not stu:
            return None
        in_class = c.execute("SELECT 1 FROM class_students WHERE class_id=? AND org_student_id=?",
                             (class_id, org_student_id)).fetchone()
        if not in_class:
            return None
        cur = c.execute(
            "INSERT INTO org_mistakes(org_id, class_id, org_student_id, subject, question_no, "
            "question_text, student_answer, error_type, knowledge_point, correct_answer, "
            "solution, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (org_id, class_id, org_student_id, subject, fields.get("question_no"),
             fields.get("question_text"), fields.get("student_answer"),
             fields.get("error_type"), fields.get("knowledge_point"),
             fields.get("correct_answer"), fields.get("solution"), _now()))
        return cur.lastrowid


def add_org_score(org_id: int, class_id: int, org_student_id: int, subject: str,
                  score: float, full_score: float) -> int | None:
    """给机构学生录一科成绩。校验学生属于该机构且已入该班。"""
    with _db() as c:
        stu = c.execute("SELECT id FROM org_students WHERE id=? AND org_id=?",
                        (org_student_id, org_id)).fetchone()
        if not stu:
            return None
        in_class = c.execute("SELECT 1 FROM class_students WHERE class_id=? AND org_student_id=?",
                             (class_id, org_student_id)).fetchone()
        if not in_class:
            return None
        rate = round(score / full_score * 100, 2) if full_score else 0.0
        cur = c.execute(
            "INSERT INTO org_scores(org_id, class_id, org_student_id, subject, score, "
            "full_score, score_rate, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (org_id, class_id, org_student_id, subject, score, full_score, rate, _now()))
        return cur.lastrowid


def upsert_org_score(org_id: int, class_id: int, org_student_id: int, subject: str,
                     score: float, full_score: float) -> int | None:
    """给机构学生录一科成绩；同班级同学生同科目已存在则覆盖（批量导入去重用）。"""
    with _db() as c:
        stu = c.execute("SELECT id FROM org_students WHERE id=? AND org_id=?",
                        (org_student_id, org_id)).fetchone()
        if not stu:
            return None
        in_class = c.execute("SELECT 1 FROM class_students WHERE class_id=? AND org_student_id=?",
                             (class_id, org_student_id)).fetchone()
        if not in_class:
            return None
        rate = round(score / full_score * 100, 2) if full_score else 0.0
        row = c.execute(
            "SELECT id FROM org_scores WHERE class_id=? AND org_student_id=? AND subject=?",
            (class_id, org_student_id, subject)).fetchone()
        if row:
            c.execute("UPDATE org_scores SET score=?, full_score=?, score_rate=?, created_at=? "
                      "WHERE id=?", (score, full_score, rate, _now(), row["id"]))
            return row["id"]
        cur = c.execute(
            "INSERT INTO org_scores(org_id, class_id, org_student_id, subject, score, "
            "full_score, score_rate, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (org_id, class_id, org_student_id, subject, score, full_score, rate, _now()))
        return cur.lastrowid


# ---- 班级看板 ----

def get_class_dashboard(class_id: int) -> dict:
    """班级看板：学生数 + 错因分布 + 薄弱点 TOP10 + 科目成绩分布。"""
    with _db() as c:
        student_count = c.execute(
            "SELECT COUNT(*) FROM class_students WHERE class_id=?", (class_id,)).fetchone()[0]
        error_rows = c.execute(
            "SELECT error_type, COUNT(*) AS cnt FROM org_mistakes WHERE class_id=? "
            "GROUP BY error_type ORDER BY cnt DESC", (class_id,)).fetchall()
        weak_rows = c.execute(
            "SELECT knowledge_point, COUNT(*) AS cnt FROM org_mistakes "
            "WHERE class_id=? AND knowledge_point IS NOT NULL AND knowledge_point!='' "
            "GROUP BY knowledge_point ORDER BY cnt DESC LIMIT 10", (class_id,)).fetchall()
        score_rows = c.execute(
            "SELECT subject, COUNT(*) AS cnt, ROUND(AVG(score),1) AS avg_score, "
            "ROUND(AVG(score_rate),1) AS avg_rate FROM org_scores WHERE class_id=? "
            "GROUP BY subject ORDER BY subject", (class_id,)).fetchall()
    return {
        "class_id": class_id,
        "student_count": student_count,
        "error_type_dist": [
            {"error_type": r["error_type"] or "未分类", "count": r["cnt"]} for r in error_rows],
        "weak_points": [
            {"knowledge_point": r["knowledge_point"], "count": r["cnt"]} for r in weak_rows],
        "score_dist": [
            {"subject": r["subject"], "count": r["cnt"], "avg_score": r["avg_score"],
             "avg_rate": r["avg_rate"]} for r in score_rows],
    }


if __name__ == "__main__":
    init_db()
    print("数据库初始化完成：", config.DB_PATH)
    print("C 端表：users / sessions / sms_codes / exams / scores / mistakes / user_settings / students")
    print("ToB 表：orgs / org_members / classes / org_students / class_students / org_mistakes / org_scores")
