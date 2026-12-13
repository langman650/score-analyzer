"""WorkBuddy · 成绩分析 配置。

一条规矩：**每个可配项的环境变量名、类型、默认值、说明、示例值，只在下面 SPECS 里登记一次。**
`deploy/env.example` 由本文件生成（`python config.py env-example --write`），不许手改；
启动日志由 `print_effective()` 从这里反射「实际生效值 + 来源」。加一个配置项只动 SPECS，
模板、类型转换、日志、校验四处自动跟上，不会再出现「代码加了变量、模板忘了」的漂移。

三类东西处理方式不同：

  A 机密 / 环境相关（密钥、路径、端口）
      必须写 .env，代码里不留真值。用内置默认跑起来＝把配置写死在代码里，启动会告警。

  B 可调业务参数（模型名、后端、超时、开关）
      写 .env，且启动必须能说清「实际生效值 + 来源」。仍在用内置默认时告警——
      换供应商忘了改模型名这种错，不该等到接口 400 才被发现。

  C 结构性常量（复习间隔、密码规则、验证码 TTL/限频）
      留在代码里。它们是产品规则与算法，外置只会多一个能被改坏的入口，
      而且改错了没有任何测试拦得住。

历史上说的「硬编码」指的就是 B 类：默认值直接写死成某个厂商的模型名，
于是代码事实上绑定了通义——这不是 os.environ.get 的问题，是默认值的问题。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    """极简 .env 加载（stdlib，不引第三方）。不覆盖已存在的环境变量。
    生产环境把敏感项放项目根 .env（chmod 600），代码里不写死任何密钥。"""
    p = BASE / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_dotenv()


# ============================ 配置表 ============================

@dataclass(frozen=True)
class Spec:
    key: str                       # 环境变量名（唯一身份证）
    default: object = ""           # 内置默认；留空表示「必须由 .env 给」
    kind: str = "str"              # str / int / float / bool / path
    group: str = "服务"            # env.example 的分组
    note: str = ""                 # 写进 env.example 的注释（可多行）
    example: object | None = None  # env.example 里展示的值；None 用 default
    secret: bool = False           # 日志只显示「已配置/空」，不出真值
    follows: str | None = None     # 默认值跟随另一个 key 的生效值
    required_with: tuple[str, str] | None = None  # (另一个 key, 期望值)：满足则本项不可为空
    warn_if_default_with: tuple[str, str] | None = None  # 满足条件却仍用内置默认 → 告警


# 顺序即 env.example 的顺序
SPECS: list[Spec] = [
    # ---- 数据 ----
    Spec("SCORE_DB_PATH", default=BASE / "scores.db", kind="path", group="数据",
         example="<部署目录>/data/<数据文件名>",
         note="SQLite 库文件。线上放独立目录，别放项目根（重装不丢数据）。"),
    Spec("SCORE_UPLOAD_DIR", default=BASE / "uploads", kind="path", group="数据",
         example="<部署目录>/data/<上传目录名>",
         note="上传图片落盘目录。和库同盘，备份时一起备份。"),
    Spec("SCORE_SUGGEST_FILE", default=BASE / "data" / "suggests.log", kind="path", group="数据",
         example="<部署目录>/data/suggests.log",
         note="用户建议/意见日志，一行一条 JSON，追加写。"),

    # ---- 部署开关 ----
    Spec("SCORE_REGISTER_ENABLED", default=True, kind="bool", group="部署开关", example=True,
         note="自助注册：true=登录页显示注册入口，家长用手机号+验证码自助注册；\n"
              "线上也可以关掉，由管理员用 admin_create_user.py 预置账号。"),
    Spec("SCORE_SMS_MODE", default="none", group="部署开关", example="aliyun",
         required_with=None,
         note="短信模式：aliyun=真实发短信（号码认证服务）/ none=自用回显验证码 / disabled=关闭。\n"
              "none 下任何人都能拿到任意手机号的验证码，只能本机自测，公网部署必须是 aliyun。\n"
              "找回密码统一走短信验证码；历史上的全局重置口令已停用（安全问题）。"),

    # ---- 阿里云短信认证 ----
    Spec("ALIYUN_SMS_ACCESS_KEY_ID", default="", group="短信", secret=True,
         required_with=("SCORE_SMS_MODE", "aliyun"),
         note="SCORE_SMS_MODE=aliyun 时必填。阿里云「短信认证」（号码认证服务 PNVS）：\n"
              "个人实名可用，免企业资质、免自申请签名模板。控制台：\n"
              "https://dypns.console.aliyun.com/functions  打开「短信认证」开关。\n"
              "RAM 子账号需授权 AliyunDypnsFullAccess 策略。"),
    Spec("ALIYUN_SMS_ACCESS_KEY_SECRET", default="", group="短信", secret=True,
         required_with=("SCORE_SMS_MODE", "aliyun")),
    Spec("ALIYUN_SMS_SIGN_NAME", default="", group="短信", example="你的短信签名名称",
         required_with=("SCORE_SMS_MODE", "aliyun"),
         note="用控制台「赠送签名配置」里选定的系统资源，不用自己申请。"),
    Spec("ALIYUN_SMS_TEMPLATE_CODE", default="", group="短信", example="100001",
         required_with=("SCORE_SMS_MODE", "aliyun"),
         note="用控制台「赠送模板配置」里的模板 Code（登录/注册模板通常是 100001，变量 code/min）。"),

    # ---- 识别后端 ----
    Spec("SCORE_VISION_BACKEND", default="ollama", group="识别后端", example="api",
         note="二选一：api=云端 OpenAI 兼容接口（线上）；ollama=本机 Ollama（本地开发）。\n"
              "7B 视觉模型约 6G 内存，4G 小机器跑不动。"),

    # ---- 云端 API ----
    Spec("VISION_API_BASE", default="", group="云端 API", example="",
         required_with=("SCORE_VISION_BACKEND", "api"),
         note="SCORE_VISION_BACKEND=api 时必填。OpenAI 兼容风格的基础地址（含 /v1）。\n"
              "未配置时 /api/meta 返回 vision_ready=false，识别接口 503 + 明确提示，不会静默失败。\n"
              "常见端点：\n"
              "  阿里云百炼 https://dashscope.aliyuncs.com/compatible-mode/v1\n"
              "  腾讯云混元 https://api.hunyuan.cloud.tencent.com/v1\n"
              "  自建 vLLM  http://<内网IP>:8000/v1"),
    Spec("VISION_API_KEY", default="", group="云端 API", secret=True,
         required_with=("SCORE_VISION_BACKEND", "api")),
    Spec("VISION_API_MODEL", default="qwen-vl-max", group="云端 API", example="qwen-vl-max",
         warn_if_default_with=("SCORE_VISION_BACKEND", "api"),
         note="⚠ 必须显式写。内置默认是通义的 qwen-vl-max；换混元/自建服务却忘了改这一项，\n"
              "会把通义的模型名发给对方接口，直接 400，而报错里不会说「模型名错了」。\n"
              "混元填 hunyuan-vision，百炼填 qwen-vl-max / qwen2.5-vl-7b-instruct。"),
    Spec("SCORE_VISION_TIMEOUT", default=180, kind="int", group="云端 API", example=180,
         note="单张图识别的等待上限（秒）。一次要认整页卷子，给足。"),
    Spec("SCORE_TEXT_MODEL_API", default="qwen-plus", group="云端 API", example="qwen-plus",
         note="文本模型（V2 补写解题过程/解法），只在 api 后端下生效。\n"
              "要换更便宜/更快的文本模型改这一项即可，不用动代码。"),

    # ---- 本机 Ollama ----
    Spec("OLLAMA_URL", default="http://127.0.0.1:11434", group="本机 Ollama",
         note="SCORE_VISION_BACKEND=ollama 时生效。模型目录用系统环境变量 OLLAMA_MODELS 控制，不在这里。"),
    Spec("OLLAMA_VISION_MODEL", default="qwen2.5-vl-7b", group="本机 Ollama"),
    Spec("OLLAMA_TEXT_MODEL", default="", group="本机 Ollama", follows="OLLAMA_VISION_MODEL",
         note="纯文本任务单独指定；留空则复用视觉模型（qwen2.5-vl 也能答纯文本）。"),

    # ---- 服务 ----
    Spec("SCORE_HOST", default="127.0.0.1", group="服务",
         note="只绑本机，对外由 Nginx 反代。别改成 0.0.0.0。"),
    Spec("SCORE_PORT", default=8765, kind="int", group="服务", example=8766,
         note="线上端口由 systemd/Nginx 对齐，改这里要同步改 nginx 反代地址。"),
]

GROUP_ORDER = ["数据", "部署开关", "短信", "识别后端", "云端 API", "本机 Ollama", "服务"]


# ============================ 解析与生效值 ============================

_BOOL_TRUE = ("1", "true", "yes", "on", "y", "t")


def _cast(kind: str, raw: str):
    if kind == "bool":
        return raw.strip().lower() in _BOOL_TRUE
    if kind == "int":
        return int(raw.strip())
    if kind == "float":
        return float(raw.strip())
    if kind == "path":
        return Path(raw.strip()).expanduser()
    return raw.strip()


def _resolve() -> tuple[dict, dict, list[str]]:
    """返回 (生效值, 来源, 类型转换报错)。来源只有三种：env / 默认 / 默认(env 非法)。"""
    values: dict = {}
    source: dict = {}
    problems: list[str] = []
    for s in SPECS:
        raw = os.environ.get(s.key)
        # 空值等于没配：int/float 遇到空串会炸，str 空串也没有意义
        if raw is None or raw.strip() == "":
            if s.follows:
                values[s.key] = values.get(s.follows) or s.default
            else:
                values[s.key] = s.default
            source[s.key] = "默认"
            continue
        try:
            values[s.key] = _cast(s.kind, raw)
            source[s.key] = "env"
        except (TypeError, ValueError):
            values[s.key] = s.default
            source[s.key] = "默认(env 非法)"
            problems.append(f"{s.key}={raw!r} 类型不对（应为 {s.kind}），已回退内置默认")
    return values, source, problems


_V, _SOURCE, _PROBLEMS = _resolve()


# ---- 对外名字：沿用历史名，调用方一律 config.XXX，现成代码一行不用改 ----
DB_PATH = _V["SCORE_DB_PATH"]
UPLOAD_DIR = _V["SCORE_UPLOAD_DIR"]
SUGGEST_FILE = _V["SCORE_SUGGEST_FILE"]

REGISTER_ENABLED = _V["SCORE_REGISTER_ENABLED"]
SMS_MODE = str(_V["SCORE_SMS_MODE"]).strip().lower()

ALIYUN_SMS_ACCESS_KEY_ID = _V["ALIYUN_SMS_ACCESS_KEY_ID"]
ALIYUN_SMS_ACCESS_KEY_SECRET = _V["ALIYUN_SMS_ACCESS_KEY_SECRET"]
ALIYUN_SMS_SIGN_NAME = _V["ALIYUN_SMS_SIGN_NAME"]
ALIYUN_SMS_TEMPLATE_CODE = _V["ALIYUN_SMS_TEMPLATE_CODE"]

VISION_BACKEND = str(_V["SCORE_VISION_BACKEND"]).strip().lower()
VISION_API_BASE = str(_V["VISION_API_BASE"]).strip().rstrip("/")
VISION_API_KEY = _V["VISION_API_KEY"]
VISION_API_MODEL = _V["VISION_API_MODEL"]
VISION_TIMEOUT = _V["SCORE_VISION_TIMEOUT"]
TEXT_MODEL_API = _V["SCORE_TEXT_MODEL_API"]

OLLAMA_URL = _V["OLLAMA_URL"]
OLLAMA_VISION_MODEL = _V["OLLAMA_VISION_MODEL"]
OLLAMA_TEXT_MODEL = _V["OLLAMA_TEXT_MODEL"] or OLLAMA_VISION_MODEL

HOST = _V["SCORE_HOST"]
PORT = _V["SCORE_PORT"]


# ============================ C 类：留在代码里的产品规则 ============================
# 这些不是"环境"，是产品行为。改它们等于改产品定义，该走代码评审 + 测试，不该走 .env。

# ---- 用户 / 会话 ----
TOKEN_EXPIRE_DAYS = 7                   # 登录 token 有效期（天）
LOGIN_MAX_FAILS = 5                     # 同手机号连错 N 次锁 M 分钟（成功登录清零）
LOGIN_LOCK_MINUTES = 15

# ---- 历史遗留：全局重置口令已停用 ----
# 「知道口令+手机号即可改他人密码」是安全问题，已改为短信验证码。保留空值仅为兼容老部署脚本。
RESET_TOKEN = ""
RESET_TOKEN_HINT = ""

# ---- 密码复杂度（前后端都验，后端不能省）----
PASSWORD_MIN_LEN = 8
PASSWORD_HINT = "密码至少 8 位，需包含字母和数字"

# ---- 短信验证码策略 ----
SMS_CODE_LEN = 6
SMS_CODE_TTL_SECONDS = 300              # 5 分钟有效
SMS_CODE_MAX_FAILS = 5                  # 输错 5 次作废
SMS_SEND_INTERVAL_SECONDS = 60          # 同号 60 秒 1 条
SMS_DAILY_LIMIT = 5                     # 同号一天 5 条

# ---- 错题重练：简化艾宾浩斯复习间隔（天）----
# 每道错题一个「记忆盒」box，做对进下一盒、做错退回 0 盒；box 越靠后间隔越长。
REVIEW_INTERVALS = (1, 2, 4, 7, 15, 30)
REVIEW_MAX_BOX = len(REVIEW_INTERVALS) - 1

# ---- 警戒线阈值（页面可改，DB 里的值优先于这里）----
RED_LINE_SCORE_RATE = 50.0              # 得分率 < 50% 触发红色警戒线（%）
RED_LINE_RANK = 50                      # 名次跌出前 N 名触发红色警戒线

# ---- 数据连续性：环比跳变检测（红线是绝对阈值，这里管「和历史趋势对不上」）----
# 只跟上一场**不同日期**的考试比，同日多场不判跳变（避免同一天两条记录互相误报）。
CURVE_JUMP_SCORE_RATE = 20.0            # 得分率环比变化 ≥ 20 个百分点 → 标「异常跳变」
CURVE_JUMP_RANK = 30                    # 名次环比变化 ≥ 30 名 → 标「异常跳变」

# ---- 写入侧防抖 ----
EXTRACT_MIN_INTERVAL_SECONDS = 3        # 同用户识别请求最小间隔（防连点、防重复上传）
IDEMPOTENT_TTL_SECONDS = 120            # 保存接口幂等窗口（同 request_id 窗口内只写一次）
MATCH_LOW_CONFIDENCE = 70               # 答题卡匹配置信度低于此值视为「需人工核对」

# ---- 错因置信度（与上面的答题卡匹配置信度 MATCH_LOW_CONFIDENCE 是两回事，别混）----
# 模型对「error_type 分类」的把握：低于此值前端标「待人工确认」，只做展示标记，
# 不改 error_type 的值，避免污染错因统计。
ERROR_CONFIDENCE_THRESHOLD = 60         # 错因分类置信度低于此值 → 标「待人工确认」


# ============================ 校验 / 自检 ============================

def vision_ready() -> tuple[bool, str]:
    """返回 (是否可用, 不可用时的明确提示)。未配置密钥时绝不静默失败。"""
    if VISION_BACKEND == "api":
        miss = [k for k, v in (("VISION_API_BASE", VISION_API_BASE),
                               ("VISION_API_KEY", VISION_API_KEY),
                               ("VISION_API_MODEL", VISION_API_MODEL)) if not v]
        if miss:
            return False, ("云端视觉 API 未配置：请在项目根 .env 设置 "
                           + "、".join(miss) + " 后重启服务")
        return True, ""
    if VISION_BACKEND == "ollama":
        return True, ""
    return False, f"未知的视觉后端：{VISION_BACKEND}"


def _shown(spec: Spec, value) -> str:
    if spec.secret and value:
        return "***已配置***"
    return str(value) if value not in ("", None) else "(空)"


def describe_effective() -> list[tuple[str, str, str]]:
    """[(环境变量名, 显示值, 来源)]。密钥只显示「已配置/空」。"""
    return [(s.key, _shown(s, _V[s.key]), _SOURCE[s.key]) for s in SPECS]


def config_warnings() -> list[str]:
    """启动前该喊出来的问题。空列表＝没意见。"""
    warns = list(_PROBLEMS)

    for s in SPECS:
        if s.required_with:
            dep, expect = s.required_with
            if str(_V.get(dep, "")).lower() == expect and not _V.get(s.key):
                warns.append(f"{s.key} 为空：{dep}={expect} 时它是必填项")
        if s.warn_if_default_with:
            dep, expect = s.warn_if_default_with
            if str(_V.get(dep, "")).lower() == expect and _SOURCE.get(s.key) == "默认":
                warns.append(f"{s.key} 未在 .env 显式配置，正沿用内置默认「{_V[s.key]}」；"
                             "若接的不是内置默认对应的服务，必须显式改成对方的值，否则调用会 400")

    if VISION_BACKEND == "ollama" and _SOURCE.get("OLLAMA_VISION_MODEL") == "默认":
        warns.append(f"OLLAMA_VISION_MODEL 用的是内置默认「{OLLAMA_VISION_MODEL}」，"
                     "换机器或换模型时请显式配置")
    elif VISION_BACKEND not in ("api", "ollama"):
        warns.append(f"未知的视觉后端 SCORE_VISION_BACKEND={VISION_BACKEND}（只认 api / ollama）")

    if SMS_MODE == "none":
        warns.append("SCORE_SMS_MODE=none：验证码直接回显，只能本机自测，公网部署必须改 aliyun")
    elif SMS_MODE not in ("aliyun", "disabled"):
        warns.append(f"未知的短信模式 SCORE_SMS_MODE={SMS_MODE}（只认 aliyun / none / disabled）")

    if not (BASE / ".env").exists():
        warns.append("项目根没有 .env：环境变量若靠 systemd/启动脚本注入可忽略；"
                     "否则现在全靠内置默认在跑，等于把配置写死在代码里")
    return warns


def print_effective(stream=None) -> None:
    """启动时调用：逐项打印生效值与来源。不抛异常、不阻塞启动。"""
    out = stream or sys.stderr
    print("[config] 生效配置（来源为「默认」的项，等于写死在代码里）：", file=out)
    for k, v, src in describe_effective():
        print(f"[config]   {k:28s} = {v:40s} [{src}]", file=out)
    for w in config_warnings():
        print(f"[config] ⚠ {w}", file=out)


# ============================ env.example 生成 ============================

_HEADER = """\
# WorkBuddy · 成绩分析 —— 环境变量模板
#
# ⚠ 本文件由 `python config.py env-example --write` 从 config.py 的 SPECS 生成，别手改：
#   手工编辑下次生成会被覆盖，两边又不一致了。要加/改配置项，改 SPECS 再重新生成。
#
# 复制到项目根 .env（chmod 600）后生效。没在这里出现的 key，代码会用它内置的默认值，
# 启动日志会标「默认」——想让某项真正可调，就得在 .env 里给它值。
#
# 命名说明（历史遗留，别硬改）：带 SCORE_ 前缀的是本项目独有开关/路径/端口；
# VISION_API_* / OLLAMA_* 不带前缀，是当年按「通用视觉后端」起的名，文本模型也复用同一组。
"""


def env_example() -> str:
    lines = [_HEADER]
    for group in GROUP_ORDER:
        specs = [s for s in SPECS if s.group == group]
        if not specs:
            continue
        lines.append(f"\n# ---- {group} ----")
        for s in specs:
            for note_line in s.note.splitlines():
                lines.append(f"# {note_line}" if note_line else "#")
            value = s.example if s.example is not None else s.default
            if value is None:
                value = ""
            if isinstance(value, bool):
                value = "true" if value else "false"
            if s.secret and s.example is None:
                value = ""
            lines.append(f"{s.key}={value}")
    return "\n".join(lines) + "\n"


def _main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "check"
    target = BASE / "deploy" / "env.example"
    if cmd == "env-example":
        text = env_example()
        if "--write" in argv:
            target.write_text(text, encoding="utf-8", newline="\n")
            print(f"已生成 {target}（{len(text.splitlines())} 行）")
        else:
            sys.stdout.write(text)
        return 0
    if cmd == "check-env-example":
        actual = target.read_text(encoding="utf-8") if target.exists() else ""
        if actual.replace("\r\n", "\n") == env_example():
            print(f"OK：{target} 与 config.py 的 SPECS 一致")
            return 0
        print(f"不一致：{target} 已漂移，请运行 python config.py env-example --write",
              file=sys.stderr)
        return 1
    print_effective(stream=sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
