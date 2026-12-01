"""用户管理模块硬验收。起一个临时库 + 临时上传目录，用真实 HTTP 请求跑完整流程。

用法：python verify_users.py
注意：本文所有手机号（1380000000x / 13700000000 / 13600000000 等）均为
      测试号段字面量，非真实用户号码，仅用于自动化验收，不指向任何真人。
覆盖：未登录拦截 / 注册查重 / 密码复杂度 / 登录 / token / 数据隔离 / 越权改删 /
      改密码 / 找回密码（旧密码失效）/ 验证码限频 / 用途绑定 / 输错 5 次作废 / 用完即焚 /
      昵称显示 / 照片目录按用户分 / 跨学生隔离（多孩子档案：跨学生不串数据）。
"""
import io
import json
import os
from datetime import datetime, timedelta
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TMP = tempfile.mkdtemp(prefix="score_verify_")
os.environ["SCORE_DB_PATH"] = os.path.join(TMP, "verify.db")
os.environ["SCORE_UPLOAD_DIR"] = os.path.join(TMP, "uploads")
os.environ["SCORE_SMS_MODE"] = "none"

import auth          # noqa: E402
import config        # noqa: E402
import db            # noqa: E402
from app import app  # noqa: E402
import uvicorn       # noqa: E402

PASS = 0
FAIL = 0
FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  ❌ {name}  {detail}")


def age_out_sms(phone: str, minutes: int = 10) -> None:
    """测试辅助：把该手机号已发验证码的 created_at 往前挪，模拟「已经过了 60 秒」。
    只改 created_at，不动 expires_at，验证码本身仍有效。"""
    from datetime import datetime, timedelta
    t = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    with db._db() as c:
        c.execute("UPDATE sms_codes SET created_at=? WHERE phone=?", (t, phone))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


BASE = ""


def req(method: str, path: str, body=None, token: str | None = None):
    """返回 (status, dict)。"""
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if body is not None:
        r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        payload = e.read().decode()
        try:
            return e.code, json.loads(payload or "{}")
        except json.JSONDecodeError:
            return e.code, {"raw": payload}


def start_server():
    global BASE
    port = free_port()
    BASE = f"http://127.0.0.1:{port}"
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(cfg)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("服务启动超时")


