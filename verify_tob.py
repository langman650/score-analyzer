"""ToB 多租户（教培机构）硬验收。起临时库 + 临时上传目录，用真实 HTTP 请求跑完整流程。

用法：python verify_tob.py
覆盖：未登录 401 / 创建机构 / 机构成员角色 / 跨机构（非成员）403 /
      teacher 无权建班级与管成员 / 班级 + 学生池 + 入班 / 录错题录成绩 /
      班级看板聚合正确 / owner 不可移除、角色白名单。

注意：本文所有手机号（1380000000x）均为测试号段字面量，非真实用户号码。
"""
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TMP = tempfile.mkdtemp(prefix="score_verify_tob_")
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


def register(phone: str, nickname: str, pwd: str = "Abc12345") -> str:
    """注册并返回 token。"""
    st, d = req("POST", "/api/auth/send-code", {"phone": phone, "purpose": "register"})
    assert st == 200 and d.get("dev_code"), f"发码失败 {st} {d}"
    st, d = req("POST", "/api/auth/register",
                {"phone": phone, "password": pwd, "nickname": nickname, "code": d["dev_code"]})
    assert st == 200 and d.get("token"), f"注册失败 {st} {d}"
    return d["token"]


def main() -> int:
    db.init_db()
    start_server()

    # ---------- 1. 未登录 ----------
    print("\n[1] 未登录")
    st, _ = req("GET", "/api/orgs")
    check("未登录访问 /api/orgs 返回 401", st == 401, f"实际 {st}")
    st, _ = req("POST", "/api/orgs", {"name": "x"})
    check("未登录创建机构返回 401", st == 401, f"实际 {st}")

    # ---------- 2. 注册三个账号 ----------
    print("\n[2] 注册账号")
    t_owner = register("13800000001", "机构主")
    t_teacher = register("13800000002", "王老师")
    t_out = register("13800000003", "局外人")
    check("三个账号注册成功", bool(t_owner and t_teacher and t_out))

    # ---------- 3. 创建机构 ----------
    print("\n[3] 机构")
    st, d = req("POST", "/api/orgs", {"name": "启明教育"}, t_owner)
    org_id = d.get("org_id")
    check("owner 创建机构成功", st == 200 and org_id, str(d))

    st, d = req("GET", "/api/orgs", token=t_owner)
    roles = [o["role"] for o in d.get("orgs", []) if o["id"] == org_id]
    check("创建者自动成为 owner", roles == ["owner"], str(d))

    st, d = req("GET", f"/api/orgs/{org_id}", token=t_out)
    check("非成员访问机构返回 403", st == 403, f"实际 {st}")

    # ---------- 4. 成员 ----------
    print("\n[4] 成员")
    st, d = req("POST", f"/api/orgs/{org_id}/members",
                {"phone": "13800000002", "role": "teacher"}, t_owner)
    check("owner 加老师为成员", st == 200, str(d))

    st, d = req("GET", f"/api/orgs/{org_id}/members", token=t_teacher)
    check("teacher 可看成员列表", st == 200, str(d))

    st, d = req("GET", f"/api/orgs/{org_id}/members", token=t_owner)
    members = d.get("members", [])
    owner_uid = next(m["user_id"] for m in members if m["phone"] == "13800000001")
    teacher_uid = next(m["user_id"] for m in members if m["phone"] == "13800000002")
    check("成员列表含 owner 和 teacher", owner_uid != teacher_uid)

    st, d = req("POST", f"/api/orgs/{org_id}/members/remove",
                {"user_id": owner_uid}, t_owner)
    check("owner 不可被移除（400）", st == 400, f"实际 {st} {d}")

    st, d = req("POST", f"/api/orgs/{org_id}/members/role",
                {"user_id": teacher_uid, "role": "owner"}, t_owner)
    check("不能把成员改成 owner（400）", st == 400, f"实际 {st} {d}")

    st, d = req("POST", f"/api/orgs/{org_id}/members/role",
                {"user_id": teacher_uid, "role": "teacher"}, t_teacher)
    check("teacher 无权改角色（403）", st == 403, f"实际 {st} {d}")

    # ---------- 5. 班级 ----------
    print("\n[5] 班级")
    st, d = req("POST", f"/api/orgs/{org_id}/classes", {"name": "初二数学提高班"}, t_teacher)
    check("teacher 无权建班级（403）", st == 403, f"实际 {st} {d}")

    st, d = req("POST", f"/api/orgs/{org_id}/classes", {"name": "初二数学提高班"}, t_owner)
    class_id = d.get("class_id")
    check("owner 建班级成功", st == 200 and class_id, str(d))

    st, d = req("GET", f"/api/orgs/{org_id}/classes", token=t_out)
    check("非成员看班级列表返回 403", st == 403, f"实际 {st}")

    # ---------- 6. 学生池与入班 ----------
    print("\n[6] 学生与入班")
    st, d = req("POST", f"/api/orgs/{org_id}/students",
                {"name": "张小明", "phone": "13900000001"}, t_owner)
    stu_id = d.get("org_student_id")
    check("owner 加学生", st == 200 and stu_id, str(d))

    st, d = req("POST", f"/api/orgs/{org_id}/students", {"name": "入侵者"}, t_out)
    check("非成员加学生返回 403", st == 403, f"实际 {st} {d}")

    st, d = req("POST", f"/api/classes/{class_id}/students",
                {"org_student_id": stu_id}, t_teacher)
    check("teacher 可让学生入班", st == 200, str(d))

    st, d = req("GET", f"/api/classes/{class_id}/students", token=t_out)
    check("非成员看班级学生返回 403", st == 403, f"实际 {st}")

    # ---------- 7. 录错题 / 录成绩 ----------
    print("\n[7] 录数据")
    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/mistakes",
                {"subject": "数学", "error_type": "计算错误",
                 "question_text": "3+5*2=?", "student_answer": "10",
                 "knowledge_point": "四则运算"}, t_teacher)
    check("录错题（计算错误）", st == 200, str(d))

    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/mistakes",
                {"subject": "数学", "error_type": "概念不清",
                 "question_text": "1/3 与 0.33 的关系", "student_answer": "",
                 "knowledge_point": "分数运算"}, t_teacher)
    check("录错题（概念不清）", st == 200, str(d))

    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/mistakes",
                {"subject": "数学", "error_type": "思路错误", "question_text": "x"}, t_teacher)
    check("非法错因被拒（400）", st == 400, f"实际 {st} {d}")

    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/scores",
                {"subject": "数学", "score": 92, "full_score": 100}, t_teacher)
    check("录成绩（数学 92）", st == 200, str(d))
    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/scores",
                {"subject": "英语", "score": 85, "full_score": 100}, t_teacher)
    check("录成绩（英语 85）", st == 200, str(d))

    st, d = req("POST", f"/api/classes/{class_id}/students/{stu_id}/scores",
                {"subject": "数学", "score": 150, "full_score": 100}, t_teacher)
    check("分数超满分被拒（400）", st == 400, f"实际 {st} {d}")

    # ---------- 8. 班级看板 ----------
    print("\n[8] 班级看板")
    st, d = req("GET", f"/api/classes/{class_id}/dashboard", token=t_teacher)
    check("看板 200", st == 200, str(d))
    check("学生数 = 1", d.get("student_count") == 1, str(d))

    err_map = {e["error_type"]: e["count"] for e in d.get("error_type_dist", [])}
    check("错因分布含 计算错误=1", err_map.get("计算错误") == 1, str(err_map))
    check("错因分布含 概念不清=1", err_map.get("概念不清") == 1, str(err_map))

    weak = d.get("weak_points", [])
    check("薄弱点 2 个", len(weak) == 2 and weak[0]["count"] == 1, str(weak))

    score = {s["subject"]: s for s in d.get("score_dist", [])}
    check("成绩分布 2 科", len(score) == 2, str(score))
    check("数学平均得分率 92%", score.get("数学", {}).get("avg_rate") == 92, str(score))
    check("英语平均得分率 85%", score.get("英语", {}).get("avg_rate") == 85, str(score))

    # ---------- 9. 角色升级后建班级 ----------
    print("\n[9] 角色升级")
    st, d = req("POST", f"/api/orgs/{org_id}/members/role",
                {"user_id": teacher_uid, "role": "admin"}, t_owner)
    check("owner 把 teacher 升为 admin", st == 200, str(d))
    st, d = req("POST", f"/api/orgs/{org_id}/classes", {"name": "初三物理班"}, t_teacher)
    check("admin 可建班级", st == 200, str(d))

    # ---------- 汇总 ----------
    print("\n" + "=" * 50)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAILED:
        print("失败项：")
        for n in FAILED:
            print(f"  - {n}")
    print("=" * 50)
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
