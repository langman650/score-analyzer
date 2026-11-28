"""用户认证业务逻辑：密码哈希 / 复杂度校验 / 短信验证码 / 会话 token。

设计定稿（11/25）：
- 手机号 = 唯一账号；日常登录手机号+密码，验证码只用于注册和找回密码两个场景。
- 密码复杂度只两条：>=8 位 + 同时含字母和数字；后端必须再验一遍。
- 验证码：6 位纯数字、5 分钟有效、用完即焚、与「手机号+用途」绑定、输错 5 次作废。
- 限频：同号 60 秒 1 条、一天 5 条（短信按条扣费，不设限会被刷爆）。
- 短信通道：SMS_MODE=aliyun 走阿里云「短信认证」（个人实名可用、免企业资质/免申请签名模板）；
  SMS_MODE=none 自用（验证码直接回显，仅供本地验收）；disabled 关闭。
"""
import hashlib
import hmac
import json
import re
import secrets
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import config
import db

PHONE_RE = re.compile(r"^1\d{10}$")


# ---------------- 密码 ----------------

def validate_password(p: str) -> str | None:
    """返回错误提示；None 表示通过。只两条规则，别加戏。"""
    if len(p) < config.PASSWORD_MIN_LEN:
        return config.PASSWORD_HINT
    if not re.search(r"[A-Za-z]", p) or not re.search(r"\d", p):
        return config.PASSWORD_HINT
    return None


def hash_password(p: str) -> str:
    """pbkdf2_hmac（stdlib，无第三方依赖），存 salt$hash。"""
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 100_000)
    return f"{salt}${h.hex()}"


def check_password(p: str, stored: str) -> bool:
    try:
        salt, expect = stored.split("$", 1)
    except ValueError:
        return False
    h = hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 100_000)
    return secrets.compare_digest(h.hex(), expect)


def validate_phone(phone: str) -> bool:
    return bool(PHONE_RE.match(phone or ""))


# ---------------- 验证码 ----------------

def _gen_code() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(config.SMS_CODE_LEN))


# ---------------- 阿里云「短信认证」服务（stdlib 手写 RPC 签名，零第三方依赖） ----------------
# 用号码认证服务 PNVS 的 SendSmsVerifyCode：个人实名可用、免企业资质/免申请签名模板。
# 验证码由我们自己生成（沿用 SMS_CODE_LEN + db 里已有的存验/限频逻辑），
# 通过 TemplateParam.code 传给系统赠送模板里的「验证码」变量；有效期变量传分钟数。

_ALIYUN_ENDPOINT = "https://dypnsapi.aliyuncs.com/"


