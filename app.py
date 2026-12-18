"""启程 · 成绩分析 服务。默认只绑 127.0.0.1，由 Nginx 反代对外。

接口：
  元信息：
    GET  /api/meta             前端据此隐藏注册入口、提示识别能力状态（公开）
  认证（手机号 = 唯一账号）：
    POST /api/auth/register      注册（可配置关闭，线上由管理员预置账号）
    POST /api/auth/login         登录（手机号+密码，日常登录不用验证码）-> token
    POST /api/auth/send-code     发验证码（purpose=register/reset；注册关闭只禁 register）
    POST /api/auth/reset         重置密码（手机号+短信验证码+自设新密码，旧密码作废）
    POST /api/auth/change-passwd 修改密码（已登录，验旧密码）
    POST /api/auth/nickname      改昵称（仅用于显示，不参与登录与隔离）
    POST /api/auth/logout        登出（token 作废）
    GET  /api/auth/me            当前用户信息
    GET  /api/auth/reset-mode    重置方式（现统一为 code 短信验证码）
  业务（全部要求登录，按 user_id + student_id 隔离）：
    GET  /api/students          学生档案列表（首次触发惰性迁移建默认档案）
    POST /api/students          新建学生档案
    POST /api/students/rename   学生档案改名
    POST /api/students/delete   删除学生档案（含名下数据，至少保留一个）
    POST /api/extract/scores     上传成绩表照片 -> 提取(不落库，原图存 uploads/<user_id>/tmp/)
    POST /api/extract/mistakes   上传试卷照片   -> 提取错题(不落库)
    POST /api/exams              新建考试 + 写入成绩(用户确认后)
    GET  /api/exams              考试列表（仅本人的）
    GET  /api/curve?subject=     某科跨考试曲线数据(双轴 + 红线)
    POST /api/mistakes/confirm   确认错题入库
    POST /api/mistakes/update    修改单条错题
    POST /api/mistakes/delete    删除错题
    GET  /api/mistakes           错题列表
    GET  /api/weakpoints         薄弱点统计
    GET  /api/review/today       今日重练清单（错题按间隔复习）
    POST /api/review/answer      提交一道题「做对/做错」，更新复习间隔
    GET/POST /api/settings       警戒线阈值（按用户隔离）
"""
import datetime
import os
import re
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import auth
import db
import config
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """启动时把生效配置打到日志：改了 .env 有没有生效、模型名是不是还在用内置默认，一眼可见。
    不抛异常、不阻塞启动——配错了也要让服务起来，用户看到的是接口层的明确报错。"""
    config.print_effective()
    yield


app = FastAPI(title="启程 · 成绩分析", lifespan=_lifespan)

db.init_db()


def _heal_duplicate_exams() -> None:
    """启动自愈：合并历史上重复入库留下的同名同日期考试（幂等，无重复时零写入）。

    修复前没有去重，同一场考试会被重复入库成两条记录——「我的考试」并排两张一模
    一样的卡片、曲线上同一天重复打点。这里在服务启动时顺手修掉，用户打开页面看到
    的就是一场考试一条。失败不影响服务启动（只打日志）。
    """
    try:
        for g in db.merge_duplicate_exams():
            print(f"[启动修复] 合并重复考试：用户{g['user_id']}「{g['name']}」"
                  f"{g['exam_date']} 保留 #{g['kept']}，删除 #{g['removed']}")
    except Exception as exc:  # noqa: BLE001  自愈失败不能拖垮启动
        print(f"[启动修复] 合并重复考试失败（不影响服务）：{exc}")


_heal_duplicate_exams()


# ---------------------------------------------------------------- 鉴权

def require_user(authorization: str | None) -> dict:
    """从 Authorization: Bearer <token> 识别身份。无效/过期一律 401。"""
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    user = auth.user_from_token(token)
    if not user:
        raise HTTPException(401, "未登录或登录已过期")
    return {**user, "_token": token}


def _bearer(request: Request) -> dict:
    return require_user(request.headers.get("authorization"))


def _require_student(user: dict, student_id: int | None = None) -> int:
    """解析并校验「当前学生」：显式传 student_id 用传的，缺省取该用户第一个学生档案。

    惰性迁移：用户升级后首次访问业务接口时，若无学生档案则自动建一个「我的孩子」，
    并把 student_id=0 的历史数据归进去——老用户数据不丢、不串。
    返回有效的 student_id；student_id 传了但不是本人档案则 _err(403)。
    """
    if student_id is not None:
        if not db.get_student(user["id"], student_id):
            _err(403, "该学生档案不存在或不是你的")
        return student_id
    res = db.ensure_default_student(user["id"])
    return res["student"]["id"]


# ---------------------------------------------------------------- 认证接口

def _err(status: int, msg: str):
    raise HTTPException(status, msg)


# ---------------------------------------------------------------- 学生档案（多孩子）

@app.get("/api/students")
def list_students(request: Request):
    """当前账号的学生档案列表。首次调用会触发惰性迁移（无档案则建默认「我的孩子」）。"""
    user = _bearer(request)
    students = db.list_students(user["id"])
    if not students:
        # 惰性迁移：老用户第一次访问，建默认档案并归拢历史数据
        res = db.ensure_default_student(user["id"])
        students = [res["student"]]
    return {"students": students, "default_student_id": students[0]["id"]}


@app.post("/api/students")
def create_student(payload: dict, request: Request):
    """新建学生档案（如「二宝」）。同名已存在返回 409。"""
    user = _bearer(request)
    name = (payload.get("name") or "").strip()
    if not name:
        _err(400, "学生名字不能为空")
    if len(name) > 20:
        _err(400, "学生名字最长 20 个字符")
    sid = db.add_student(user["id"], name)
    if sid is None:
        _err(409, "已存在同名的学生档案")
    return {"ok": True, "student_id": sid}


@app.post("/api/students/rename")
def rename_student(payload: dict, request: Request):
    """给学生档案改名（默认「我的孩子」可改成「大宝」等）。同名冲突返回 409。"""
    user = _bearer(request)
    sid = payload.get("id")
    name = (payload.get("name") or "").strip()
    if sid is None:
        _err(400, "缺 id")
    if not name:
        _err(400, "学生名字不能为空")
    if len(name) > 20:
        _err(400, "学生名字最长 20 个字符")
    if not db.get_student(user["id"], int(sid)):
        _err(403, "该学生档案不存在或不是你的")
    if not db.rename_student(user["id"], int(sid), name):
        _err(409, "已存在同名的学生档案")
    return {"ok": True}


@app.post("/api/students/delete")
def delete_student(payload: dict, request: Request):
    """删除学生档案及其名下全部数据（考试/成绩/错题/复习计划）。

    危险操作：删除不可恢复。前端必须二次确认；后端兜底校验归属，
    且该用户至少保留一个学生档案（删最后一个会被拒）。"""
    user = _bearer(request)
    sid = payload.get("id")
    if sid is None:
        _err(400, "缺 id")
    if not db.get_student(user["id"], int(sid)):
        _err(403, "该学生档案不存在或不是你的")
    res = db.delete_student(user["id"], int(sid))
    if res is None:
        _err(403, "该学生档案不存在或不是你的")
    if "error" in res:
        _err(400, res["error"])
    return {"ok": True, "deleted": res}


@app.get("/api/meta")
def meta():
    """公开元信息：前端据此决定是否显示注册入口、识别功能是否可用。
    不返回任何密钥或用户数据。"""
    vision_ok, vision_msg = config.vision_ready()
    return {
        "register_enabled": config.REGISTER_ENABLED,
        "reset_mode": "code",
        "reset_hint": None,
        "vision_backend": config.VISION_BACKEND,
        "vision_ready": vision_ok,
        "vision_message": None if vision_ok else vision_msg,
    }


@app.post("/api/auth/send-code")
def send_code(payload: dict):
    """发验证码：register（注册）/ reset（重置密码）。
    注册关闭只禁 register——重置密码必须仍能发码，否则老用户进不来。"""
    if config.SMS_MODE == "disabled":
        _err(403, "短信验证码服务已关闭，请联系管理员开通账号")
    phone = (payload.get("phone") or "").strip()
    purpose = (payload.get("purpose") or "").strip()
    if not auth.validate_phone(phone):
        _err(400, "手机号格式不正确")
    if purpose not in ("register", "reset"):
        _err(400, "验证码用途不合法")
    if purpose == "register" and not config.REGISTER_ENABLED:
        _err(403, "自助注册已关闭，请联系管理员开通账号")
    out = auth.send_code(phone, purpose)
    if not out["ok"]:
        _err(400, out["error"])
    return JSONResponse(out)


@app.post("/api/auth/register")
def register(payload: dict):
    """注册：手机号 + 密码 + 昵称 + 验证码（purpose=register）。
    先查手机号是否已存在，存在则提示，不创建、不覆盖。
    线上可关闭自助注册，改由 admin_create_user.py 预置账号。"""
    if not config.REGISTER_ENABLED:
        _err(403, "自助注册已关闭，请联系管理员开通账号")
    phone = (payload.get("phone") or "").strip()
    password = payload.get("password") or ""
    nickname = (payload.get("nickname") or "").strip()
    code = (payload.get("code") or "").strip()
    if not auth.validate_phone(phone):
        _err(400, "手机号格式不正确")
    if db.get_user_by_phone(phone):
        _err(409, "该手机号已注册，可直接登录或重置密码")
    if not nickname:
        _err(400, "昵称不能为空")
    if len(nickname) > 20:
        _err(400, "昵称最长 20 个字符")
    pw_err = auth.validate_password(password)
    if pw_err:
        _err(400, pw_err)
    code_err = auth.verify_code(phone, "register", code)
    if code_err:
        _err(400, code_err)
    uid = db.create_user(phone, auth.hash_password(password), nickname)
    if uid is None:
        _err(409, "该手机号已注册，可直接登录或重置密码")
    token = auth.create_session(uid)
    return {"ok": True, "token": token,
            "user": {"id": uid, "phone": phone, "nickname": nickname,
                     "is_admin": db.is_admin(uid)}}