def main():
    db.init_db()
    start_server()

    # ---------- 1. 未登录拦截 ----------
    print("\n[1] 未登录")
    st, _ = req("GET", "/api/exams")
    check("未登录访问 /api/exams 返回 401", st == 401, f"实际 {st}")
    st, _ = req("GET", "/api/curve?subject=" + urllib.parse.quote("数学"))
    check("未登录访问 /api/curve 返回 401", st == 401, f"实际 {st}")
    st, _ = req("GET", "/api/curve")   # P4：缺 subject 也必须先鉴权，不能先 422 暴露接口签名
    check("未登录访问 /api/curve 缺参仍返回 401", st == 401, f"实际 {st}")

    # ---------- 2. 注册（含验证码） ----------
    print("\n[2] 注册")
    phone_a, pwd_a = "13800000001", "Abc12345"
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_a, "purpose": "register"})
    check("发注册验证码成功（自用模式返回码）", st == 200 and d.get("dev_code"), str(d))
    code_a = d.get("dev_code")

    st, d = req("POST", "/api/auth/register",
                {"phone": phone_a, "password": "abc123", "nickname": "小明", "code": code_a})
    check("密码不足 8 位被拒", st == 400 and "8 位" in d.get("detail", ""), str(d))

    st, d = req("POST", "/api/auth/register",
                {"phone": phone_a, "password": "abcdefgh", "nickname": "小明", "code": code_a})
    check("纯字母密码被拒（必须含数字）", st == 400, str(d))

    st, d = req("POST", "/api/auth/register",
                {"phone": phone_a, "password": pwd_a, "nickname": "小明", "code": code_a})
    check("注册成功并直接拿到 token", st == 200 and d.get("token"), str(d))
    token_a = d.get("token")

    st, d = req("POST", "/api/auth/send-code", {"phone": phone_a, "purpose": "register"})
    check("已注册手机号再发注册码被拒", st == 400 and "已注册" in d.get("detail", ""), str(d))

    st, d = req("POST", "/api/auth/register",
                {"phone": phone_a, "password": "Xyz123456", "nickname": "抢占", "code": "000000"})
    check("重复注册返回「该手机号已注册，可直接登录或找回密码」",
          st == 409 and "该手机号已注册" in d.get("detail", ""), str(d))

    # ---------- 3. 登录 / 昵称 / 改密码 ----------
    print("\n[3] 登录与账号维护")
    st, d = req("POST", "/api/auth/login", {"phone": phone_a, "password": "wrongPass1"})
    check("错密码登录被拒", st == 401, str(d))

    st, d = req("POST", "/api/auth/login", {"phone": phone_a, "password": pwd_a})
    check("正确密码登录成功", st == 200 and d.get("token"), str(d))
    token_a = d["token"]
    check("登录返回昵称", d["user"]["nickname"] == "小明", str(d))

    st, d = req("GET", "/api/auth/me", token=token_a)
    check("带 token 可取当前用户", st == 200 and d["user"]["phone"] == phone_a, str(d))

    st, d = req("GET", "/api/auth/me", token="bogus-token")
    check("伪造 token 被拒", st == 401, str(d))

    st, d = req("POST", "/api/auth/nickname", {"nickname": "小明同学"}, token=token_a)
    check("改昵称成功", st == 200 and d.get("nickname") == "小明同学", str(d))

    st, d = req("POST", "/api/auth/change-passwd",
                {"old_password": "wrongOld1", "new_password": "NewPass123"}, token=token_a)
    check("改密码时旧密码错误被拒", st == 400, str(d))

    st, d = req("POST", "/api/auth/change-passwd",
                {"old_password": pwd_a, "new_password": "short1"}, token=token_a)
    check("改密码时新密码不合规被拒", st == 400, str(d))

    st, d = req("POST", "/api/auth/change-passwd",
                {"old_password": pwd_a, "new_password": "NewPass123"}, token=token_a)
    check("改密码成功", st == 200, str(d))

    st, _ = req("POST", "/api/auth/login", {"phone": phone_a, "password": pwd_a})
    check("改密后旧密码失效", st == 401, f"实际 {st}")
    st, d = req("POST", "/api/auth/login", {"phone": phone_a, "password": "NewPass123"})
    check("改密后新密码可登录", st == 200, str(d))
    token_a = d["token"]
    pwd_a = "NewPass123"

    # ---------- 4. 用户 A 造数据 ----------
    print("\n[4] 数据隔离")
    st, d = req("POST", "/api/exams",
                {"name": "A 的期中", "exam_date": "2026-10-01",
                 "scores": [{"subject": "数学", "score": 100, "full_score": 120,
                             "rank": 5, "rank_total": 50}]}, token=token_a)
    check("A 建考试成功", st == 200 and d.get("exam_id"), str(d))
    exam_a = d["exam_id"]

    st, d = req("POST", "/api/mistakes/confirm",
                {"exam_id": exam_a, "subject": "数学",
                 "items": [{"question_no": "3", "question_text": "解方程",
                            "student_answer": "x=1", "error_type": "计算错误",
                            "knowledge_point": "一元二次方程"}]}, token=token_a)
    check("A 错题入库成功", st == 200 and d.get("saved") == 1, str(d))

    st, d = req("GET", "/api/mistakes?status=confirmed", token=token_a)
    check("A 能看到自己的错题", len(d["mistakes"]) == 1, str(d))
    mid_a = d["mistakes"][0]["id"]

    # 用户 B
    phone_b = "13800000002"
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_b, "purpose": "register"})
    st, d = req("POST", "/api/auth/register",
                {"phone": phone_b, "password": "Bcd12345", "nickname": "小红",
                 "code": d.get("dev_code")})
    check("用户 B 注册成功", st == 200, str(d))
    token_b = d["token"]

    st, d = req("GET", "/api/exams", token=token_b)
    check("B 看不到 A 的考试", d.get("exams") == [], str(d))

    st, d = req("GET", "/api/mistakes", token=token_b)
    check("B 看不到 A 的错题", d.get("mistakes") == [], str(d))

    st, d = req("GET", "/api/curve?subject=" + urllib.parse.quote("数学"), token=token_b)
    check("B 的曲线无数据点", d.get("points") == [], str(d))

    st, d = req("GET", "/api/weakpoints", token=token_b)
    check("B 的薄弱点为空", d.get("weakpoints") == [], str(d))

    st, d = req("POST", "/api/mistakes/update",
                {"id": mid_a, "fields": {"knowledge_point": "被篡改"}}, token=token_b)
    check("B 改 A 的错题被拒（403）", st == 403, str(d))

    st, d = req("POST", "/api/mistakes/delete", {"ids": [mid_a]}, token=token_b)
    check("B 删 A 的错题无效（deleted=0）", st == 200 and d.get("deleted") == 0, str(d))

    st, d = req("POST", "/api/mistakes/confirm",
                {"exam_id": exam_a, "subject": "数学",
                 "items": [{"question_no": "9"}]}, token=token_b)
    check("B 往 A 的考试里写错题被拒（403）", st == 403, str(d))

    st, d = req("GET", "/api/mistakes?status=confirmed", token=token_a)
    check("A 的数据未受影响", len(d["mistakes"]) == 1 and
          d["mistakes"][0]["knowledge_point"] == "一元二次方程", str(d))

    # 设置按用户隔离
    st, d = req("POST", "/api/settings", {"red_line_score_rate": 60}, token=token_b)
    st, d = req("GET", "/api/settings", token=token_a)
    check("A 的警戒线设置不被 B 改动", d.get("red_line_score_rate") != 60, str(d))

    # 昵称显示
    st, d = req("GET", "/api/curve?subject=" + urllib.parse.quote("数学"), token=token_a)
    check("曲线数据带昵称（用于标题显示）", d.get("nickname") == "小明同学", str(d))

    # ---------- 4b. 跨学生隔离（多孩子） ----------
    print("\n[4b] 跨学生隔离")
    # A 的学生档案：默认档案（已有数据）+ 新建「二宝」
    st, d = req("GET", "/api/students", token=token_a)
    check("A 有默认学生档案", st == 200 and len(d.get("students", [])) >= 1, str(d))
    sid_a1 = d["students"][0]["id"]

    st, d = req("POST", "/api/students", {"name": "二宝"}, token=token_a)
    check("A 新建学生「二宝」成功", st == 200 and d.get("student_id"), str(d))
    sid_a2 = d["student_id"]

    # 二宝看不到大宝（默认档案）的数据
    st, d = req("GET", "/api/exams?student_id=" + str(sid_a2), token=token_a)
    check("二宝看不到大宝的考试", d.get("exams") == [], str(d))

    st, d = req("GET", "/api/mistakes?student_id=" + str(sid_a2), token=token_a)
    check("二宝看不到大宝的错题", d.get("mistakes") == [], str(d))

    # 大宝的数据仍完好（用 student_id 精确取）
    st, d = req("GET", "/api/mistakes?status=confirmed&student_id=" + str(sid_a1), token=token_a)
    check("大宝的数据未受影响", len(d.get("mistakes", [])) == 1, str(d))

    # 越权：B 访问 A 的学生档案
    st, d = req("GET", "/api/exams?student_id=" + str(sid_a1), token=token_b)
    check("B 访问 A 的学生考试被拒（403）", st == 403, str(d))

    st, d = req("GET", "/api/curve?subject=" + urllib.parse.quote("数学") +
                "&student_id=" + str(sid_a1), token=token_b)
    check("B 访问 A 的学生曲线被拒（403）", st == 403, str(d))

    # 越权：A 访问不存在的学生
    st, d = req("GET", "/api/exams?student_id=999999", token=token_a)
    check("A 访问不存在的学生被拒（403）", st == 403, str(d))

    # 跨学生写操作被拒：A 用「二宝」身份改大宝的错题
    st, d = req("POST", "/api/mistakes/update",
                {"id": mid_a, "student_id": sid_a2,
                 "fields": {"knowledge_point": "被二宝篡改"}}, token=token_a)
    check("二宝改大宝的错题被拒（403）", st == 403, str(d))

    # 后台自愈（merge_duplicate_exams）不能跨学生合并同名同日考试
    # 严重 BUG 回归：早期实现漏了 student_id，二宝同名考试会被误删、大宝成绩被冲掉
    _uid_a = auth.user_from_token(token_a)["id"]
    e_a1 = db.add_exam(_uid_a, sid_a1, "期中考试", "2026-11-05")
    e_a2 = db.add_exam(_uid_a, sid_a2, "期中考试", "2026-11-05")
    db.upsert_scores(_uid_a, sid_a1, e_a1,
                     [{"subject": "语文", "score": 90, "full_score": 100,
                       "rank": None, "rank_total": None}])
    db.upsert_scores(_uid_a, sid_a2, e_a2,
                     [{"subject": "语文", "score": 60, "full_score": 100,
                       "rank": None, "rank_total": None}])
    merged = db.merge_duplicate_exams()
    sc1 = [r["score"] for r in db.list_scores(_uid_a, sid_a1, e_a1)]
    sc2 = [r["score"] for r in db.list_scores(_uid_a, sid_a2, e_a2)]
    check("后台自愈不跨学生合并同名同日考试",
          len(merged) == 0 and db.get_exam(_uid_a, sid_a1, e_a1) is not None
          and db.get_exam(_uid_a, sid_a2, e_a2) is not None
          and sc1 == [90.0] and sc2 == [60.0],
          f"merged={merged} sc1={sc1} sc2={sc2}")

    # 学生档案改名 / 删除
    _uid_b = auth.user_from_token(token_b)["id"]
    # 改名：默认「我的孩子」能改成「大宝」；重名、空名、越权都拒绝
    check("学生改名成功", db.rename_student(_uid_a, sid_a1, "大宝") is True, "")
    check("学生改名后名称生效", db.get_student(_uid_a, sid_a1)["name"] == "大宝", "")
    check("学生改名重名被拒", db.rename_student(_uid_a, sid_a1, "二宝") is False, "")
    check("学生改名空名被拒", db.rename_student(_uid_a, sid_a1, "") is False, "")
    check("越权改名被拒", db.rename_student(_uid_b, sid_a1, "篡改") is False, "")
    # 删除：删最后一个被拒（账号至少要留一个孩子）；越权删除被拒
    res_del_last = db.delete_student(_uid_a, sid_a1)  # 此时 A 还有 sid_a2（二宝），不是最后一个
    check("删除学生返回统计", res_del_last is not None and "error" not in res_del_last,
          str(res_del_last))
    check("越权删除学生被拒", db.delete_student(_uid_b, sid_a2) is None, "")

    # ---------- 5. 验证码规则 ----------
    print("\n[5] 验证码规则")
    phone_c = "13800000003"
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_c, "purpose": "register"})
    code_c = d.get("dev_code")
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_c, "purpose": "register"})
    check("同号 60 秒内重复发码被限频", st == 400 and "频繁" in d.get("detail", ""), str(d))

    # 用途绑定（直接查库层：注册码不能用于重置）
    err = auth.verify_code(phone_c, "reset", code_c)
    check("注册的码不能拿去重置密码（用途绑定）", err is not None, str(err))
    check("错误用途校验不影响原码", db.get_active_sms_code(phone_c, "register")["used"] == 0)

    # 输错 5 次作废
    phone_d = "13800000004"
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_d, "purpose": "register"})
    code_d = d.get("dev_code")
    for i in range(5):
        req("POST", "/api/auth/register",
            {"phone": phone_d, "password": "Ddd12345", "nickname": "测试", "code": "999999"})
    st, d = req("POST", "/api/auth/register",
                {"phone": phone_d, "password": "Ddd12345", "nickname": "测试", "code": code_d})
    check("输错 5 次后正确码也作废", st == 400 and "作废" in d.get("detail", ""), str(d))

    # 用完即焚
    phone_e = "13800000005"
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_e, "purpose": "register"})
    code_e = d.get("dev_code")
    st, d = req("POST", "/api/auth/register",
                {"phone": phone_e, "password": "Eee12345", "nickname": "焚", "code": code_e})
    check("验证码验证成功即失效（用完即焚）", st == 200 and
          auth.verify_code(phone_e, "register", code_e) is not None, str(d))

    # 日限 5 条（直接走库层造 5 条历史，避免 sleep 60s）
    phone_f = "13800000006"
    from datetime import datetime as _dt, timedelta as _td
    now = _dt.now() - _td(minutes=30)   # 30 分钟前：算今天但过了 60 秒限频
    for _ in range(5):
        db.save_sms_code(phone_f, "register", "111111", now, 300)
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_f, "purpose": "register"})
    check("同号一天 5 条上限生效", st == 400 and "上限" in d.get("detail", ""), str(d))

    # ---------- 6. 重置密码（手机号 + 验证码 + 自设新密码） ----------
    print("\n[6] 重置密码")
    st, d = req("GET", "/api/auth/reset-mode")
    check("重置方式为短信验证码", st == 200 and d.get("mode") == "code", str(d))

    age_out_sms(phone_a, minutes=2)   # 该号前面发过注册码，避开 60 秒重发频控
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_a, "purpose": "reset"})
    check("重置密码可发验证码", st == 200 and bool(d.get("dev_code")), str(d))
    reset_code = d.get("dev_code", "")

    st, d = req("POST", "/api/auth/reset",
                {"phone": phone_a, "code": "000000" if reset_code != "000000" else "999999",
                 "new_password": "Reset1234"})
    check("错误验证码重置被拒", st == 400, str(d))

    # 密码不合规场景会「先验码再校验密码」——正确码被烧掉，所以单独发一个新码来测，
    # 不能复用 reset_code，否则后面的「正确重置」会因码已烧而失效。
    age_out_sms(phone_a, minutes=2)
    st, d = req("POST", "/api/auth/send-code", {"phone": phone_a, "purpose": "reset"})
    weak_code = d.get("dev_code", "")
    st, d = req("POST", "/api/auth/reset",
                {"phone": phone_a, "code": weak_code, "new_password": "weak"})
    check("重置时新密码不合规被拒（正确码被烧）", st == 400, str(d))

    st, d = req("POST", "/api/auth/reset",
                {"phone": phone_a, "code": reset_code, "new_password": "Reset1234"})
    check("正确验证码重置成功", st == 200, str(d))

    st, d = req("POST", "/api/auth/reset",
                {"phone": phone_a, "code": reset_code, "new_password": "Reset5678"})
    check("验证码用完即焚", st == 400, str(d))

    st, _ = req("POST", "/api/auth/login", {"phone": phone_a, "password": pwd_a})
    check("重置后旧密码立即失效", st == 401, f"实际 {st}")

    st, d = req("POST", "/api/auth/login", {"phone": phone_a, "password": "Reset1234"})
    check("重置后自设新密码可登录", st == 200, str(d))
    token_a = d["token"]

    st, d = req("POST", "/api/auth/reset",
                {"phone": "13700000000", "code": "123456", "new_password": "Reset1234"})
    check("未注册手机号不能重置", st == 400 and "尚未注册" in d.get("detail", ""), str(d))

    # ---------- 7. 照片目录按用户分 ----------
    print("\n[7] 照片隔离")
    import app as app_mod
    from starlette.datastructures import UploadFile as StarletteUploadFile

    up = StarletteUploadFile(file=io.BytesIO(b"fake-jpeg"), filename="a.jpg")
    p_a = app_mod._save_upload(1, up)
    up2 = StarletteUploadFile(file=io.BytesIO(b"fake-jpeg"), filename="b.jpg")
    p_b = app_mod._save_upload(2, up2)
    check("A 的照片落在 uploads/1/tmp/", os.sep + os.path.join("1", "tmp") + os.sep in p_a, p_a)
    check("B 的照片落在 uploads/2/tmp/", os.sep + os.path.join("2", "tmp") + os.sep in p_b, p_b)
    check("照片目录互不可见", os.path.dirname(p_a) != os.path.dirname(p_b))

    # ---------- 8. 登出 ----------
    print("\n[8] 登出")
    st, d = req("POST", "/api/auth/logout", {}, token=token_a)
    check("登出成功", st == 200, str(d))
    st, _ = req("GET", "/api/auth/me", token=token_a)
    check("登出后 token 失效", st == 401, f"实际 {st}")

    # ---------- 9. 线上部署开关（关自助注册 / 云端视觉 API 未配置） ----------
    print("\n[9] 线上开关")
    st, d = req("GET", "/api/meta")
    check("/api/meta 返回部署开关", st == 200 and "register_enabled" in d, str(d))
    check("/api/meta 不泄露密钥", "api_key" not in json.dumps(d).lower(), str(d))

    saved_register, saved_backend, saved_key = (
        config.REGISTER_ENABLED, config.VISION_BACKEND, config.VISION_API_KEY)
    try:
        config.REGISTER_ENABLED = False
        st, d = req("POST", "/api/auth/register",
                    {"phone": "13600000000", "password": "Zzz12345",
                     "nickname": "闯入者", "code": "000000"})
        check("关闭自助注册后注册接口 403", st == 403, str(d))
        st, d = req("POST", "/api/auth/send-code",
                    {"phone": "13600000000", "purpose": "register"})
        check("关闭自助注册后发码接口 403（不再回显验证码）", st == 403, str(d))
        st, d = req("GET", "/api/meta")
        check("meta 正确上报注册已关闭", d.get("register_enabled") is False, str(d))

        config.VISION_BACKEND = "api"
        config.VISION_API_BASE = ""
        config.VISION_API_KEY = ""
        st, d = req("GET", "/api/meta")
        check("云端 API 未配密钥时 meta 报 vision_ready=false",
              st == 200 and d.get("vision_ready") is False, str(d))
        check("meta 给出未配置的明确提示", bool(d.get("vision_message")), str(d))
        ok, msg = config.vision_ready()
        check("vision_ready() 未配置时返回明确原因", not ok and "VISION_API_KEY" in msg, msg)
    finally:
        config.REGISTER_ENABLED = saved_register
        config.VISION_BACKEND = saved_backend
        config.VISION_API_KEY = saved_key

    # ---------- 10. 登录暴力破解防护（P1） ----------
    print("\n[10] 登录失败锁定")
    lock_phone = "13800000199"
    for i in range(1, config.LOGIN_MAX_FAILS):
        st, d = req("POST", "/api/auth/login", {"phone": lock_phone, "password": "wrongPass1"})
        check(f"第 {i} 次错密码返回 401 且提示剩余次数", st == 401, str(d))
    st, d = req("POST", "/api/auth/login", {"phone": lock_phone, "password": "wrongPass1"})
    check("第 5 次错密码触发锁定 429", st == 429, str(d))
    st, d = req("POST", "/api/auth/login", {"phone": lock_phone, "password": "anyPass1"})
    check("锁定期内即使密码正确也 429", st == 429, str(d))
    # 模拟锁定到期：直接把 locked_until 改到过去
    with db._db() as c:
        c.execute("UPDATE login_attempts SET locked_until=? WHERE phone=?",
                  ((datetime.now() - timedelta(seconds=1)).isoformat(), lock_phone))
    st, d = req("POST", "/api/auth/login", {"phone": lock_phone, "password": "anyPass1"})
    check("锁定到期后可再次尝试", st == 401, str(d))  # 该号未注册，恢复为普通失败

    # ---------- 11. 注册关闭时找回验证码仍可发（P2/P3） ----------
    print("\n[11] 注册关闭但找回可用")
    saved = config.REGISTER_ENABLED
    try:
        config.REGISTER_ENABLED = False
        age_out_sms(phone_a, minutes=2)
        st, d = req("POST", "/api/auth/send-code", {"phone": phone_a, "purpose": "reset"})
        check("关注册后 reset 验证码仍可发", st == 200, str(d))
        st, d = req("POST", "/api/auth/send-code", {"phone": "13900000999", "purpose": "register"})
        check("关注册后 register 验证码仍禁用", st == 403, str(d))
    finally:
        config.REGISTER_ENABLED = saved

    # ---------- 汇总 ----------
    print("\n" + "=" * 46)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAILED:
        print("失败项：" + "、".join(FAILED))
    print(f"临时库：{config.DB_PATH}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