def _send_aliyun_sms(phone: str, code: str) -> None:
    """调用阿里云短信认证 SendSmsVerifyCode。RPC 风格 AK 签名（不依赖官方 SDK）。
    失败抛异常，由上层转成可读提示。"""
    ak = config.ALIYUN_SMS_ACCESS_KEY_ID
    sk = config.ALIYUN_SMS_ACCESS_KEY_SECRET
    sign_name = config.ALIYUN_SMS_SIGN_NAME
    tpl = config.ALIYUN_SMS_TEMPLATE_CODE
    if not (ak and sk and sign_name and tpl):
        raise RuntimeError("阿里云短信认证未配置完整（AccessKeyId/Secret/赠送签名/赠送模板Code），请在 .env 补齐后重启")

    # 系统赠送模板含「验证码」「有效期」两个变量：变量名以控制台模板为准，这里用 code + min。
    # 注意：阿里云对 TemplateParam 要求紧凑 JSON（不带空格），否则报 isv.INVALID_PARAMETERS。
    template_param = '{"code":"%s","min":"%d"}' % (code, config.SMS_CODE_TTL_SECONDS // 60)
    params = {
        "PhoneNumber": phone,
        "SignName": sign_name,
        "TemplateCode": tpl,
        "TemplateParam": template_param,
        "CodeLength": str(config.SMS_CODE_LEN),
        "ValidTime": str(config.SMS_CODE_TTL_SECONDS),
        # 不用系统生成验证码，所以不传 CodeType / ReturnVerifyCode/占位符；用我们自己的码，自己比对
    }

    # 公共参数 + 签名（阿里云 RPC 签名规范）
    body = dict(params)
    now = datetime.now(timezone.utc)
    body["AccessKeyId"] = ak
    body["Action"] = "SendSmsVerifyCode"
    body["Version"] = "2017-05-25"
    body["Format"] = "JSON"
    body["RegionId"] = "cn-hangzhou"
    body["SignatureMethod"] = "HMAC-SHA1"
    body["SignatureVersion"] = "1.0"
    body["SignatureNonce"] = secrets.token_hex(16)
    body["Timestamp"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 按 key 排序拼 canonicalized query string，做 URL 编码
    def _pct(s: str) -> str:
        return urllib.parse.quote(str(s), safe="~")

    sorted_keys = sorted(body.keys())
    canon = "&".join(f"{_pct(k)}={_pct(body[k])}" for k in sorted_keys)
    string_to_sign = "POST&%2F&" + _pct(canon)
    sig = hmac.new((sk + "&").encode("utf-8"), string_to_sign.encode("utf-8"),
                   hashlib.sha1).digest()
    import base64
    body["Signature"] = base64.b64encode(sig).decode("utf-8")

    data = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(_ALIYUN_ENDPOINT, data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    code_ret = result.get("Code", "")
    if code_ret != "OK":
        msg = result.get("Message", "未知错误")
        raise RuntimeError(f"短信发送失败：{code_ret} {msg}")


def send_sms(phone: str, text: str) -> None:
    """短信通道接入点。按 config.SMS_MODE 分派：
    - aliyun：真发阿里云短信
    - none：自用模式，只打日志（验证码由 send_code 回显 dev_code）
    - 其他：不发送，仅打日志
    text 里已含验证码，但阿里云模板用 ${code} 占位，这里单独从调用处传 code。
    因此本函数对 aliyun 实际不起作用，真实发送在 send_code 里按 code 走 _send_aliyun_sms。
    """
    print(f"[SMS][{config.SMS_MODE}] -> {phone}: {text}")


def send_code(phone: str, purpose: str) -> dict:
    """发验证码。purpose 只允许 register / reset。返回 {ok, error, dev_code}。
    dev_code 仅在 SMS_MODE=none（自用模式）返回，供全流程自测。"""
    now = datetime.now()
    if purpose not in ("register", "reset"):
        return {"ok": False, "error": "验证码用途不合法"}
    # 注册场景：手机号已存在就不发（防骚扰已注册用户）；找回场景相反
    if purpose == "register" and db.get_user_by_phone(phone):
        return {"ok": False, "error": "该手机号已注册，可直接登录或找回密码"}
    if purpose == "reset" and not db.get_user_by_phone(phone):
        return {"ok": False, "error": "该手机号尚未注册"}
    # 限频：60 秒 1 条、一天 5 条
    if db.sms_recently_sent(phone, now, config.SMS_SEND_INTERVAL_SECONDS):
        return {"ok": False, "error": "发送太频繁，请 1 分钟后再试"}
    if db.sms_sent_today(phone, now) >= config.SMS_DAILY_LIMIT:
        return {"ok": False, "error": "今日验证码已达上限（5 条），请明天再试"}
    code = _gen_code()

    if config.SMS_MODE == "aliyun":
        # 真发短信：先调阿里云，成功才落库（失败不占 60 秒重发窗口、不留下无效码）
        try:
            _send_aliyun_sms(phone, code)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"短信发送失败，请稍后重试（{e}）"}
        db.save_sms_code(phone, purpose, code, now, config.SMS_CODE_TTL_SECONDS)
        return {"ok": True}

    db.save_sms_code(phone, purpose, code, now, config.SMS_CODE_TTL_SECONDS)
    send_sms(phone, f"【成绩分析】验证码 {code}，{config.SMS_CODE_TTL_SECONDS // 60} 分钟内有效，"
                    f"用于{'注册' if purpose == 'register' else '找回密码'}。")
    out = {"ok": True}
    if config.SMS_MODE == "none":
        out["dev_code"] = code
        out["notice"] = "短信服务未接入（自用模式），验证码直接返回；给家长群用之前必须换成真短信"
    return out


def verify_code(phone: str, purpose: str, code: str) -> str | None:
    """验码。成功：用完即焚（标记 used），返回 None；失败返回错误提示。
    - 一个码不能又注册又重置：码与 purpose 绑定查询；
    - 输错累计 5 次作废；过期作废。"""
    entry = db.get_active_sms_code(phone, purpose)
    if not entry or entry["expires_at"] < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
        # 区分「用过了」和「真过期了」：用完即焚的码被重复使用时，
        # 提示「已失效」才不会让人以为是等太久过期（F8 验收要求的措辞）。
        last = db.last_sms_code(phone, purpose)
        if last and last["used"]:
            return "验证码已失效（每个验证码只能用一次），请重新发送"
        return "验证码已过期，请重新发送"
    if entry["fail_count"] >= config.SMS_CODE_MAX_FAILS:
        return "验证码错误次数过多已作废，请重新发送"
    if code != entry["code"]:
        db.bump_sms_fail(entry["id"])
        left = config.SMS_CODE_MAX_FAILS - entry["fail_count"] - 1
        return f"验证码错误（还可尝试 {max(left, 0)} 次）"
    db.mark_sms_used(entry["id"])
    return None


# 固定重置口令已彻底移除：全局共用口令 + 手机号 = 可改任何人密码，风险过高。
# 找回密码统一走 verify_code(phone, "reset", code) 短信验证码。


# ---------------- 会话 ----------------

def create_session(user_id: int) -> str:
    """签发 token。每次顺带清一把过期会话（自用规模，成本可忽略）。"""
    token = secrets.token_urlsafe(32)
    now = datetime.now()
    exp = now + timedelta(days=config.TOKEN_EXPIRE_DAYS)
    db.save_session(token, user_id, now, exp)
    db.delete_expired_sessions(now)
    return token


def user_from_token(token: str) -> dict | None:
    """token -> 用户 dict（id/phone/nickname/is_admin）；无效/过期返回 None。"""
    if not token:
        return None
    row = db.get_session_user(token)
    if not row:
        return None
    if row["expires_at"] < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
        return None
    uid = row["user_id"]
    return {"id": uid, "phone": row["phone"], "nickname": row["nickname"],
            "is_admin": db.is_admin(uid)}


def destroy_session(token: str) -> None:
    db.delete_session(token)