@app.post("/api/auth/login")
def login(payload: dict):
    """登录：手机号 + 密码（不用验证码）。连续输错 5 次锁 15 分钟，防爆破。"""
    phone = (payload.get("phone") or "").strip()
    password = payload.get("password") or ""
    left = db.login_locked_seconds(phone)
    if left > 0:
        _err(429, f"密码连续输错 {config.LOGIN_MAX_FAILS} 次，已临时锁定，请 {max(1, (left + 59) // 60)} 分钟后再试")
    user = db.get_user_by_phone(phone)
    if not user or not auth.check_password(password, user["password_hash"]):
        failed = db.login_fail(phone)
        if failed < 0:   # 本次刚好触发锁定
            _err(429, f"密码连续输错 {config.LOGIN_MAX_FAILS} 次，已锁定 {config.LOGIN_LOCK_MINUTES} 分钟")
        _err(401, f"手机号或密码错误（还可尝试 {config.LOGIN_MAX_FAILS - failed} 次）")
    db.login_success(phone)            # 登录成功清零失败计数
    db.bump_login_count(user["id"])   # 累计登录次数
    token = auth.create_session(user["id"])
    return {"ok": True, "token": token,
            "user": {"id": user["id"], "phone": user["phone"],
                     "nickname": user["nickname"], "is_admin": db.is_admin(user["id"])}}


class ResetReq(BaseModel):
    """重置密码请求体。

    用 Pydantic 模型而不是裸 dict：字段缺失时由框架返回 422「new_password 字段缺失」，
    而不是被当成空字符串进入复杂度校验，报「密码至少 8 位」把人往错方向带（F7）。
    """
    phone: str
    new_password: str
    code: str


@app.post("/api/auth/reset")
def reset_password(req: ResetReq):
    """重置密码（未登录）：手机号 + 短信验证码 + 自己设的新密码。
    验证码只用于验证手机号归属，不是新密码；旧密码和全部会话立即失效。

    顺序很关键（F8）：**先验码、再校验密码**。验码成功即标记作废（用完即焚），
    所以哪怕后面密码不合规，这个码也已经烧掉了——按总集规格，一次尝试就该烧一个码。
    原实现先校验密码、再验码，密码不合格时码从未被消费，同一个码能反复用。"""
    if config.SMS_MODE == "disabled":
        _err(403, "短信验证码服务已关闭，无法重置密码，请联系管理员")
    phone = (req.phone or "").strip()
    new_password = req.new_password or ""
    code = (req.code or "").strip()
    user = db.get_user_by_phone(phone)
    if not user:
        _err(400, "该手机号尚未注册")

    code_err = auth.verify_code(phone, "reset", code)
    if code_err:
        _err(400, code_err)

    pw_err = auth.validate_password(new_password)
    if pw_err:
        # 码已作废，必须告知——否则用户会拿同一个码再试，然后收到「已过期」感到莫名其妙
        _err(400, pw_err + "（本次验证码已使用作废，请重新获取验证码）")

    db.update_password(user["id"], auth.hash_password(new_password))
    db.clear_sessions(user["id"])   # 作废全部会话，旧登录态立即踢出
    db.login_success(phone)         # 清掉旧的失败计数/锁定
    return {"ok": True}


@app.get("/api/auth/reset-mode")
def reset_mode():
    """前端据此决定重置密码表单展示哪种方式。现统一使用短信验证码。"""
    return {"mode": "code", "hint": None}


@app.post("/api/auth/change-passwd")
def change_password(request: Request, payload: dict):
    """修改密码（已登录）：旧密码验证通过后设新密码。"""
    user = _bearer(request)
    old = payload.get("old_password") or ""
    new = payload.get("new_password") or ""
    row = db.get_user(user["id"])
    if not row or not auth.check_password(old, row["password_hash"]):
        _err(400, "旧密码不正确")
    pw_err = auth.validate_password(new)
    if pw_err:
        _err(400, pw_err)
    db.update_password(user["id"], auth.hash_password(new))
    db.clear_sessions(user["id"], except_token=user["_token"])   # 保留当前会话，踢掉其他设备
    return {"ok": True}


@app.post("/api/auth/nickname")
def set_nickname(request: Request, payload: dict):
    """改昵称。昵称只用于显示（曲线标题、错题抬头），不参与登录和隔离逻辑。"""
    user = _bearer(request)
    nickname = (payload.get("nickname") or "").strip()
    if not nickname:
        _err(400, "昵称不能为空")
    if len(nickname) > 20:
        _err(400, "昵称最长 20 个字符")
    db.update_nickname(user["id"], nickname)
    return {"ok": True, "nickname": nickname}


@app.post("/api/auth/logout")
def logout(request: Request):
    user = _bearer(request)
    auth.destroy_session(user["_token"])
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    user = _bearer(request)
    return {"ok": True, "user": {"id": user["id"], "phone": user["phone"],
                                 "nickname": user["nickname"],
                                 "is_admin": user.get("is_admin", False)}}


# ---------------------------------------------------------------- 管理员：用户管理

def _require_admin(request: Request) -> dict:
    """管理员专属接口的鉴权：非管理员 403。"""
    user = _bearer(request)
    if not user.get("is_admin"):
        _err(403, "仅管理员可操作")
    return user


@app.get("/api/admin/users")
def admin_list_users(request: Request):
    """管理员查看所有用户：电话/昵称/注册时间/登录次数/是否管理员。"""
    _require_admin(request)
    return {"users": db.list_users()}


@app.post("/api/admin/create-user")
def admin_create_user(request: Request, payload: dict):
    """管理员新建用户：电话 + 昵称 + 初始密码（不走短信，不受自助注册开关影响）。
    创建后把初始密码告知家长，家长登录后可自行改密码。"""
    _require_admin(request)
    phone = (payload.get("phone") or "").strip()
    nickname = (payload.get("nickname") or "").strip()
    password = payload.get("password") or ""
    if not auth.validate_phone(phone):
        _err(400, "手机号格式不正确（应为 11 位，1 开头）")
    if db.get_user_by_phone(phone):
        _err(409, "该手机号已存在")
    if not nickname or len(nickname) > 20:
        _err(400, "昵称不能为空且最长 20 个字符")
    pw_err = auth.validate_password(password)
    if pw_err:
        _err(400, pw_err)
    uid = db.create_user(phone, auth.hash_password(password), nickname)
    if uid is None:
        _err(409, "该手机号已存在")
    return {"ok": True, "user": {"id": uid, "phone": phone, "nickname": nickname}}


# ---------------------------------------------------------------- 意见建议收集

@app.post("/api/suggest")
async def suggest(request: Request, content: str = Form(""),
                  images: list[UploadFile] = File(default=[])):
    """用户意见/建议：追加写入 suggests 文件，作为收集需求的渠道。
    支持附带截图（最多 3 张，压缩成缩略图存 thumb/，不保留原图）。
    记录 时间 / 用户手机号 / 昵称 / 内容 / 图片路径列表，一行一条 JSON，方便 grep 分析。"""
    user = _bearer(request)
    content = (content or "").strip()
    if not content:
        _err(400, "意见内容不能为空")
    if len(content) > 2000:
        _err(400, "意见内容过长（最多 2000 字）")
    if len(images) > 3:
        _err(400, "一次最多附 3 张截图")
    # 压缩每张图：先存 tmp 再压成 thumb/ 缩略图，成功就删 tmp 原图（和错题图一致，只留缩略图）
    img_paths = []
    for img in images:
        if not (img.filename or "").strip():
            continue  # 空文件跳过
        tmp = _save_upload(user["id"], img)
        rel = _make_thumbnail(user["id"], tmp)
        if rel:
            img_paths.append(rel)
        try:
            os.unlink(tmp)  # 原图不留：无论压缩成败都删，避免 tmp 堆积（有 _cleanup_tmp 兜底）
        except OSError:
            pass
    import json as _json
    config.SUGGEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "user_id": user["id"],
        "phone": user["phone"],
        "nickname": user["nickname"],
        "content": content,
        "images": img_paths,
    }
    with config.SUGGEST_FILE.open("a", encoding="utf-8") as f:
        f.write(_json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True}


@app.get("/api/admin/suggests")
def admin_list_suggests(request: Request):
    """管理员查看全部意见建议（倒序，最新在前）。否则意见只是单向留言，没人看得到。"""
    _require_admin(request)
    import json as _json
    items: list[dict] = []
    try:
        if config.SUGGEST_FILE.exists():
            for line in config.SUGGEST_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(_json.loads(line))
                except _json.JSONDecodeError:
                    continue  # 单条脏数据跳过，不整页失败
    except OSError:
        pass  # 文件读不到就当没意见，不报错
    items.reverse()  # 最新在前
    return {"suggests": items}


@app.get("/api/admin/suggest-image")
def admin_suggest_image(request: Request, uid: str, path: str):
    """管理员查看意见里的贴图：按「提交者 user_id + 相对路径」取图。
    仅管理员可用（意见图片存在各自家长的目录下，家长侧走 /api/upload-thumb 只拿得到自己的）。
    双重防穿越：uid 必须是纯数字、path 必须 thumb/ 前缀且 resolve 后仍落在该用户 uploads 目录内。"""
    _require_admin(request)
    if not uid or not uid.isdigit():
        _err(404, "图片不存在")
    if not path or not path.startswith("thumb/"):
        _err(404, "图片路径非法")
    base = (config.UPLOAD_DIR / uid).resolve()
    p = (config.UPLOAD_DIR / uid / path).resolve()
    if not str(p).startswith(str(base)) or not p.is_file():
        _err(404, "图片不存在")
    return FileResponse(p, media_type="image/jpeg")


