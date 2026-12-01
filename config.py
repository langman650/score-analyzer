"""成绩分析工具配置。本地开发 / 云端部署共用，敏感项一律走环境变量或项目根 .env。"""
import os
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


def _flag(key: str, default: str) -> bool:
    return os.environ.get(key, default).strip().lower() in ("1", "true", "yes", "on")


# ---- 数据存储（环境变量可换库，供验收脚本用临时库 / 线上放独立目录）----
DB_PATH = Path(os.environ.get("SCORE_DB_PATH", str(BASE / "scores.db")))
UPLOAD_DIR = Path(os.environ.get("SCORE_UPLOAD_DIR", str(BASE / "uploads")))
# 用户意见/建议收集：追加写入的日志文件（一行一条 JSON）
SUGGEST_FILE = Path(os.environ.get("SCORE_SUGGEST_FILE", str(BASE / "data" / "suggests.log")))

# ---- 用户 / 会话 ----
TOKEN_EXPIRE_DAYS = 7                   # 登录 token 有效期（天）
# 登录暴力破解防护：同手机号连续输错 N 次，锁定 M 分钟（成功登录清零）
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_MINUTES = 15

# ---- 部署开关 ----
# 线上关自助注册：由管理员用 admin_create_user.py 预置家长账号，前端隐藏注册入口。
REGISTER_ENABLED = _flag("SCORE_REGISTER_ENABLED", "true")
# 找回密码已统一为短信验证码（手机号收码，一人一码、用完即焚）。
# 历史上的全局重置口令有「知道口令+手机号即可改他人密码」的安全问题，已停用；
# 保留这两个环境变量仅为兼容老部署脚本，代码不再读取，留空即可。
RESET_TOKEN = ""
RESET_TOKEN_HINT = ""

# ---- 密码复杂度（前后端都验，后端不能省）----
# 只两条：长度>=8 + 必须同时含字母和数字。明确不做特殊符号/90天改密/历史密码限制。
PASSWORD_MIN_LEN = 8
PASSWORD_HINT = "密码至少 8 位，需包含字母和数字"

# ---- 短信验证码（注册/找回密码通用）----
# none=自用(码直接返回，不真发) / disabled=关闭 / aliyun=阿里云短信
SMS_MODE = os.environ.get("SCORE_SMS_MODE", "none")
SMS_CODE_LEN = 6
SMS_CODE_TTL_SECONDS = 300              # 5 分钟有效
SMS_CODE_MAX_FAILS = 5                  # 输错 5 次作废
SMS_SEND_INTERVAL_SECONDS = 60          # 同号 60 秒 1 条
SMS_DAILY_LIMIT = 5                     # 同号一天 5 条

# ---- 阿里云「短信认证」服务（号码认证 PNVS 子服务，SMS_MODE=aliyun 时生效）----
# 个人实名账号用不了普通短信服务的签名（需企业资质实名报备），要开通的是「短信认证」：
#   https://dypns.console.aliyun.com/functions  → 打开「短信认证」开关
# 签名和模板用控制台「赠送签名配置 / 赠送模板配置」里选定的系统资源，不用自己申请。
# 创建 AccessKey（右上角头像 → AccessKey 管理）。这些参数放项目根 .env，不进代码库。
ALIYUN_SMS_ACCESS_KEY_ID = os.environ.get("ALIYUN_SMS_ACCESS_KEY_ID", "")
ALIYUN_SMS_ACCESS_KEY_SECRET = os.environ.get("ALIYUN_SMS_ACCESS_KEY_SECRET", "")
ALIYUN_SMS_SIGN_NAME = os.environ.get("ALIYUN_SMS_SIGN_NAME", "")        # 系统赠送签名名称
ALIYUN_SMS_TEMPLATE_CODE = os.environ.get("ALIYUN_SMS_TEMPLATE_CODE", "")  # 系统赠送模板 Code

# ---- 视觉识别后端 ----
# api    = 通用 OpenAI 兼容云端视觉 API（线上用）：VISION_API_BASE / VISION_API_KEY / VISION_MODEL
# ollama = 本机 Ollama 视觉模型（本地开发用，7B 需 ~6G 内存，4G 小服务器跑不动）
VISION_BACKEND = os.environ.get("SCORE_VISION_BACKEND", "ollama").strip().lower()
VISION_API_BASE = os.environ.get("VISION_API_BASE", "").rstrip("/")
VISION_API_KEY = os.environ.get("VISION_API_KEY", "")
VISION_API_MODEL = os.environ.get("VISION_API_MODEL", "qwen-vl-max")
VISION_TIMEOUT = int(os.environ.get("SCORE_VISION_TIMEOUT", "180"))

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_VISION_MODEL = os.environ.get("OLLAMA_VISION_MODEL", "qwen2.5-vl-7b")

# ---- 文本模型（V2：AI 补写解题过程 / 解法，用题目文字生成，不需要图片）----
# 复用视觉后端的 API 配置：线上走同一套云端 OpenAI 兼容接口 + 文本模型；
# 本地走本机 Ollama。Ollama 默认复用视觉模型（qwen2.5-vl 也能答纯文本问题），
# 若本机另有纯文本模型可设 OLLAMA_TEXT_MODEL 覆盖。
TEXT_MODEL_API = os.environ.get("SCORE_TEXT_MODEL_API", "qwen-plus")
OLLAMA_TEXT_MODEL = os.environ.get("OLLAMA_TEXT_MODEL", OLLAMA_VISION_MODEL)


def vision_ready() -> tuple[bool, str]:
    """返回 (是否可用, 不可用时的明确提示)。未配置密钥时绝不静默失败。"""
    if VISION_BACKEND == "api":
        if not VISION_API_BASE or not VISION_API_KEY:
            return False, ("云端视觉 API 未配置：请在项目根 .env 设置 VISION_API_BASE、"
                           "VISION_API_KEY、VISION_API_MODEL 后重启服务")
        return True, ""
    if VISION_BACKEND == "ollama":
        return True, ""
    return False, f"未知的视觉后端：{VISION_BACKEND}"


# ---- 错题重练：简化艾宾浩斯复习间隔（天）----
# 每道错题一个「记忆盒」box，做对进下一盒、做错退回 0 盒。
# REVIEW_INTERVALS[box] = 下次复习要等多少天；box 越靠后间隔越长（间隔加倍，7 天后 +3/4 天封顶）。
REVIEW_INTERVALS = (1, 2, 4, 7, 15, 30)   # box 0~5 对应的复习间隔（天）
REVIEW_MAX_BOX = len(REVIEW_INTERVALS) - 1  # 最高盒 = 掌握（间隔 30 天）

# ---- 警戒线阈值（可在此调整，也会持久化到 DB 供页面改）----
RED_LINE_SCORE_RATE = 50.0              # 得分率 < 50% 触发红色警戒线（%）
RED_LINE_RANK = 50                      # 名次跌出前 N 名触发红色警戒线（名次越大越差）

# ---- 服务 ----
HOST = os.environ.get("SCORE_HOST", "127.0.0.1")   # 线上由 Nginx 反代，只绑本机
PORT = int(os.environ.get("SCORE_PORT", "8765"))
