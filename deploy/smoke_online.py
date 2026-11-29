"""线上部署冒烟验收：打 http://127.0.0.1:8765/（经 Nginx）。
在服务器上执行：python3 /tmp/score_smoke.py
会创建 A（保留作管理员账号）和 B（验收后删除）。
注意：文中手机号（13711112222 / 13900009001 / 13900009002 等）与密码
      （Hack1234 / TestPass9x 等）均为测试占位值，非真实账号，仅用于验收。
"""
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
APP = os.environ.get("SCORE_APP_DIR", "")  # 服务器部署目录，执行前 export SCORE_APP_DIR=<部署目录>
PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}  {detail}")


def req(method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if body is not None:
        r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def admin(*args):
    return subprocess.run([sys.executable, "admin_create_user.py", *args],
                          cwd=APP, capture_output=True, text=True)


def main():
    print("\n[1] 部署元信息")
    st, d = req("GET", "/api/meta")
    check("/api/meta 200", st == 200, str(d))
    check("自助注册已关闭", d.get("register_enabled") is False, str(d))
    check("重置方式为短信验证码", d.get("reset_mode") == "code", str(d))
    check("云端视觉 API 未配置（待填密钥）", d.get("vision_ready") is False, str(d))

    print("\n[2] 公网入口安全")
    st, d = req("POST", "/api/auth/register",
                {"phone": "13711112222", "password": "Hack1234",
                 "nickname": "闯入者", "code": "000000"})
    check("注册接口 403（自助注册已关）", st == 403, str(d))
    st, d = req("POST", "/api/auth/send-code",
                {"phone": "13711112222", "purpose": "register"})
    check("发码接口 403（不再回显验证码）", st == 403, str(d))
    st, d = req("POST", "/api/auth/reset",
                {"phone": "13711112222", "code": "000000", "new_password": "TestPass9x"})
    check("未注册手机号不能重置密码", st == 400 and "尚未注册" in d.get("detail", ""), str(d))

    print("\n[3] 管理员预置账号能力（用测试号，不碰真实账号）")
    pwd_a = "Admin" + secrets.token_hex(4) + "9"   # 含字母数字，>=8
    pwd_b = "Test" + secrets.token_hex(4) + "9"
    phone_a, phone_b = "13900009001", "13900009002"
    # 清掉可能存在的历史同名账号，保证脚本可重复跑
    with sqlite3.connect(os.path.join(APP, "data", os.environ.get("SCORE_DB_NAME", "scores.db"))) as c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("DELETE FROM users WHERE phone IN (?,?)", (phone_a, phone_b))
        c.commit()
    r = admin("create", "--phone", phone_a, "--nickname", "管理员", "--password", pwd_a)
    check("预置账号 A 成功", r.returncode == 0, r.stdout + r.stderr)
    r = admin("create", "--phone", phone_b, "--nickname", "验收B", "--password", pwd_b)
    check("预置账号 B 成功", r.returncode == 0, r.stdout + r.stderr)
    r = admin("create", "--phone", phone_a, "--nickname", "重复", "--password", pwd_a)
    check("重复手机号被拒", r.returncode != 0, r.stdout)
    r = admin("list")
    check("list 能看到账号", phone_a in r.stdout and phone_b in r.stdout, r.stdout)

    print("\n[4] 登录与数据隔离")
    st, d = req("POST", "/api/auth/login", {"phone": phone_a, "password": pwd_a})
    check("A 登录成功", st == 200 and d.get("token"), str(d))
    token_a = d.get("token", "")
    st, d = req("POST", "/api/auth/login", {"phone": phone_b, "password": pwd_b})
    check("B 登录成功", st == 200 and d.get("token"), str(d))
    token_b = d.get("token", "")
    st, _ = req("GET", "/api/exams")
    check("未登录访问业务接口 401", st == 401, f"实际 {st}")

    st, d = req("POST", "/api/exams",
                {"name": "线上冒烟考试", "exam_date": "2026-11-01",
                 "scores": [{"subject": "数学", "score": 100, "full_score": 120,
                             "rank": 5, "rank_total": 50}]}, token_a)
    check("A 建考试成功", st == 200 and d.get("exam_id"), str(d))
    exam_id = d.get("exam_id")
    st, d = req("POST", "/api/mistakes/confirm",
                {"exam_id": exam_id, "subject": "数学",
                 "items": [{"question_no": "3", "question_text": "解方程",
                            "knowledge_point": "一元二次方程"}]}, token_a)
    check("A 错题入库", st == 200 and d.get("saved") == 1, str(d))
    st, d = req("GET", "/api/mistakes?status=confirmed", token=token_a)
    check("A 能看自己的错题", len(d.get("mistakes", [])) == 1, str(d))
    mid = d["mistakes"][0]["id"]

    st, d = req("GET", "/api/exams", token=token_b)
    check("B 看不到 A 的考试", d.get("exams") == [], str(d))
    st, d = req("GET", "/api/mistakes", token=token_b)
    check("B 看不到 A 的错题", d.get("mistakes") == [], str(d))
    st, d = req("POST", "/api/mistakes/update",
                {"id": mid, "fields": {"knowledge_point": "被篡改"}}, token=token_b)
    check("B 改 A 的错题被拒 403", st == 403, str(d))

    print("\n[5] 重置密码（短信验证码；真发短信需人工收码，这里只验接口契约）")
    st, d = req("POST", "/api/auth/reset",
                {"phone": phone_b, "code": "000000", "new_password": "TestPass9x"})
    check("无有效验证码时重置被拒", st == 400, str(d))
    st, d = req("POST", "/api/auth/login", {"phone": phone_b, "password": pwd_b})
    check("原密码仍可登录（未被错误重置）", st == 200, str(d))

    print("\n[6] 未配置视觉 API 时的明确报错")
    fake = "/tmp/score_smoke.jpg"
    open(fake, "wb").write(b"\xff\xd8\xff\xe0fake")
    out = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
         "-H", "Authorization: Bearer " + token_a,
         "-F", "file=@" + fake, BASE + "/api/extract/scores"],
        capture_output=True, text=True).stdout.strip()
    check("识别接口返回 503 而不是静默失败", out == "503", f"实际 {out}")

    print("\n[7] 清理测试账号 A / B（级联删除其考试与错题）")
    with sqlite3.connect(os.path.join(APP, "data", os.environ.get("SCORE_DB_NAME", "scores.db"))) as c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("DELETE FROM users WHERE phone IN (?,?)", (phone_a, phone_b))
        c.commit()
    st, _ = req("GET", "/api/exams", token=token_b)
    check("测试账号删除后 token 失效", st == 401, f"实际 {st}")

    print("\n" + "=" * 46)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    print("测试账号已清理；真实账号与凭据均未触碰、未打印。")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