# ---------------------------------------------------------------- 提取（不落库，原图按用户隔离）

def _save_upload(user_id: int, file: UploadFile) -> str:
    """保存上传照片到本机 uploads/<user_id>/tmp/，返回文件路径。
    照片路径按用户分：别人的确认页里看不到我的原图。"""
    ext = (file.filename or "img.jpg").rsplit(".", 1)[-1].lower() or "jpg"
    if ext not in ("jpg", "jpeg", "png", "webp", "bmp"):
        ext = "jpg"
    dest_dir = config.UPLOAD_DIR / str(user_id) / "tmp"
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    dest = dest_dir / name
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    return str(dest)


def _resolve_thumb(user_id: int, rel: str) -> str | None:
    """把缩略图相对路径（thumb/xxx.jpg）解析为当前用户 uploads 目录下的绝对路径。

    带防穿越校验：只允许 thumb/ 前缀、resolve 后必须落在该用户 uploads 目录内、
    且文件存在。返回绝对路径或 None（非法/不存在）。
    """
    if not rel or not rel.startswith("thumb/"):
        return None
    base = (config.UPLOAD_DIR / str(user_id)).resolve()
    p = (config.UPLOAD_DIR / str(user_id) / rel).resolve()
    if not str(p).startswith(str(base)) or not p.is_file():
        return None
    return str(p)


# 缩略图压缩参数：长边上限 + JPEG 质量。单张原图 3~4MB，压到长边 1080 后约 150~400KB。
THUMB_MAX_SIDE = 1080
THUMB_QUALITY = 82


def _make_thumbnail(user_id: int, src_path: str) -> str:
    """把原图压缩成缩略图存到 uploads/<uid>/thumb/，返回相对路径（相对 UPLOAD_DIR）。
    用 Pillow：长边缩到 THUMB_MAX_SIDE 以内、统一转 JPEG、质量 82。
    返回 '' 表示压缩失败（Pillow 缺失/图损坏），调用方自行决定是否保留原图兜底。"""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ""  # 没装 Pillow 就降级：不生成缩略图，原图按原逻辑处理
    try:
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im)  # 手机拍照的 EXIF 旋转纠正
            im = im.convert("RGB")            # 统一转 RGB，JPEG 才能存
            w, h = im.size
            scale = THUMB_MAX_SIDE / max(w, h)
            if scale < 1:
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            dest_dir = config.UPLOAD_DIR / str(user_id) / "thumb"
            dest_dir.mkdir(parents=True, exist_ok=True)
            name = f"{uuid.uuid4().hex}.jpg"
            dest = dest_dir / name
            im.save(dest, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return f"thumb/{name}"
    except Exception as exc:  # 图损坏等，降级不抛
        print(f"[缩略图] 生成失败 {src_path}: {exc}", flush=True)
        return ""


def _crop_question_image(user_id: int, src_path: str, bbox: list[int]) -> str:
    """按 bbox（0~1000 归一化坐标）从原图裁出题目区域，压缩存 thumb/，返回相对路径。
    裁剪失败/bbox 越界时返回 ''（调用方降级为不显示图，不报错、不阻断入库）。"""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ""
    try:
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            x1, y1, x2, y2 = bbox
            # 归一化 0~1000 → 像素坐标；clamp 到图内，避免越界
            px1 = max(0, min(w - 1, int(round(x1 * w / 1000))))
            py1 = max(0, min(h - 1, int(round(y1 * h / 1000))))
            px2 = max(px1 + 1, min(w, int(round(x2 * w / 1000))))
            py2 = max(py1 + 1, min(h, int(round(y2 * h / 1000))))
            crop = im.crop((px1, py1, px2, py2)).convert("RGB")
            dest_dir = config.UPLOAD_DIR / str(user_id) / "thumb"
            dest_dir.mkdir(parents=True, exist_ok=True)
            name = f"{uuid.uuid4().hex}.jpg"
            crop.save(dest_dir / name, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return f"thumb/{name}"
    except Exception as exc:
        print(f"[错题抠图] 裁剪失败 {src_path} bbox={bbox}: {exc}", flush=True)
        return ""


def _cleanup_tmp(max_age_seconds: int = 86400) -> int:
    """清理 uploads/*/tmp/ 里超过 max_age_seconds 的孤儿临时图（识别后忘了删的）。
    返回删除的文件数。识别成功路径会即时删原图，这里是兜底：识别中途崩溃/用户传了
    没识别就离开留下的垃圾。"""
    removed = 0
    now = time.time()
    uploads = config.UPLOAD_DIR
    if not uploads.exists():
        return 0
    for uid_dir in uploads.iterdir():
        if not uid_dir.is_dir():
            continue
        tmp_dir = uid_dir / "tmp"
        if not tmp_dir.exists():
            continue
        for f in tmp_dir.iterdir():
            try:
                if f.is_file() and now - f.stat().st_mtime > max_age_seconds:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def _vision_gate() -> None:
    """识别前预检：云端 API 未配密钥时直接给出明确提示，不静默失败、不白传照片。"""
    ok, msg = config.vision_ready()
    if not ok:
        _err(503, msg)


# ---------------------------------------------------------------- 写入侧防抖（限流 / 幂等）

# 识别请求防连点：同用户同类识别，最小间隔内的重复请求直接 429。
# 只靠前端把按钮 disabled 不够——刷新页面、双开标签页、手机端手抖连点都会绕过
# 按钮状态，而一次重复上传就是一次完整的大模型调用：既烧钱，又可能给同一份资料
# 灌出两份结果、把同一场考试拆成两条。
_EXTRACT_LAST_AT: dict[tuple[int, str], float] = {}


def _throttle_extract(user: dict, kind: str) -> None:
    """同用户同类识别请求做最小间隔限制；被拦时尚未产生任何识别调用。"""
    now = time.time()
    gap = float(config.EXTRACT_MIN_INTERVAL_SECONDS)
    # 顺手清过期键，避免内存字典跟着用户数无限增长
    for k, t in list(_EXTRACT_LAST_AT.items()):
        if now - t > 300:
            _EXTRACT_LAST_AT.pop(k, None)
    key = (int(user["id"]), kind)
    last = _EXTRACT_LAST_AT.get(key)
    if last is not None and now - last < gap:
        wait = max(1, int(round(gap - (now - last))))
        _err(429, f"操作太快了，请 {wait} 秒后再试（重复上传会重复消耗识别次数）")
    _EXTRACT_LAST_AT[key] = now


# 保存类接口幂等：前端每次「确认」生成一个 request_id，网络重试/用户连点时
# 同一个 id 只写一次，后续请求直接回放第一次的结果。
# 没有 request_id 时完全退化为原来的行为（兼容旧前端与脚本）。
_IDEM_CACHE: dict[tuple[int, str], tuple[float, dict]] = {}


def _idem_hit(user_id: int, request_id: str) -> dict | None:
    if not request_id:
        return None
    now = time.time()
    for k, (t, _v) in list(_IDEM_CACHE.items()):
        if now - t > config.IDEMPOTENT_TTL_SECONDS:
            _IDEM_CACHE.pop(k, None)
    item = _IDEM_CACHE.get((int(user_id), request_id))
    return item[1] if item else None


def _idem_put(user_id: int, request_id: str, resp: dict) -> None:
    if not request_id:
        return
    _IDEM_CACHE[(int(user_id), request_id)] = (time.time(), resp)


@app.post("/api/extract/scores")
def extract_scores(request: Request, files: list[UploadFile] = File(...)):
    # 同步路由：FastAPI 自动丢线程池执行。识别涉及阻塞的视觉 API 调用（单张可达 20s），
    # 若写成 async def 会占住事件循环，导致登录等所有并发请求一起卡死（踩过坑，务必保持 def）。
    user = _bearer(request)
    _vision_gate()
    if len(files) > 5:
        _err(400, "一次最多上传 5 张图片")
    _throttle_extract(user, "scores")
    return JSONResponse(_extract_multi(user["id"], files, "scores"))


@app.post("/api/extract/mistakes")
def extract_mistakes(request: Request, files: list[UploadFile] = File(...)):
    user = _bearer(request)
    _vision_gate()
    if len(files) > 5:
        _err(400, "一次最多上传 5 张图片")
    _throttle_extract(user, "mistakes")
    return JSONResponse(_extract_multi(user["id"], files, "mistakes"))


# ---------------------------------------------------------------- 试卷/答题卡分离（V1.2）

@app.post("/api/extract/paper")
def extract_paper(request: Request, file: UploadFile = File(...)):
    """上传试卷：解析题目 + 检测试卷上是否有手写作答。

    单张试卷（MVP）。返回题目列表 questions[] 与手写检测结果 has_handwriting。
    试卷上的手写作答仅作为「无答题卡时的兜底来源」，答题卡才是作答主来源。

    payload/响应：
      { ok, questions:[{question_no,question_text,student_answer,knowledge_point,bbox}],
        has_handwriting, handwriting_reason }
    手写检测失败时不阻断（has_handwriting=None 表示无法确定，交由前端提示上传答题卡）。
    """
    import extractor
    user = _bearer(request)
    _vision_gate()
    _throttle_extract(user, "paper")
    path = _save_upload(user["id"], file)
    try:
        r = extractor.extract_questions(path)
    except Exception as e:
        return JSONResponse({"ok": False, "error": _friendly_vision_error(e)})
    if not r.get("ok"):
        # 失败也要删原图（失败原因已写日志），试卷原图不保留
        try:
            os.unlink(path)
        except OSError:
            pass
        return JSONResponse({"ok": False, "error": r.get("error", "试卷识别失败")})

    # 手写检测：独立调用，失败降级为「无法确定」不阻断主流程
    has_hw = None
    hw_reason = ""
    try:
        hw = extractor.detect_handwriting(path)
        if hw.get("ok"):
            has_hw = hw.get("has_handwriting")
            hw_reason = hw.get("reason", "")
    except Exception as e:
        print(f"[手写检测] 失败（降级为不确定）: {e}", flush=True)

    # 试卷原图：识别成功压缩成缩略图留存（供后续同卷校验/展示），删原图
    thumb = _make_thumbnail(user["id"], path)
    try:
        os.unlink(path)
    except OSError:
        pass

    # 兜底来源：试卷上检测到手写作答时，直接用它判对错给出错题结果，
    # 让「只传试卷」的用户也能走完流程（页面会提示建议上传答题卡更准）。
    fallback_mistakes = []
    if has_hw is True:
        try:
            fallback_mistakes = extractor.judge_questions(r.get("questions", []))
        except Exception as e:
            print(f"[试卷兜底判错] 失败: {e}", flush=True)

    return JSONResponse({
        "ok": True,
        "questions": r.get("questions", []),
        "has_handwriting": has_hw,
        "handwriting_reason": hw_reason,
        "paper_thumb": thumb or "",
        "fallback_mistakes": fallback_mistakes,
        "raw": r.get("raw", ""),
    })


@app.post("/api/extract/answer-sheet")
def extract_answer_sheet(request: Request, file: UploadFile = File(...),
                         questions: str = Form(""), paper_thumb: str = Form("")):
    """上传答题卡：检测有效作答 → 同卷校验 → 题目答案匹配。

    questions 是前端回传的试卷题目列表（JSON 字符串，前端在试卷上传后暂存，
    答题卡上传时原样带回，无需服务端会话状态）。
    paper_thumb 是试卷缩略图相对路径（试卷上传时返回），用于同卷校验比对。
    返回匹配结果 matches[]（含每题学生作答与匹配置信度），置信度 < 70 的题
    由前端标记为「需人工确认」。答题卡作答作为学生作答主来源。
    """
    import extractor
    import json as _json
    user = _bearer(request)
    _vision_gate()
    # 解析前端回传的试卷题目列表
    try:
        qlist = _json.loads(questions) if questions else []
    except _json.JSONDecodeError:
        _err(400, "试卷题目数据格式错误，请重新上传试卷")
    if not isinstance(qlist, list) or not qlist:
        _err(400, "缺少试卷题目，请先上传试卷再上传答题卡")

    _throttle_extract(user, "sheet")
    path = _save_upload(user["id"], file)
    try:
        # 1) 检测答题卡是否有有效手写作答
        hw = extractor.detect_handwriting(path)
        if hw.get("ok") and not hw.get("has_handwriting"):
            try:
                os.unlink(path)
            except OSError:
                pass
            return JSONResponse({
                "ok": False,
                "error": "这张答题卡上没有检测到有效手写作答，请重新上传包含作答的答题卡",
                "no_handwriting": True,
            })
        # 2) 同卷校验（试卷缩略图 + 答题卡图）。试卷图缺失时跳过，不阻断。
        same_paper = None
        if paper_thumb:
            paper_path = _resolve_thumb(user["id"], paper_thumb)
            if paper_path:
                try:
                    sp = extractor.verify_same_paper(paper_path, path)
                    if sp.get("ok"):
                        same_paper = {
                            "same": sp.get("same"),
                            "confidence": sp.get("confidence"),
                            "reason": sp.get("reason", ""),
                        }
                        # 明确不匹配：直接终止，提示核对
                        if same_paper["same"] is False and same_paper["confidence"] >= 70:
                            try:
                                os.unlink(path)
                            except OSError:
                                pass
                            return JSONResponse({
                                "ok": False,
                                "error": "答题卡与试卷看起来不是同一份，请核对后重新上传",
                                "not_same_paper": True,
                            })
                except Exception as e:
                    print(f"[同卷校验] 失败（跳过）: {e}", flush=True)
        # 3) 题目答案匹配（答题卡作答提取）
        match = extractor.match_questions(qlist, path)
    except Exception as e:
        try:
            os.unlink(path)
        except OSError:
            pass
        return JSONResponse({"ok": False, "error": _friendly_vision_error(e)})

    # 答题卡原图：压缩成缩略图留存（供确认页展示），删原图
    thumb = _make_thumbnail(user["id"], path)
    try:
        os.unlink(path)
    except OSError:
        pass

    if not match.get("ok"):
        return JSONResponse({"ok": False, "error": match.get("error", "匹配失败")})

    matches = match.get("matches", [])
    low_conf = [m for m in matches if m.get("confidence", 0) < 70]
    # 4) 判对错：把匹配结果（题目+答题卡作答）交给文本模型判对错，得到错题列表。
    #    匹配结果里每道题要带回题干/知识点，这里从回传的 qlist 按题号对齐。
    by_no = {}
    for q in qlist:
        by_no[str(q.get("question_no", "")).strip()] = q
    merged = []
    for m in matches:
        q = by_no.get(m.get("question_no"), {})
        merged.append({
            "question_no": m.get("question_no", ""),
            "question_text": q.get("question_text", ""),
            "student_answer": m.get("student_answer", ""),
            "knowledge_point": q.get("knowledge_point", ""),
            "confidence": m.get("confidence"),
            "matched": m.get("matched", True),
            "bbox": q.get("bbox"),
        })
    mistakes = extractor.judge_questions(merged)
    return JSONResponse({
        "ok": True,
        "matches": matches,
        "mistakes": mistakes,
        "low_confidence_count": len(low_conf),
        "same_paper": same_paper,
        "sheet_thumb": thumb or "",
        "raw": match.get("raw", ""),
    })


def _extract_multi(user_id: int, files: list[UploadFile], kind: str) -> dict:
    """多张照片分别识别后合并。任一图识别失败不影响其他图；全失败返回错误。

    图片存储（方案 2：压缩 + 缩略图留存）：
      - 识别成功后，把原图压成缩略图存 thumb/（长边 1080、质量 82），删掉 tmp 原图；
      - 只对「成绩单」保留缩略图（错题图不保留，只留文字结果），缩略图路径随结果返回，
        入库时由前端带上写进 exams.image。
      - Pillow 缺失时降级：保留原图不删（宁可占点空间也不丢图）。"""
    # 先统一存盘（uuid 文件名，线程安全），再并发识别：多张图并行调视觉 API，
    # 总耗时从「张数×单张耗时」降到「约等于单张耗时」，避免多图串行撞上 Nginx 180s 超时。
    saved = [(f, _save_upload(user_id, f)) for f in files]
    results = []
    if len(saved) == 1:
        results.append((saved[0][1], _extract_with(saved[0][1], kind)))
    else:
        with ThreadPoolExecutor(max_workers=min(len(saved), 5)) as pool:
            futures = [pool.submit(_extract_with, path, kind) for _, path in saved]
            results = [(saved[i][1], futures[i].result()) for i in range(len(saved))]

    merged = None
    errors = []
    thumbnail = ""  # 只对成绩单保留一张缩略图（多张取第一张识别成功的）
    for path, r in results:
        if r.get("ok"):
            if kind == "scores" and not thumbnail:
                thumbnail = _make_thumbnail(user_id, path)
                # 生成缩略图成功后删原图；失败则保留原图兜底
                if thumbnail:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
                else:
                    # 没缩略图就别删原图（Pillow 缺失时原图是唯一可看的版本）
                    pass
            else:
                # 错题图：对每条带 bbox 的错题裁出题目原图存 thumb/，再删原图
                for m in r.get("mistakes", []):
                    if m.get("bbox"):
                        m["question_image"] = _crop_question_image(user_id, path, m["bbox"])
                try:
                    os.unlink(path)
                except OSError:
                    pass
            if merged is None:
                merged = r
            else:
                # 合并成绩行 / 错题列表（去重靠用户确认页核对，不做自动去重）
                key = "scores" if kind == "scores" else "mistakes"
                if key in r:
                    merged.setdefault(key, []).extend(r.get(key, []))
                # 多张成绩单：名称/日期取「第一张抄到的」。前一张没抄到就补后面这张的，
                # 但绝不用后一张覆盖前一张——同名同日期的去重就靠这一组值，不能被后面的图带偏。
                if kind == "scores":
                    if not (merged.get("exam_name") or "").strip() and (r.get("exam_name") or "").strip():
                        merged["exam_name"] = r["exam_name"]
                    if not (merged.get("exam_date") or "").strip() and (r.get("exam_date") or "").strip():
                        merged["exam_date"] = r["exam_date"]
        else:
            # 识别失败：原图也别留，删掉（失败原因已写进日志 journal）
            try:
                os.unlink(path)
            except OSError:
                pass
            errors.append(r.get("error", "未知错误"))
    if merged is None:
        # 全失败：返回第一个错误（前端据此提示），附错误数量
        return {"ok": False, "error": errors[0] if errors else "识别失败：未返回结果",
                "detail": f"{len(errors)} 张图片全部识别失败"}
    # 部分成功：带上成功的合并结果，同时附上失败张数提示
    merged["_partial_errors"] = errors
    if thumbnail:
        merged["thumbnail"] = thumbnail
    return merged


def _extract_with(path: str, kind: str) -> dict:
    import extractor
    try:
        if kind == "scores":
            r = extractor.extract_scores(path)
        else:
            r = extractor.extract_mistakes(path)
    except Exception as e:  # Ollama 挂了/超时等，返回统一错误结构
        return {"ok": False, "error": _friendly_vision_error(e)}
    if not r.get("ok"):
        # 识别失败时把原因和模型原始输出写进 journal，事后不用去翻 tmp 图片。
        # 原始输出最多记 1200 字：以前只记 300 字，多次把「看着像截断」误判成
        # max_tokens 不够，其实是日志自己截断了，真正原因（裸换行/中文引号）藏在后面。
        raw = r.get("raw") or ""
        print(f"[提取失败] {kind} 图片={path.rsplit('/', 1)[-1]} "
              f"原因={r.get('error')} 原始长度={len(raw)} 原始输出={raw[:1200]!r}",
              flush=True)
    return r


def _friendly_vision_error(e: Exception) -> str:
    """把底层异常翻译成家长看得懂的中文，而不是甩一堆英文堆栈/HTTP 码。"""
    msg = str(e)
    low = msg.lower()
    if "timed out" in low or "timeout" in low or "超时" in msg:
        return "识别超时：视觉服务响应太慢（可能网络不稳或服务繁忙），请稍后重试"
    if "connection" in low or "refused" in low or "name or service" in low or "resolve" in low:
        return "识别失败：无法连接视觉服务，请检查服务器网络后重试"
    if "401" in msg or "unauthorized" in low:
        return "识别失败：视觉服务密钥无效或已过期，请联系管理员"
    if "http" in low and ("403" in msg or "404" in msg or "429" in msg or "500" in msg or "502" in msg or "503" in msg):
        return f"识别失败：视觉服务异常（{msg[:120]}）"
    if msg and msg.strip():
        return f"识别失败：{msg}"
    return "识别失败：未知错误"


# ---------------------------------------------------------------- 考试 + 成绩

def _validate_scores(rows) -> list[str]:
    """成绩入库前逐条校验（F5）。返回错误说明列表，空列表表示全部通过。

    规则：科目名非空；分数/满分是数字；满分 > 0；0 ≤ 分数 ≤ 满分；
    名次与排名人数要填就一起填，都填时 1 ≤ 名次 ≤ 排名人数。
    校验不过整单拒绝——半截入库比不入库更糟：曲线会带着脏点，家长还看不出来。
    """
    if not isinstance(rows, list):
        return ["scores 必须是数组"]
    errs: list[str] = []
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            errs.append(f"第{i}条：格式不正确（应为对象）")
            continue
        subj = str(r.get("subject") or "").strip()
        who = f"第{i}条（{subj}）" if subj else f"第{i}条"
        if not subj:
            errs.append(f"第{i}条：科目名不能为空")
        try:
            score = float(r.get("score"))
        except (TypeError, ValueError):
            errs.append(f"{who}：分数必须是数字")
            score = None
        try:
            full = float(r.get("full_score"))
        except (TypeError, ValueError):
            errs.append(f"{who}：满分必须是数字")
            full = None
        if full is not None and full <= 0:
            errs.append(f"{who}：满分必须大于 0")
        if score is not None and score < 0:
            errs.append(f"{who}：分数不能为负（当前 {score:g}）")
        if score is not None and full is not None and full > 0 and score > full:
            errs.append(f"{who}：分数 {score:g} 超过满分 {full:g}")

        rank, rank_total = r.get("rank"), r.get("rank_total")
        has_rank = rank not in (None, "")
        has_total = rank_total not in (None, "")
        if has_rank != has_total:
            errs.append(f"{who}：名次与排名人数需同时填写")
        if has_rank and has_total:
            try:
                rk, rt = int(rank), int(rank_total)
            except (TypeError, ValueError):
                errs.append(f"{who}：名次与排名人数必须是整数")
            else:
                if rt <= 0:
                    errs.append(f"{who}：排名人数必须大于 0")
                elif rk < 1:
                    errs.append(f"{who}：名次必须 ≥ 1（当前 {rk}）")
                elif rk > rt:
                    errs.append(f"{who}：名次 {rk} 超过排名人数 {rt}")
    return errs


def _score_err_text(errs: list[str]) -> str:
    """把校验错误拼成一条人话，最多列 6 处，避免刷屏。"""
    head = "；".join(errs[:6])
    return head + (f"（共 {len(errs)} 处问题）" if len(errs) > 6 else "")


_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")


def _parse_exam_date(raw: str) -> str | None:
    """校验考试日期（F11）。只认 YYYY-MM-DD，且必须是真实存在的日期。

    返回规整后的 YYYY-MM-DD；非法返回 None。双重校验：
      1. 正则先卡形态（拒绝 "2026/11/27"、"2026年11月27日"、"abc" 等）；
      2. datetime 再卡真实性（拒绝 2026-13-45、2026-02-30、平年 2-29 等）。
    """
    s = (raw or "").strip()
    m = _DATE_RE.match(s)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    try:
        datetime.date(y, mo, d)
    except ValueError:
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


@app.post("/api/exams")
def create_exam(payload: dict, request: Request):
    """用户确认提取结果后调用：建考试 + 写成绩。payload 含 name/exam_date/scores[]/student_id。

    同名同日期已存在时返回 409 并带 duplicate/exam_id，前端据此问「覆盖还是新建」；
    用户选覆盖则带 overwrite=true 重发，复用原 exam_id 覆盖成绩（F6）。"""
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    name = (payload.get("name") or "").strip()
    raw_date = (payload.get("exam_date") or "").strip()
    scores = payload.get("scores") or []

    # 幂等：前端一次「确认入库」生成一个 request_id，409→覆盖 这一段沿用同一个。
    # 网络抖动后的重试、用户连点，同一个 id 只真正写一次，其余直接回放首次结果。
    request_id = str(payload.get("request_id") or "").strip()
    replay = _idem_hit(user["id"], request_id)
    if replay is not None:
        return replay

    if not name:
        _err(400, "考试名不能为空")
    if len(name) > 40:
        _err(400, "考试名最长 40 个字符")
    if not scores:
        _err(400, "成绩不能为空")

    # 考试日期（F11）：留空/不传默认当天；传了值但非法（格式错或日期不存在）直接 400 拒绝。
    if not raw_date:
        exam_date = datetime.date.today().strftime("%Y-%m-%d")
    else:
        parsed_date = _parse_exam_date(raw_date)
        if parsed_date is None:
            _err(400, f"考试日期「{raw_date}」格式不正确，应为 YYYY-MM-DD 且是真实存在的日期")
        exam_date = parsed_date

    errs = _validate_scores(scores)
    if errs:
        _err(400, "成绩校验未通过，本次未入库：" + _score_err_text(errs))

    dup = db.find_exam(user["id"], sid, name, exam_date)
    overwrite = bool(payload.get("overwrite"))
    if dup and not overwrite:
        return JSONResponse(status_code=409, content={
            "detail": (f"已存在同名同日期的考试「{name}」（{exam_date}），"
                       f"已有科目：{'、'.join(dup['subjects']) or '无'}"),
            "duplicate": True,
            "exam_id": dup["id"],
            "subjects": dup["subjects"],
        })

    exam_id = dup["id"] if dup else db.add_exam(
        user["id"], sid, name, exam_date, payload.get("note", ""), payload.get("image", ""))
    if payload.get("image"):
        # 覆盖/新建时把缩略图路径挂到考试（新建时 add_exam 已带，这里兜底覆盖场景）
        db.set_exam_image(user["id"], sid, exam_id, payload["image"])
    n = db.upsert_scores(user["id"], sid, exam_id, scores)
    resp = {"ok": True, "exam_id": exam_id, "saved": n, "overwritten": bool(dup)}
    _idem_put(user["id"], request_id, resp)
    return resp


@app.get("/api/exams")
def list_exams(request: Request, student_id: int | None = None):
    """考试列表（本人本学生），每条附带该考试已录的成绩，供「我的考试」管理和改分。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    exams = db.list_exams(user["id"], sid)
    by_exam: dict[int, list[dict]] = {}
    for r in db.list_scores(user["id"], sid):
        by_exam.setdefault(r["exam_id"], []).append({
            "subject": r["subject"], "score": r["score"], "full_score": r["full_score"],
            "rank": r["rank"], "rank_total": r["rank_total"], "score_rate": r["score_rate"],
        })
    for e in exams:
        e["scores"] = sorted(by_exam.get(e["id"], []), key=lambda x: x["subject"])
    return {"exams": exams}


@app.delete("/api/exams/{exam_id}")
def delete_exam(exam_id: int, request: Request, student_id: int | None = None):
    """删除考试及其全部成绩、错题（外键级联）。录错的考试终于能删掉了（F6）。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    exam = db.get_exam(user["id"], sid, exam_id)
    if not exam:
        _err(403, "该考试不存在或不是你的数据")
    db.delete_exam(user["id"], sid, exam_id)
    _delete_exam_image(user["id"], exam.get("image") or "")
    return {"ok": True, "deleted": exam_id}


def _delete_exam_image(user_id: int, image: str) -> None:
    """删除考试关联的缩略图文件（考试删除时同步清掉，避免孤儿图堆积）。"""
    if not image:
        return
    # image 是相对路径（thumb/xxx.jpg），只允许删 thumb/ 下的文件，防路径穿越
    if not image.startswith("thumb/"):
        return
    p = (config.UPLOAD_DIR / str(user_id) / image).resolve()
    base = (config.UPLOAD_DIR / str(user_id)).resolve()
    try:
        if str(p).startswith(str(base)) and p.is_file():
            p.unlink()
    except OSError:
        pass


@app.post("/api/exams/{exam_id}/scores")
def update_exam_score(exam_id: int, payload: dict, request: Request,
                      student_id: int | None = None):
    """改单科成绩（F6）：payload 带 subject + 要改的字段，未传的字段沿用原值。
    score_rate 由后端重算，不接受前端传入。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    if not db.get_exam(user["id"], sid, exam_id):
        _err(403, "该考试不存在或不是你的数据")
    subject = (payload.get("subject") or "").strip()
    if not subject:
        _err(400, "缺 subject 参数")
    cur = next((r for r in db.list_scores(user["id"], sid, exam_id)
                if r["subject"] == subject), None)
    if cur is None:
        _err(404, f"该考试下没有「{subject}」这一科")
    merged = {k: cur[k] for k in ("score", "full_score", "rank", "rank_total")}
    merged.update({k: v for k, v in payload.items()
                   if k in ("score", "full_score", "rank", "rank_total")})
    merged["subject"] = subject
    errs = _validate_scores([merged])
    if errs:
        _err(400, "改分校验未通过：" + _score_err_text(errs))
    db.update_score(user["id"], sid, exam_id, subject, merged)
    return {"ok": True}


# ---------------------------------------------------------------- 曲线

@app.get("/api/curve")
def curve(request: Request, subject: str | None = None, student_id: int | None = None):
    """某科跨考试曲线：绝对分 + 得分率双轴，附两条红线阈值。按考试日期升序。
    标题用昵称显示（昵称不参与登录和隔离逻辑，身份永远是 user_id + student_id）。
    注意：subject 设为可选，先鉴权再校验参数——未登录时不能因缺参先返回 422 暴露接口签名。

    subject 为空（前端首次加载用它拉科目列表）时**不报错**，返回空 points + 全部科目：
    约定是「无科目 → 空列表」，不是「无参数 → 400」。原实现返回 400，前端 catch 静默吞掉，
    导致科目下拉永远为空、初始曲线不渲染（F10）。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    exams = db.list_exams(user["id"], sid)
    rows = db.list_scores(user["id"], sid)
    settings = db.get_settings(user["id"])

    subject = (subject or "").strip()
    subjects = sorted({r["subject"] for r in rows})
    if not subject:
        # 只要科目清单，不画点：subjects 供下拉填充，points 为空由前端画空态
        return {
            "subject": "",
            "nickname": user["nickname"],
            "points": [],
            "red_line_score_rate": settings["red_line_score_rate"],
            "red_line_rank": settings["red_line_rank"],
            "subjects": subjects,
        }

    by_exam = {e["id"]: e for e in exams}
    points = []
    for r in rows:
        if r["subject"] != subject:
            continue
        e = by_exam.get(r["exam_id"])
        points.append({
            "exam_id": r["exam_id"],
            "exam_name": e["name"] if e else f"考试{r['exam_id']}",
            "exam_date": e["exam_date"] if e else "",
            "score": r["score"],
            "full_score": r["full_score"],
            "score_rate": r["score_rate"],
            "rank": r["rank"],
            "rank_total": r["rank_total"],
        })
    points.sort(key=lambda p: p["exam_date"])

    # 红线命中标记：得分率 < 阈值，或名次跌出前 N 名（rank 为空则不判名次线）
    for p in points:
        flags = []
        if p["score_rate"] < settings["red_line_score_rate"]:
            flags.append("得分率过低")
        if p["rank"] is not None and p["rank"] > settings["red_line_rank"]:
            flags.append(f"名次跌出前{settings['red_line_rank']}")
        p["alert"] = flags

    # 数据连续性：环比跳变检测。
    # 红线管的是「绝对值危不危险」，这一段管的是「和历史趋势连不连得上」——
    # 幻觉造出来的假数据最典型的表现不是数值越界，而是突然冒出一个和趋势对不上的点。
    # 只跟上一场**不同日期**的考试比：同一天多场（分科考、补考）互相比较没有意义；
    # 满分未知（full_score=0，得分率不可信）的点也不参与比较，避免误报。
    prev = None
    for p in points:
        if prev is not None and p["exam_date"] != prev["exam_date"]:
            rate_ok = p["full_score"] > 0 and prev["full_score"] > 0
            if rate_ok and abs(p["score_rate"] - prev["score_rate"]) >= config.CURVE_JUMP_SCORE_RATE:
                p["alert"].append(
                    f"得分率较上场异常跳变（{prev['score_rate']:.1f}% → {p['score_rate']:.1f}%），请核对本次数据")
            if (p["rank"] is not None and prev["rank"] is not None
                    and abs(p["rank"] - prev["rank"]) >= config.CURVE_JUMP_RANK):
                p["alert"].append(
                    f"名次较上场异常跳变（{prev['rank']} → {p['rank']}），请核对本次数据")
        prev = p

    return {
        "subject": subject,
        "nickname": user["nickname"],
        "points": points,
        "red_line_score_rate": settings["red_line_score_rate"],
        "red_line_rank": settings["red_line_rank"],
        "subjects": subjects,
    }


# ---------------------------------------------------------------- 错题

@app.post("/api/mistakes/confirm")
def confirm_mistakes(payload: dict, request: Request):
    """确认错题入库：exam_id（已有考试）或 exam_name（新建空考试）+ subject + items[]。
    用户没有建过任何考试时，允许直接填考试名新建一个空考试（只挂错题、无成绩），
    避免「错题必须挂在已有考试下、但又没有考试可挂」的死锁。"""
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    exam_id = payload.get("exam_id")
    exam_name = (payload.get("exam_name") or "").strip()
    subject = (payload.get("subject") or "").strip()
    items = payload.get("items") or []
    if not subject or not items:
        _err(400, "缺 subject / items")
    if not exam_id and not exam_name:
        _err(400, "请选择已有考试，或输入新考试名称")

    # 低置信度作答不许静默入库：答题卡匹配置信度低于阈值的题，必须由用户显式确认核对过
    # 才允许落库。这是「识别错了但没报错」最容易漏的一类——题号对得上、字段也齐全，
    # 值却可能接的是另一道题的作答。前端在这类情况下会弹确认框，确认后带 ack 重发。
    if not payload.get("low_confidence_ack"):
        low: list[str] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            try:
                c = it.get("confidence")
                c = None if c in (None, "") else float(c)
            except (TypeError, ValueError):
                c = None
            if c is not None and c < config.MATCH_LOW_CONFIDENCE:
                low.append(str(it.get("question_no") or "?"))
        if low:
            _err(400, f"第 {'、'.join(low[:8])} 题的作答匹配置信度低于 "
                      f"{config.MATCH_LOW_CONFIDENCE}%，请先核对「你的答案」后再入库")
    # 新建空考试：只建考试不录成绩（成绩后续可单独录入）
    if exam_name and not exam_id:
        if len(exam_name) > 40:
            _err(400, "考试名最长 40 个字符")
        # 同名同日期的考试已存在则直接复用，避免错题散到两个同名考试里
        today = datetime.date.today().strftime("%Y-%m-%d")
        dup = db.find_exam(user["id"], sid, exam_name, today)
        exam_id = dup["id"] if dup else db.add_exam(user["id"], sid, exam_name, today)
    if not db.get_exam(user["id"], sid, int(exam_id)):
        _err(403, "该考试不存在或不是你的数据")
    n = db.add_mistakes(user["id"], sid, int(exam_id), subject, items, status="confirmed")
    return {"ok": True, "saved": n}


@app.post("/api/mistakes/update")
def update_mistake(payload: dict, request: Request):
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    mid = payload.get("id")
    if not mid:
        _err(400, "缺 id")
    ok = db.update_mistake(user["id"], sid, int(mid), payload.get("fields") or {})
    if not ok:
        _err(403, "该错题不存在或不是你的数据")
    return {"ok": True}


@app.post("/api/mistakes/delete")
def delete_mistakes(payload: dict, request: Request):
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    ids = payload.get("ids") or []
    if not ids:
        _err(400, "缺 ids")
    return {"ok": True, "deleted": db.delete_mistakes(user["id"], sid, [int(i) for i in ids])}


@app.get("/api/upload-thumb")
def upload_thumb(request: Request, path: str, size: int | None = None):
    """按当前登录用户返回一张缩略图（确认页阶段图片还没挂到考试上，靠相对路径取）。
    只允许 thumb/ 前缀，防路径穿越；图片不存在返回 404。
    可选 size 参数：把图片压缩到「长边 ≤ size」再返回（导出 PDF 用，减小体积提速），
    不落盘、不影响原图；不传 size 则原样返回。"""
    user = _bearer(request)
    if not path or not path.startswith("thumb/"):
        _err(404, "图片路径非法")
    p = (config.UPLOAD_DIR / str(user["id"]) / path).resolve()
    base = (config.UPLOAD_DIR / str(user["id"])).resolve()
    if not str(p).startswith(str(base)) or not p.is_file():
        _err(404, "图片不存在")
    if not size or size <= 0:
        return FileResponse(p, media_type="image/jpeg")
    # 导出压缩：长边压到 size 以内，JPEG 质量 75，显著减小体积（原题图可达 700KB+）
    try:
        from PIL import Image, ImageOps
        import io
        with Image.open(p) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if max(w, h) > size:
                scale = size / max(w, h)
                im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
            im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=75, optimize=True)
        return Response(content=buf.getvalue(), media_type="image/jpeg")
    except Exception:
        # Pillow 缺失或处理失败：降级为原样返回，不阻断导出
        return FileResponse(p, media_type="image/jpeg")


@app.get("/api/exams/{exam_id}/image")
def exam_image(exam_id: int, request: Request, student_id: int | None = None):
    """返回考试关联的缩略图（仅本人本学生）。图片走鉴权接口而非静态目录，防止越权看图。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    exam = db.get_exam(user["id"], sid, exam_id)
    if not exam:
        _err(403, "该考试不存在或不是你的数据")
    image = exam.get("image") or ""
    if not image:
        _err(404, "该考试没有图片")
    # 只允许访问 thumb/ 下的相对路径，防路径穿越
    if not image.startswith("thumb/"):
        _err(404, "图片路径非法")
    p = (config.UPLOAD_DIR / str(user["id"]) / image).resolve()
    base = (config.UPLOAD_DIR / str(user["id"])).resolve()
    if not str(p).startswith(str(base)) or not p.is_file():
        _err(404, "图片不存在")
    return FileResponse(p, media_type="image/jpeg")


@app.get("/api/mistakes")
def list_mistakes(request: Request, exam_id: int | None = None,
                  subject: str | None = None, status: str | None = None,
                  student_id: int | None = None):
    user = _bearer(request)
    sid = _require_student(user, student_id)
    return {"mistakes": db.list_mistakes(user["id"], sid, exam_id, status, subject)}


@app.post("/api/mistakes/solve")
def solve_mistake(payload: dict, request: Request):
    """V2：给一道错题补写「正确答案 + 解题过程」，单独存到 ai_solution 字段。

    用题目原文（无需图片）调文本模型；结果与人工确认过的 solution 分开存、不覆盖，
    并显著标注「AI 生成，请核对」。返回原文供前端展示，落库 status=generated。
    """
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    mid = payload.get("id")
    if not mid:
        _err(400, "缺 id")
    m = db.get_mistake(user["id"], sid, int(mid))
    if not m:
        _err(403, "该错题不存在或不是你的数据")
    if not (m.get("question_text") or "").strip():
        _err(400, "这道题没有题目原文，无法生成解题过程")

    import extractor
    try:
        text = extractor.solve_mistake(
            m.get("question_text") or "",
            m.get("student_answer") or "",
            m.get("knowledge_point") or "",
        )
    except Exception as e:
        _err(502, f"AI 解题失败：{e}")
    if not (text or "").strip():
        _err(502, "AI 未返回内容，请稍后重试")
    # 轻量规整：部分模型会漏掉「正确答案：」标签（直接给答案值），这里兜底补上，
    # 保证前端展示时「正确答案 / 解题过程」两块结构清晰可读。
    text = text.strip()
    if not text.startswith("正确答案"):
        text = "正确答案：\n" + text

    db.set_mistake_ai_solution(user["id"], sid, int(mid), text, "generated")
    return {"ok": True, "ai_solution": text}


@app.get("/api/weakpoints")
def weakpoints(request: Request, subject: str | None = None, student_id: int | None = None):
    user = _bearer(request)
    sid = _require_student(user, student_id)
    return {"nickname": user["nickname"], "weakpoints": db.weak_points(user["id"], sid, None, subject)}


# ---------------------------------------------------------------- 错题重练

@app.get("/api/review/today")
def review_today(request: Request, student_id: int | None = None):
    """今日重练清单：为该用户该学生的所有 confirmed 错题兜底补建复习计划，再返回今天到期的。
    返回 { nickname, today, total_due, items:[{plan_id, box, review_count, ...错题字段}] }。"""
    user = _bearer(request)
    sid = _require_student(user, student_id)
    db.ensure_review_plans(user["id"], sid)
    items = db.list_due_reviews(user["id"], sid)
    return {
        "nickname": user["nickname"],
        "today": datetime.date.today().isoformat(),
        "total_due": len(items),
        "items": items,
    }


@app.post("/api/review/answer")
def review_answer(payload: dict, request: Request):
    """提交一道题「做对/做错」。correct=true 进下一记忆盒（间隔变长），false 归 0 盒。
    返回更新后的 box / due_date / interval，前端据此即时反馈「下次什么时候再练」。"""
    user = _bearer(request)
    sid = _require_student(user, payload.get("student_id"))
    mid = payload.get("id")
    correct = payload.get("correct")
    if mid is None or correct is None:
        _err(400, "缺 id 或 correct")
    plan = db.answer_review(user["id"], sid, int(mid), bool(correct))
    if plan is None:
        _err(403, "该错题不存在或不是你的数据")
    return {"ok": True, **plan}


# ---------------------------------------------------------------- 设置

@app.get("/api/settings")
def get_settings(request: Request):
    user = _bearer(request)
    return db.get_settings(user["id"])


@app.post("/api/settings")
def set_settings(payload: dict, request: Request):
    user = _bearer(request)
    if "red_line_score_rate" in payload:
        try:
            rate = float(payload["red_line_score_rate"])
        except (TypeError, ValueError):
            _err(400, "警戒线得分率必须是数字（0~100）")
        if not (0 <= rate <= 100):
            _err(400, f"警戒线得分率必须在 0~100 之间（当前 {rate:g}）")
        db.set_setting(user["id"], "red_line_score_rate", rate)
    if "red_line_rank" in payload:
        try:
            rank = int(payload["red_line_rank"])
        except (TypeError, ValueError):
            _err(400, "警戒线名次必须是整数（≥1）")
        if rank < 1:
            _err(400, f"警戒线名次必须 ≥1（当前 {rank}）")
        db.set_setting(user["id"], "red_line_rank", rank)
    return db.get_settings(user["id"])


# ---------------------------------------------------------------- 静态页面

app.mount("/static", StaticFiles(directory=config.BASE / "static"), name="static")


# ---------------------------------------------------------------- ToB 多租户（教培机构）
# 机构=租户。所有机构/班级数据访问都必须先过成员校验，跨机构一律 403。
# 角色：owner(创建者) / admin(管理员) / teacher(老师)。
#   - owner/admin：管成员、管班级（_require_org_manager）
#   - 全体成员：看班级/学生/看板、录错题/成绩（_require_org_member）


def _require_org_member(user: dict, org_id: int) -> dict:
    """校验当前用户是机构成员，否则 403。返回成员记录（含 role）。"""
    member = db.get_org_member(org_id, user["id"])
    if not member:
        _err(403, "你不是该机构成员，无权访问")
    return member


def _require_org_manager(user: dict, org_id: int) -> dict:
    """校验当前用户是机构 owner/admin，否则 403。"""
    member = _require_org_member(user, org_id)
    if member["role"] not in (db.ROLE_OWNER, db.ROLE_ADMIN):
        _err(403, "仅机构管理员可执行此操作")
    return member


def _require_class_member(user: dict, class_id: int):
    """取班级 + 校验当前用户是该班级所属机构成员。返回 (class, member)。"""
    cls = db.get_class(class_id)
    if not cls:
        _err(404, "班级不存在")
    member = _require_org_member(user, cls["org_id"])
    return cls, member


@app.post("/api/orgs")
def create_org_api(payload: dict, request: Request):
    """创建机构（任意登录用户），创建者自动成为 owner。"""
    user = _bearer(request)
    name = (payload.get("name") or "").strip()
    if not name:
        _err(400, "机构名称不能为空")
    if len(name) > 40:
        _err(400, "机构名称最长 40 个字符")
    org_id = db.create_org(user["id"], name)
    if org_id is None:
        _err(500, "创建机构失败")
    return {"ok": True, "org_id": org_id}


@app.get("/api/orgs")
def list_orgs_api(request: Request):
    """当前用户加入的机构列表（含角色）。"""
    user = _bearer(request)
    return {"orgs": db.list_orgs_for_user(user["id"])}


@app.get("/api/orgs/{org_id}")
def get_org_api(org_id: int, request: Request):
    user = _bearer(request)
    _require_org_member(user, org_id)
    org = db.get_org(org_id)
    return {"org": org}


@app.get("/api/orgs/{org_id}/members")
def list_org_members_api(org_id: int, request: Request):
    user = _bearer(request)
    _require_org_member(user, org_id)
    return {"members": db.list_org_members(org_id)}


@app.post("/api/orgs/{org_id}/members")
def add_org_member_api(org_id: int, payload: dict, request: Request):
    """通过手机号加成员（owner/admin）。"""
    user = _bearer(request)
    _require_org_manager(user, org_id)
    phone = (payload.get("phone") or "").strip()
    if not phone:
        _err(400, "手机号不能为空")
    target = db.get_user_by_phone(phone)
    if not target:
        _err(404, "该手机号未注册，请先注册账号")
    if not db.add_org_member(org_id, target["id"], payload.get("role") or db.ROLE_TEACHER):
        _err(409, "该用户已是机构成员")
    return {"ok": True, "user_id": target["id"]}


@app.post("/api/orgs/{org_id}/members/role")
def update_org_member_role_api(org_id: int, payload: dict, request: Request):
    """改成员角色（owner/admin）。owner 不可被改，也不能把别人改成 owner。"""
    user = _bearer(request)
    _require_org_manager(user, org_id)
    member_id = payload.get("user_id")
    if member_id is None:
        _err(400, "缺 user_id")
    if not db.update_org_member_role(org_id, int(member_id), payload.get("role")):
        _err(400, "无法修改该成员角色（owner 不可改，或成员不存在）")
    return {"ok": True}


@app.post("/api/orgs/{org_id}/members/remove")
def remove_org_member_api(org_id: int, payload: dict, request: Request):
    """移除成员（owner/admin）。owner 不可移除。"""
    user = _bearer(request)
    _require_org_manager(user, org_id)
    member_id = payload.get("user_id")
    if member_id is None:
        _err(400, "缺 user_id")
    if not db.remove_org_member(org_id, int(member_id)):
        _err(400, "无法移除该成员（owner 不可移除，或成员不存在）")
    return {"ok": True}


@app.post("/api/orgs/{org_id}/classes")
def create_class_api(org_id: int, payload: dict, request: Request):
    """建班级（owner/admin）。"""
    user = _bearer(request)
    _require_org_manager(user, org_id)
    name = (payload.get("name") or "").strip()
    if not name:
        _err(400, "班级名称不能为空")
    if len(name) > 40:
        _err(400, "班级名称最长 40 个字符")
    cid = db.create_class(org_id, name)
    return {"ok": True, "class_id": cid}


@app.get("/api/orgs/{org_id}/classes")
def list_classes_api(org_id: int, request: Request):
    """班级列表（全体成员）。"""
    user = _bearer(request)
    _require_org_member(user, org_id)
    return {"classes": db.list_classes(org_id)}


@app.post("/api/orgs/{org_id}/students")
def create_org_student_api(org_id: int, payload: dict, request: Request):
    """机构加学生（全体成员，方便老师录学生）。"""
    user = _bearer(request)
    _require_org_member(user, org_id)
    name = (payload.get("name") or "").strip()
    if not name:
        _err(400, "学生姓名不能为空")
    if len(name) > 20:
        _err(400, "学生姓名最长 20 个字符")
    sid = db.create_org_student(org_id, name, payload.get("phone") or "")
    return {"ok": True, "org_student_id": sid}


@app.get("/api/orgs/{org_id}/students")
def list_org_students_api(org_id: int, request: Request):
    """机构学生池列表（全体成员）。"""
    user = _bearer(request)
    _require_org_member(user, org_id)
    return {"students": db.list_org_students(org_id)}


@app.post("/api/classes/{class_id}/students")
def add_class_student_api(class_id: int, payload: dict, request: Request):
    """学生入班（全体成员）。"""
    user = _bearer(request)
    _require_class_member(user, class_id)
    sid = payload.get("org_student_id")
    if sid is None:
        _err(400, "缺 org_student_id")
    if not db.add_student_to_class(class_id, int(sid)):
        _err(400, "入班失败（学生不属于本机构、已入班或班级不存在）")
    return {"ok": True}


@app.get("/api/classes/{class_id}/students")
def list_class_students_api(class_id: int, request: Request):
    """班级学生列表（全体成员）。"""
    user = _bearer(request)
    _require_class_member(user, class_id)
    return {"students": db.list_class_students(class_id)}


@app.post("/api/classes/{class_id}/students/remove")
def remove_class_student_api(class_id: int, payload: dict, request: Request):
    """移除班级学生（owner/admin）。"""
    user = _bearer(request)
    cls, _ = _require_class_member(user, class_id)
    _require_org_manager(user, cls["org_id"])
    sid = payload.get("org_student_id")
    if sid is None:
        _err(400, "缺 org_student_id")
    db.remove_student_from_class(class_id, int(sid))
    return {"ok": True}


@app.get("/api/classes/{class_id}/dashboard")
def class_dashboard_api(class_id: int, request: Request):
    """班级看板：学生数 + 错因分布 + 薄弱点 TOP10 + 成绩分布（全体成员）。"""
    user = _bearer(request)
    _require_class_member(user, class_id)
    return db.get_class_dashboard(class_id)


@app.post("/api/classes/{class_id}/students/{org_student_id}/mistakes")
def add_org_mistake_api(class_id: int, org_student_id: int, payload: dict, request: Request):
    """给班级学生录一条错题（全体成员）。"""
    user = _bearer(request)
    cls, _ = _require_class_member(user, class_id)
    subject = (payload.get("subject") or "").strip()
    if not subject:
        _err(400, "科目不能为空")
    error_type = (payload.get("error_type") or "").strip()
    if error_type not in ("计算错误", "概念不清", "审题失误", "空白"):
        _err(400, "错因必须是：计算错误/概念不清/审题失误/空白")
    mid = db.add_org_mistake(cls["org_id"], class_id, org_student_id, subject, payload)
    if mid is None:
        _err(400, "录入失败（学生不属于本机构或未入该班）")
    return {"ok": True, "mistake_id": mid}


@app.post("/api/classes/{class_id}/students/{org_student_id}/scores")
def add_org_score_api(class_id: int, org_student_id: int, payload: dict, request: Request):
    """给班级学生录一科成绩（全体成员）。"""
    user = _bearer(request)
    cls, _ = _require_class_member(user, class_id)
    subject = (payload.get("subject") or "").strip()
    if not subject:
        _err(400, "科目不能为空")
    try:
        score = float(payload.get("score"))
        full_score = float(payload.get("full_score"))
    except (TypeError, ValueError):
        _err(400, "分数必须是数字")
    if full_score <= 0:
        _err(400, "满分必须大于 0")
    if score < 0 or score > full_score:
        _err(400, "分数必须在 0 到满分之间")
    sid = db.add_org_score(cls["org_id"], class_id, org_student_id, subject, score, full_score)
    if sid is None:
        _err(400, "录入失败（学生不属于本机构或未入该班）")
    return {"ok": True, "score_id": sid}


# ---------------------------------------------------------------- 班级成绩批量导入（Excel/CSV）

def _read_tabular(file: UploadFile):
    """读 .xlsx/.csv 为二维字符串列表（去首尾空白）。不支持则返回 None。"""
    filename = (file.filename or "").lower()
    raw = file.file.read()
    if filename.endswith(".csv"):
        import csv as _csv
        import io as _io
        text = raw.decode("utf-8-sig", errors="replace")
        return [list(r) for r in _csv.reader(_io.StringIO(text))]
    if filename.endswith((".xlsx", ".xlsm")):
        import io as _io
        import openpyxl
        wb = openpyxl.load_workbook(_io.BytesIO(raw), data_only=True)
        ws = wb.active
        return [["" if c is None else str(c).strip() for c in row]
                for row in ws.iter_rows(values_only=True)]
    return None


def _parse_score_table(rows: list) -> dict:
    """横向成绩表 -> {subjects, full_scores, students}。第一列姓名，其余列科目。"""
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("表格为空")
    header = [str(c).strip() for c in rows[0]]
    if not header or header[0] not in ("姓名", "学生", "学生姓名", "学员", "名字", "name"):
        raise ValueError("第一列必须是「姓名」")
    subjects = [h for h in header[1:] if h]
    if not subjects:
        raise ValueError("没有科目列（表头至少要有姓名 + 一个科目）")
    full_scores = {s: 100.0 for s in subjects}
    data_start = 1
    # 满分行：第二行第一列为「满分/总分」时解析各科满分
    if len(rows) > 1 and str(rows[1][0]).strip() in ("满分", "总分", "满分值", "full"):
        data_start = 2
        for i, s in enumerate(subjects):
            cell = str(rows[1][i + 1]).strip() if i + 1 < len(rows[1]) else ""
            try:
                v = float(cell)
                if v > 0:
                    full_scores[s] = v
            except (TypeError, ValueError):
                pass
    students = []
    for r in rows[data_start:]:
        name = str(r[0]).strip() if r else ""
        if not name or name in ("合计", "总计", "平均分", "平均", "name"):
            continue
        scores = {}
        for i, s in enumerate(subjects):
            cell = str(r[i + 1]).strip() if i + 1 < len(r) else ""
            if cell in ("", "-", "/", "—", "缺", "缺考", "无"):
                continue
            try:
                scores[s] = float(cell)
            except (TypeError, ValueError):
                continue
        if scores:
            students.append({"name": name, "scores": scores})
    return {"subjects": subjects, "full_scores": full_scores, "students": students}


@app.post("/api/classes/{class_id}/import-scores")
def import_class_scores_api(class_id: int, request: Request, file: UploadFile = File(...)):
    """批量导入班级成绩表（.xlsx/.csv，横向：姓名+各科，可选满分行）。"""
    user = _bearer(request)
    cls, _ = _require_class_member(user, class_id)
    rows = _read_tabular(file)
    if rows is None:
        _err(400, "只支持 .csv / .xlsx 文件")
    try:
        parsed = _parse_score_table(rows)
    except ValueError as e:
        _err(400, str(e))
    if not parsed["students"]:
        _err(400, "没有可导入的数据行（请确认有姓名和成绩）")
    class_students = db.list_class_students(class_id)
    name_to_sid = {s["name"].strip(): s["org_student_id"] for s in class_students}
    imported = 0
    matched = 0
    skipped = []
    bad = 0
    for stu in parsed["students"]:
        sid = name_to_sid.get(stu["name"])
        if sid is None:
            skipped.append(stu["name"])
            continue
        matched += 1
        for subject, score in stu["scores"].items():
            full = parsed["full_scores"].get(subject, 100.0)
            if score < 0 or score > full:
                bad += 1
                continue
            db.upsert_org_score(cls["org_id"], class_id, sid, subject, score, full)
            imported += 1
    return {
        "ok": True,
        "imported": imported,
        "matched_students": matched,
        "skipped_students": skipped,
        "bad_cells": bad,
        "subjects": parsed["subjects"],
    }


@app.get("/api/classes/{class_id}/scores-template")
def scores_template_api(class_id: int, request: Request):
    """下载班级成绩导入模板（CSV：姓名 + 示例科目 + 满分行 + 班级学生名单）。"""
    user = _bearer(request)
    _require_class_member(user, class_id)
    students = db.list_class_students(class_id)
    import csv as _csv
    import io as _io
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["姓名", "数学", "语文", "英语"])
    w.writerow(["满分", 100, 100, 100])
    for s in students:
        w.writerow([s["name"], "", "", ""])
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=scores_template.csv"},
    )


@app.get("/tob")
def tob_page():
    return FileResponse(config.BASE / "static" / "tob.html")


@app.get("/")
def index():
    return FileResponse(config.BASE / "static" / "index.html")


def _heal_stale_tmp() -> None:
    """启动兜底：清掉超过 24 小时的 tmp 孤儿临时图（识别后忘了删的）。
    失败不影响启动。放文件末尾、所有函数定义之后调用，确保 _cleanup_tmp 已就绪。"""
    try:
        n = _cleanup_tmp(max_age_seconds=86400)
        if n:
            print(f"[启动清理] 已删除 {n} 张过期临时图")
    except Exception as exc:  # noqa: BLE001
        print(f"[启动清理] 清理临时图失败（不影响服务）：{exc}")


_heal_stale_tmp()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT)
