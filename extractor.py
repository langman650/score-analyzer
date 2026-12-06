"""多模态提取：拍成绩表/试卷照片 → 视觉模型 → 结构化 JSON。

只做「提取」，不做「入库」。提取结果原样返回，由上层/前端走「确认/修改」页，
用户确认后才落库——识别错误不会直接变成有效数据。

两种后端（config.VISION_BACKEND 切换）：
  api    = 通用 OpenAI 兼容云端视觉 API（线上）：VISION_API_BASE / KEY / MODEL
  ollama = 本机 Ollama 视觉模型（本地开发）：OLLAMA_URL + OLLAMA_VISION_MODEL
未配置密钥时直接抛明确错误，绝不静默失败。

两类提取：
  extract_scores(图片)     -> 成绩表：考试名、科目、分数、满分、名次、排名口径
  extract_mistakes(图片)   -> 试卷：题号、题目原文、学生答案、错因归类、知识点

返回统一结构：{"ok": bool, "items": [...], "raw": "<模型原始文本>", "error": str}
"""
import base64
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import config


_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "bmp": "image/bmp",
}


# 发给视觉模型前的图片压缩参数。手机原照常见 3060×4080 / 4MB+，整张传给模型
# 既慢又贵（vision token 按像素算），还容易撞 120s 超时。压到长边 1600 后：
#   - 像素从 1200 万降到约 200 万，模型处理快 5~6 倍；
#   - bbox 是 0~1000 归一化坐标，缩放不影响；裁剪原题图仍用未压缩的原图路径。
# 注意：这一步只压缩「发给模型的副本」，磁盘上的原图不动，抠图用原图保证清晰。
VISION_MAX_SIDE = 1600
VISION_JPEG_QUALITY = 85


def _encode_image(path: str) -> tuple[str, str]:
    """读图片文件，返回 (纯 base64, mime)。大图先压到长边 VISION_MAX_SIDE 再编码，
    显著加快视觉模型响应、降低超时概率。Pillow 缺失/压缩失败时降级用原图。
    Ollama 要纯 base64；云端 OpenAI 兼容接口要 data URL，由调用方拼。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"图片不存在：{p}")
    mime = _MIME.get(p.suffix.lower().lstrip("."), "image/jpeg")
    raw = p.read_bytes()
    try:
        from io import BytesIO
        from PIL import Image, ImageOps
        with Image.open(BytesIO(raw)) as im:
            im = ImageOps.exif_transpose(im)  # 纠正手机拍照的旋转
            w, h = im.size
            if max(w, h) > VISION_MAX_SIDE:
                scale = VISION_MAX_SIDE / max(w, h)
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            if im.mode != "RGB":
                im = im.convert("RGB")
            buf = BytesIO()
            im.save(buf, "JPEG", quality=VISION_JPEG_QUALITY, optimize=True)
            raw = buf.getvalue()
            mime = "image/jpeg"
    except Exception as exc:  # noqa: BLE001 — Pillow 缺失/图损坏时降级用原图，不阻断识别
        print(f"[图片压缩] 降级用原图 {p.name}: {exc}", flush=True)
    return base64.b64encode(raw).decode("ascii"), mime


def _image_size(path: str) -> tuple[int, int] | None:
    """只读文件头拿宽高，不依赖 Pillow（线上 venv 没装）。

    支持 PNG / JPEG / GIF / WEBP；认不出就返回 None（调用方跳过尺寸校验，
    绝不因为读不出尺寸就拒绝识别）。
    """
    try:
        p = Path(path)
        head = p.open("rb").read(2 * 1024 * 1024)   # SOF/IHDR 都在前 2MB 内
    except Exception:
        return None
    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
            return (int.from_bytes(head[16:20], "big"),
                    int.from_bytes(head[20:24], "big"))
        if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
            return (int.from_bytes(head[6:8], "little"),
                    int.from_bytes(head[8:10], "little"))
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            chunk = head[12:16]
            if chunk == b"VP8X" and len(head) >= 30:
                return (int.from_bytes(head[24:27], "little") + 1,
                        int.from_bytes(head[27:30], "little") + 1)
            if chunk == b"VP8L" and len(head) >= 25:
                b = int.from_bytes(head[21:25], "little")
                return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
            if chunk == b"VP8 " and len(head) >= 30 and head[23:26] == b"\x9d\x01\x2a":
                return (int.from_bytes(head[26:28], "little") & 0x3FFF,
                        int.from_bytes(head[28:30], "little") & 0x3FFF)
            return None
        if head[:2] == b"\xff\xd8":                  # JPEG：扫到 SOFn 段
            i, n = 2, len(head)
            while i + 9 < n:
                if head[i] != 0xFF:
                    i += 1
                    continue
                m = head[i + 1]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                    i += 2
                    continue
                seg_len = int.from_bytes(head[i + 2:i + 4], "big")
                if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                         0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return (int.from_bytes(head[i + 7:i + 9], "big"),
                            int.from_bytes(head[i + 5:i + 7], "big"))
                if seg_len < 2:
                    return None
                i += 2 + seg_len
    except Exception:
        return None
    return None


def _shape_hint(size: tuple[int, int] | None, what: str = "试卷",
                tip: str = "题目和手写答案都要在画面里") -> str | None:
    """明显不是「一整页照片」时给出人话原因，省一次 API 调用也让用户知道错在哪。

    只拦两种极端：尺寸过小；以及细长横条（网页截图/只截到一行）。
    正常照片（横拍、竖拍、方图）一律放行，宽高比阈值留得很宽。
    """
    if not size:
        return None
    w, h = size
    if not w or not h:
        return None
    tag = f"{w}×{h}"
    if max(w, h) < 400 or min(w, h) < 150:
        return f"这张图只有 {tag}，太小了、看不清字。请上传原图，或把画面拍满再试。"
    if h < w * 0.3:
        return (f"这张图是 {tag} 的窄条（高不到宽的三分之一），看起来是网页/表格截图，"
                f"不是{what}。请重新拍一张完整的{what}，{tip}。")
    return None


def _friendly_err(e: Exception) -> str:
    """把底层网络/超时错误翻译成家长看得懂的中文，而不是甩英文堆栈。"""
    msg = str(e)
    low = msg.lower()
    if "timed out" in low or "timeout" in low:
        return "识别超时（视觉服务响应太慢，可能网络不稳或服务繁忙），请稍后重试"
    if "connection" in low or "refused" in low or "resolve" in low or "name or service" in low:
        return "无法连接视觉服务，请检查服务器网络后重试"
    if "unauthorized" in low or "401" in msg:
        return "视觉服务密钥无效或已过期，请联系管理员"
    if "http" in low and any(c in msg for c in ("403", "404", "429", "500", "502", "503")):
        return f"视觉服务异常（{msg[:120]}）"
    return str(e)


def _call_vision_with_retry(prompt: str, img: str, mime: str, retries: int = 1):
    """调用视觉模型并解析 JSON；首次解析失败时，用修复指令重试一次。

    视觉模型对同一张图输出不稳定（有时严格 JSON、有时带瑕疵或纯文本），
    这里做一次「修复重试」，显著降低「无法解析」的偶发失败。
    返回 (parsed_or_None, raw_text)。raw_text 始终是最后一次的原始输出。
    """
    raw = _call_vision(prompt, img, mime)
    parsed = _parse_json_fence(raw)
    if parsed is not None or retries <= 0:
        return parsed, raw
    # 重试：明确要求把上一次输出改写成严格 JSON。同时给更大的 max_tokens，
    # 防止上一轮真因「输出太长被截断」而 JSON 不完整。
    fix_prompt = (prompt + "\n\n你上一次的输出不是合法 JSON，无法解析。"
                  "请只输出一个合法 JSON：字符串内绝对不要换行（需要分步就用分号隔开）、"
                  "不要尾逗号、用英文双引号做字符串边界，"
                  "不要任何解释、不要代码块标记、不要引号外的文字。"
                  "如果内容太长，宁可先列前几道题、保证 JSON 完整闭合，也不要写一半被截断。")
    try:
        raw = _call_vision(fix_prompt, img, mime, max_tokens=12000)
    except Exception:
        return None, raw
    return _parse_json_fence(raw), raw


def _call_api(prompt: str, image_b64: str, mime: str, max_tokens: int = 12000) -> str:
    """通用 OpenAI 兼容 /chat/completions 视觉请求。覆盖阿里云百炼、腾讯云混元、
    以及绝大多数第三方 OpenAI 兼容端点。用 stdlib urllib，不引额外依赖。"""
    ok, msg = config.vision_ready()
    if not ok:
        raise RuntimeError(msg)
    payload = {
        "model": config.VISION_API_MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {
                    "url": f"data:{mime};base64,{image_b64}"}},
                {"type": "text", "text": prompt},
            ],
        }],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        f"{config.VISION_API_BASE}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {config.VISION_API_KEY}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(_friendly_err(RuntimeError(f"HTTP {e.code}：{body}"))) from e
    except Exception as e:  # URLError（超时/断连）等
        raise RuntimeError(_friendly_err(e)) from e
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"视觉 API 响应格式异常：{str(data)[:300]}") from e


def _call_ollama(prompt: str, image_b64: str, max_tokens: int = 12000) -> str:
    """本机 Ollama /api/generate（images 要纯 base64，不带 data URL 前缀）。"""
    payload = {
        "model": config.OLLAMA_VISION_MODEL,
        "prompt": prompt,
        "images": [image_b64],
        "stream": False,
        "options": {"temperature": 0, "num_predict": max_tokens},
    }
    req = urllib.request.Request(
        f"{config.OLLAMA_URL}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("response", "")


def _call_vision(prompt: str, image_b64: str, mime: str, max_tokens: int = 12000) -> str:
    """按配置的后端调用视觉模型，返回模型输出文本。失败抛异常，由上层兜底。

    max_tokens 默认 12000：一张试卷可识别出 10 道题，每题带题目原文+作答+解题过程，
    实测输出近 8000 字（6144 会被 finish=length 截断导致解析失败）。
    max_tokens 只是上限，不实际消耗就不多花钱。
    即便真截断，_parse_json_fence 的 _repair_json 也会补全括号，救回前面完整的题目。
    """
    if config.VISION_BACKEND == "api":
        return _call_api(prompt, image_b64, mime, max_tokens)
    if config.VISION_BACKEND == "ollama":
        return _call_ollama(prompt, image_b64, max_tokens)
    raise RuntimeError(f"未知的视觉后端：{config.VISION_BACKEND}")


def _call_vision_two_images(prompt: str, img1_b64: str, mime1: str,
                            img2_b64: str, mime2: str, max_tokens: int = 4096) -> str:
    """两张图一起发给视觉模型（同卷校验用：试卷图 + 答题卡图）。

    Ollama 的 /api/generate 支持 images 传多张；云端 OpenAI 兼容接口在 content 里
    放两个 image_url 块。返回模型输出文本，失败抛异常。
    """
    if config.VISION_BACKEND == "api":
        ok, msg = config.vision_ready()
        if not ok:
            raise RuntimeError(msg)
        payload = {
            "model": config.VISION_API_MODEL,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {
                        "url": f"data:{mime1};base64,{img1_b64}"}},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{mime2};base64,{img2_b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        req = urllib.request.Request(
            f"{config.VISION_API_BASE}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {config.VISION_API_KEY}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(_friendly_err(RuntimeError(f"HTTP {e.code}：{body}"))) from e
        except Exception as e:
            raise RuntimeError(_friendly_err(e)) from e
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"视觉 API 响应格式异常：{str(data)[:300]}") from e

    if config.VISION_BACKEND == "ollama":
        payload = {
            "model": config.OLLAMA_VISION_MODEL,
            "prompt": prompt,
            "images": [img1_b64, img2_b64],
            "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
        req = urllib.request.Request(
            f"{config.OLLAMA_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("response", "")

    raise RuntimeError(f"未知的视觉后端：{config.VISION_BACKEND}")


# ---------------------------------------------------------------- 文本模型（V2 解题）

SOLVE_PROMPT_TMPL = """你是一位耐心的辅导老师。下面是学生的一道错题，请给出【正确答案】和【解题过程】。

【题目】
{question}

【学生当时写的答案】
{student_answer}

【考察知识点】
{knowledge_point}

请严格按下面格式输出（第一行必须是「正确答案：」，紧接着是「###解题过程###」，不要任何多余的话）：

正确答案：（这里写最终答案，一行，简洁准确）

###解题过程###
（分步推导，每步一行，用①②③…编号；数学/物理/化学题要写出关键公式和代入过程；文科题简要说明要点）

要求：
- 「正确答案：」这四个字和冒号必须原样保留，不能省略、不能换成别的写法。
- 如果题目本身信息不全、或你无法确定正确答案，明确写「题目信息不足，无法确定」而不要瞎编。
- 解题过程要讲清楚「为什么」，便于学生真正理解、避免下次再错。
- 语言用简体中文，数学符号用常规写法即可。"""


# ---------------------------------------------------------------- 试卷/答题卡分离能力

HANDWRITING_PROMPT = """你是试卷/答题卡内容检测助手。请判断这张图片中是否存在学生【手写的作答内容】。

手写作答包括：手写的答案、填涂的选项、演算步骤、公式、解题过程、涂改痕迹、以及在题目
旁边或答题区域内的任何笔迹。打印体的题目、题号、印刷的文字不算手写。

只输出一个 JSON 对象，不要任何解释：
{"has_handwriting": true 或 false, "reason": "一句话说明判断依据，如：答题区域有蓝色手写字迹/整页只有印刷题目，无任何笔迹"}

要求：
1. has_handwriting 表示图中是否存在学生手写作答。有任意一处手写笔迹（哪怕只有一道题写了）就是 true。
2. reason 用简短中文说明。
3. 只输出 JSON，不要任何额外文字，字符串内不要换行。"""


SAME_PAPER_PROMPT = """你是试卷比对助手。请判断下面两张图片是否属于【同一份试卷】（同一场考试、同一科目、同一套卷）。

判断依据：试卷标题/科目、题号排版、题目内容、版式结构是否一致。注意：第一张是试卷
（可能只有题目没有作答），第二张是答题卡（学生的作答纸），两张属于同一份卷子时，
它们的题目/题号/科目应当对得上。

只输出一个 JSON 对象，不要任何解释：
{"same": true 或 false, "confidence": 0到100的整数, "reason": "一句话说明判断依据"}

要求：
1. same 表示是否同一份试卷；confidence 表示判断可信度（0~100）。
2. 无法确定时 same 填 false、confidence 填一个较低的值，并在 reason 里说明为什么拿不准。
3. 只输出 JSON，不要任何额外文字，字符串内不要换行。"""


MATCH_PROMPT = """你是试卷题目与答题卡答案的匹配助手。我会给你一份试卷的题目列表，以及一张答题卡图片，
请把每一道题和答题卡上对应的学生作答建立映射。

【试卷题目列表】
{questions}

请仔细看答题卡图片，按题号、答题区域、版面位置把每道题对应的学生答案找出来。

只输出一个 JSON 对象，不要任何解释，格式如下：
{{"matches":[{{"question_no":"3","student_answer":"学生在这道题写的答案内容","confidence":0到100的整数,"matched":true 或 false}}]}}

要求：
1. question_no 必须与题目列表里的题号一一对应，不要漏题、不要加题。
2. student_answer 是答题卡上这道题对应的学生作答原文（填涂的选项写选项字母，如"A"；手写的写内容）。
3. confidence 表示「这道题题目与答案对应关系」的可信度（0~100）：题号清晰、位置明确、能确定对得上给高分；题号看不清、版面混乱、拿不准对应关系给低分。
4. matched 表示这道题是否在答题卡上找到了对应的作答；找不到就 matched=false、student_answer 填空字符串。
5. 只输出 JSON，不要任何额外文字，字符串内不要换行。"""


def detect_handwriting(image_path: str) -> dict:
    """检测试卷/答题卡图片中是否存在学生手写作答。

    返回 {"ok":True,"has_handwriting":bool,"reason":str} 或 {"ok":False,"error":str}。
    检测失败时调用方按「无法确定」处理，不阻断主流程。
    """
    size = _image_size(image_path)
    hint = _shape_hint(size, "试卷/答题卡")
    if hint:
        return {"ok": False, "error": hint}
    try:
        img, mime = _encode_image(image_path)
        parsed, raw = _call_vision_with_retry(HANDWRITING_PROMPT, img, mime)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"视觉模型调用失败：{e}"}
    if not isinstance(parsed, dict) or "has_handwriting" not in parsed:
        return {"ok": False, "raw": raw, "error": "模型输出无法解析为手写检测结果"}
    hw = parsed.get("has_handwriting")
    if not isinstance(hw, bool):
        # 模型可能给 "true"/"false" 字符串
        if isinstance(hw, str) and hw.strip().lower() == "true":
            hw = True
        elif isinstance(hw, str) and hw.strip().lower() == "false":
            hw = False
        else:
            return {"ok": False, "raw": raw, "error": "手写检测结果格式异常"}
    return {"ok": True, "has_handwriting": hw,
            "reason": str(parsed.get("reason", "")).strip(), "raw": raw}


def verify_same_paper(paper_path: str, sheet_path: str) -> dict:
    """同卷校验：判断试卷与答题卡是否属于同一份试卷。

    返回 {"ok":True,"same":bool,"confidence":int,"reason":str} 或 {"ok":False,"error":str}。
    两张图同时发给视觉模型比对（多模态消息里放两张图）。
    """
    try:
        img1, mime1 = _encode_image(paper_path)
        img2, mime2 = _encode_image(sheet_path)
        raw = _call_vision_two_images(
            SAME_PAPER_PROMPT, img1, mime1, img2, mime2)
        parsed = _parse_json_fence(raw)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"视觉模型调用失败：{e}"}
    if not isinstance(parsed, dict) or "same" not in parsed:
        return {"ok": False, "raw": raw, "error": "模型输出无法解析为同卷校验结果"}
    same = parsed.get("same")
    if not isinstance(same, bool):
        if isinstance(same, str) and same.strip().lower() == "true":
            same = True
        elif isinstance(same, str) and same.strip().lower() == "false":
            same = False
        else:
            return {"ok": False, "raw": raw, "error": "同卷校验结果格式异常"}
    try:
        confidence = int(float(parsed.get("confidence", 0)))
    except (TypeError, ValueError):
        confidence = 0
    confidence = max(0, min(100, confidence))
    return {"ok": True, "same": same, "confidence": confidence,
            "reason": str(parsed.get("reason", "")).strip(), "raw": raw}


def judge_questions(questions: list[dict]) -> list[dict]:
    """对一组「题目+学生作答」判对错，返回错题列表（只保留判为做错的题）。

    questions: [{question_no,question_text,student_answer,knowledge_point,confidence,...}]
    返回 [{question_no,question_text,student_answer,error_type,knowledge_point,
          correct_answer,solution,confidence,bbox}]，只含 is_wrong=true 的题。
    判错失败（无法确定对错）的题按「不误报」原则跳过。
    """
    items = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        question_text = str(q.get("question_text", "")).strip()
        student_answer = str(q.get("student_answer", "")).strip()
        knowledge_point = str(q.get("knowledge_point", "")).strip()
        judge = _judge_wrong(question_text, student_answer, knowledge_point)
        if judge is None or not judge["is_wrong"]:
            continue
        items.append({
            "question_no": str(q.get("question_no", "")).strip(),
            "question_text": question_text,
            "student_answer": student_answer,
            "error_type": judge["error_type"],
            "knowledge_point": knowledge_point,
            "correct_answer": judge["correct_answer"],
            "solution": judge["solution"],
            "confidence": q.get("confidence"),
            "bbox": q.get("bbox"),
        })
    return items


def match_questions(questions: list[dict], sheet_path: str) -> dict:
    if not questions:
        return {"ok": False, "error": "没有可匹配的题目"}
    qlist = []
    for q in questions:
        no = str(q.get("question_no", "")).strip()
        text = str(q.get("question_text", "")).strip()
        qlist.append(f"题号 {no}：{text}")
    prompt = MATCH_PROMPT.format(questions="\n".join(qlist))
    try:
        img, mime = _encode_image(sheet_path)
        parsed, raw = _call_vision_with_retry(prompt, img, mime)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"视觉模型调用失败：{e}"}
    if isinstance(parsed, list):
        parsed = {"matches": parsed}
    if not isinstance(parsed, dict) or "matches" not in parsed:
        return {"ok": False, "raw": raw, "error": "模型输出无法解析为匹配结果"}
    matches = []
    for m in parsed.get("matches", []):
        if not isinstance(m, dict):
            continue
        no = str(m.get("question_no", "")).strip()
        if not no:
            continue
        matched = m.get("matched")
        if isinstance(matched, str):
            matched = matched.strip().lower() == "true"
        elif not isinstance(matched, bool):
            matched = True  # 缺省按「有作答」处理
        try:
            confidence = int(float(m.get("confidence", 0)))
        except (TypeError, ValueError):
            confidence = 0
        confidence = max(0, min(100, confidence))
        matches.append({
            "question_no": no,
            "student_answer": str(m.get("student_answer", "")).strip(),
            "confidence": confidence,
            "matched": matched,
        })
    if not matches:
        return {"ok": False, "raw": raw, "error": "未匹配到任何题目的作答"}
    return {"ok": True, "matches": matches, "raw": raw}


def _judge_wrong(question: str, student_answer: str = "",
                 knowledge_point: str = "") -> dict | None:
    """用纯文本模型判断一道题学生是否做错（判对错拆分，见 extract_mistakes 两步方案）。

    返回 {"is_wrong":bool, "error_type","correct_answer","solution"}；调用失败或解析失败
    返回 None（调用方降级为「不纳入错题」，避免误报）。
    """
    prompt = JUDGE_PROMPT_TMPL.format(
        question=(question or "").strip() or "（无题目原文）",
        student_answer=(student_answer or "").strip() or "（空白）",
        knowledge_point=(knowledge_point or "").strip() or "未标注",
    )
    if config.VISION_BACKEND == "api":
        payload = {
            "model": config.TEXT_MODEL_API,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 1024,
        }
        req = urllib.request.Request(
            f"{config.VISION_API_BASE}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {config.VISION_API_KEY}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = data["choices"][0]["message"]["content"] or ""
        except Exception:
            return None
    elif config.VISION_BACKEND == "ollama":
        payload = {
            "model": config.OLLAMA_TEXT_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0, "num_predict": 1024},
        }
        req = urllib.request.Request(
            f"{config.OLLAMA_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = data.get("response", "")
        except Exception:
            return None
    else:
        return None

    parsed = _parse_json_fence(raw)
    if not isinstance(parsed, dict):
        return None
    is_wrong = parsed.get("is_wrong")
    if not isinstance(is_wrong, bool):
        return None
    return {
        "is_wrong": is_wrong,
        "error_type": str(parsed.get("error_type", "")).strip(),
        "correct_answer": str(parsed.get("correct_answer", "")).strip(),
        "solution": str(parsed.get("solution", "")).strip(),
    }


def solve_mistake(question: str, student_answer: str = "",
                  knowledge_point: str = "") -> str:
    """用文本模型给一道错题补写正确答案 + 解题过程（V2）。

    纯文本调用，不需要图片：题目原文在学生入库时已经存在。按 VISION_BACKEND 决定走
    云端 API 还是本机 Ollama，但模型名取文本模型（TEXT_MODEL_API / OLLAMA_TEXT_MODEL）。
    返回模型原文；失败抛异常，由上层兜底。
    """
    prompt = SOLVE_PROMPT_TMPL.format(
        question=(question or "").strip() or "（无题目原文）",
        student_answer=(student_answer or "").strip() or "（空白）",
        knowledge_point=(knowledge_point or "").strip() or "未标注",
    )
    if config.VISION_BACKEND == "api":
        # 复用云端 OpenAI 兼容接口，但不带图、只发文本，模型换成文本模型
        payload = {
            "model": config.TEXT_MODEL_API,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 2048,
        }
        req = urllib.request.Request(
            f"{config.VISION_API_BASE}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {config.VISION_API_KEY}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(_friendly_err(RuntimeError(f"HTTP {e.code}：{body}"))) from e
        except Exception as e:
            raise RuntimeError(_friendly_err(e)) from e
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"文本模型 API 响应格式异常：{str(data)[:300]}") from e

    if config.VISION_BACKEND == "ollama":
        payload = {
            "model": config.OLLAMA_TEXT_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0, "num_predict": 2048},
        }
        req = urllib.request.Request(
            f"{config.OLLAMA_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=config.VISION_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise RuntimeError(_friendly_err(e)) from e
        return data.get("response", "")

    raise RuntimeError(f"未知的视觉后端：{config.VISION_BACKEND}")


def _parse_json_fence(text: str):
    """从模型输出里抠出 JSON：优先 ```json 代码块，否则找最外层 {} 或 []。

    视觉模型有时不严格遵循「只输出对象」的要求，可能输出 [ {...} ] 数组包对象，
    或 { "scores": [...] }。这里兼容两种：先试对象，再试数组。
    解析失败时逐级容错：原样 → 基础清洗 → 状态机修复（裸换行/中文标点/截断补全）。
    """
    if not text:
        return None
    text = text.strip().lstrip("\ufeff")
    m = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.S)
    if m:
        candidates = [m.group(1)]
    else:
        candidates = []
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            s = text.find(open_ch)
            if s == -1:
                continue
            e = text.rfind(close_ch)
            if e > s:
                candidates.append(text[s:e + 1])
            # 输出被截断时没有结尾闭合符：从开头一路取到末尾，交给 _repair_json 补全
            candidates.append(text[s:])
    for cand in candidates:
        for fix in (lambda x: x, _sanitize_json, _repair_json):
            repaired = fix(cand)
            if not repaired:
                continue
            try:
                return json.loads(repaired)
            except (json.JSONDecodeError, ValueError):
                continue
    return None


def _sanitize_json(s: str):
    """基础清洗（保守，不碰字符串内容）：去尾逗号、去行首 // 和 # 注释。

    注意：这里**绝不**把中文引号 “ ” 换成英文引号 —— 题目/解题过程里普遍有中文引号，
    一旦替换就会被 JSON 当成字符串结束符，把本来合法的输出破坏掉（曾踩此坑）。
    中文标点的归一化交给 _repair_json，且只作用于字符串外部（JSON 结构位置）。
    """
    if not s:
        return None
    out = re.sub(r",\s*([}\]])", r"\1", s)          # 去尾逗号
    out = re.sub(r"^\s*//[^\n]*", "", out, flags=re.M)  # 去 // 注释行
    out = re.sub(r"^\s*#[^\n]*", "", out, flags=re.M)   # 去 # 注释行
    return out


def _repair_json(s: str) -> str | None:
    """状态机修复三类常见瑕疵，尽量把「接近 JSON」的输出救回来：

    1. 字符串值里的裸换行/制表符（JSON 不允许）——转义成 \\n / \\t。视觉模型写
       solution 分步过程时经常直接换行，这是解析失败的高频原因。
    2. 字符串外部的中文冒号/逗号（模型误用做 JSON 结构符）——转英文。
       只在字符串外做，字符串内部的中文标点原样保留（是题目内容）。
    3. 输出被 max_tokens 截断、末尾缺闭合的 " } ] ——按未闭合栈补全。
       截断多发生在最后一道题的 solution 中途，补全后前面完整的题目仍能入库。
    """
    if not s:
        return None
    out = []
    in_string = False
    escape = False
    stack = []  # 存放未闭合的 '{' 或 '['
    for ch in s:
        if in_string:
            if escape:
                out.append(ch); escape = False; continue
            if ch == "\\":
                out.append(ch); escape = True; continue
            if ch == '"':
                out.append(ch); in_string = False; continue
            # 字符串内的裸控制字符必须转义，否则 json.loads 直接报错
            if ch == "\n":
                out.append("\\n"); continue
            if ch == "\r":
                out.append("\\r"); continue
            if ch == "\t":
                out.append("\\t"); continue
            if ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch)); continue
            out.append(ch)
        else:
            if ch == '"':
                in_string = True; out.append(ch); continue
            if ch in "{[":
                stack.append(ch); out.append(ch); continue
            if ch in "}]":
                if stack:
                    stack.pop()
                out.append(ch); continue
            # 字符串外的中文结构标点 → 英文（字符串内的中文标点不动）
            if ch == "：":
                out.append(":"); continue
            if ch == "，":
                out.append(","); continue
            out.append(ch)
    # 截断在字符串中间：先补引号闭合
    if in_string:
        out.append('"')
    # 去掉末尾悬空逗号
    while out and out[-1].strip() == "":
        out.pop()
    if out and out[-1] == ",":
        out.pop()
    # 按未闭合栈逆序补全括号
    for ch in reversed(stack):
        out.append("}" if ch == "{" else "]")
    return "".join(out)


# ---------------------------------------------------------------- 成绩表提取

SCORE_PROMPT = """你是成绩单识别助手。请识别这张成绩表照片，提取其中的成绩信息。
只输出 JSON，不要任何解释。

要求：
1. 字段：exam_name(考试名)、exam_date(考试日期 YYYY-MM-DD，识别不到就填空字符串)、
   subject(科目)、score(分数，数字)、full_score(满分，数字)、
   rank(名次，数字，越小越好；识别不到填 null)、rank_total(排名总人数/参与人数，识别不到填 null)。
2. 一张表可能有多科成绩，用 JSON 数组返回，形如：
   {"exam_name":"...","exam_date":"...","scores":[{"subject":"语文","score":92,"full_score":120,"rank":15,"rank_total":50}, ...]}
3. 分数、满分、名次务必是数字；识别不清的分数宁可留空也不要瞎猜。
4. 只输出 JSON。
5. 【重要】输出必须是合法 JSON：字符串内不要换行、不要尾逗号、用英文双引号。
   即使照片里识别不到任何内容，也必须输出 {"scores":[]}，不要输出空文本或纯文字解释。
6. 【日期必须守规矩】exam_date 只能来自照片上真实出现的日期文字（如「2026.11.05」「2026-11-05」
   「2026年11月5日」），统一转成 YYYY-MM-DD。照片里**没有**日期信息时，exam_date 必须是
   空字符串 ""——绝对不要推测、不要沿用示例值、不要填今天、不要编一个「看起来合理」的日期。
   宁可为空让家长补填，也不能给出假日期。
7. 【满分必须守规矩】full_score 只能来自照片上真实出现的满分数字（常见写法：「满分 120」
   「总分/满分」列、「/120」「120分」）。照片里**没有**满分信息时，full_score 必须填 0
   （表示未知）——绝对不要默认猜成 100、不要按「常见的满分」瞎填。前端确认页会对满分 0
   的行提示家长补填。宁可为 0 让家长补填，也不能默认 100 算错得分率。
8. 【看清表格结构】一张成绩表可能有两种形态：①横向「姓名在左、各科成绩在右」的宽表
   （一行一个学生、一列一科）；②纵向「一科一行」的长表。先看清表头再判断：
   - 若是形态①（表头是「姓名/语文/数学/英语…」），只提取**你自己的那一行**（名字对应的人），
     不要把每个学生都拆成多条、也不要每科各算一个名次；
   - 若是形态②（表头是「科目/分数/名次」），按科逐行提取。
   名次 rank 是「这个学生这次考试的总名次」，不是每科各一个名次；一张表里同一个人的
   名次只出现一次。
9. 【总分不是科目】「总分」「合计」这一列/这一行是各科加总，不是科目，**不要**把总分
   当成一个 subject 提取进来。只提取语文/数学/英语/物理等真实科目。"""


def _clean_exam_date(s: str) -> str:
    """把模型给的日期规整成 YYYY-MM-DD；认不出来就返回空字符串。

    F9 的第二道闸：prompt 已经要求「照片里没有日期就留空」，但小模型仍会照着
    示例编一个（实测编出 2026-10-01）。这里只认「年-月-日」形态，其余一律清空——
    宁可让家长在确认页补填，也不能把编造的日期悄悄存进库。
    """
    s = (s or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})\s*日?$", s)
    if not m:
        return ""
    y, mo, d = (int(x) for x in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return ""
    return f"{y:04d}-{mo:02d}-{d:02d}"


def extract_scores(image_path: str) -> dict:
    """提取成绩表。返回 {"ok":True,"exam_name","exam_date","scores":[...],"raw"} 或 {"ok":False,"error"}。"""
    size = _image_size(image_path)
    hint = _shape_hint(size, "成绩表", "表头和各科分数都要在画面里")
    if hint:
        return {"ok": False, "error": hint}
    try:
        img, mime = _encode_image(image_path)
        parsed, raw = _call_vision_with_retry(SCORE_PROMPT, img, mime)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"视觉模型调用失败：{e}"}
    if isinstance(parsed, list):
        # 模型可能直接输出数组，兼容两种形态：
        #   [ {exam_name, exam_date, scores:[...]} ]  → 整个对象摘出来（否则会丢考试名/日期）
        #   [ {subject, score, ...}, ... ]            → 数组本身是成绩行，包成 scores
        if parsed and isinstance(parsed[0], dict) and "scores" in parsed[0]:
            parsed = dict(parsed[0])
        elif parsed and isinstance(parsed[0], dict) and "score" in parsed[0]:
            parsed = {"scores": parsed}
        else:
            parsed = {}
    if not parsed or "scores" not in parsed:
        return {"ok": False, "raw": raw,
                "error": "模型输出无法解析为成绩 JSON（可能照片太糊或不是成绩表）"}
    scores = []
    _total_keys = {"总分", "合计", "总计", "总分合计"}   # 总分不是科目，兜底过滤
    for s in parsed.get("scores", []):
        try:
            subj = str(s.get("subject", "")).strip()
            if subj in _total_keys:
                continue   # 把「总分」误当科目，跳过
            full = float(s.get("full_score"))
            if full <= 0:
                full = 0.0   # 满分识别不到/非法 → 归 0（表示未知），前端确认页提示补填
            scores.append({
                "subject": subj,
                "score": float(s.get("score")),
                "full_score": full,
                "rank": int(s["rank"]) if s.get("rank") not in (None, "") else None,
                "rank_total": int(s["rank_total"]) if s.get("rank_total") not in (None, "") else None,
            })
        except (TypeError, ValueError):
            continue  # 单条脏数据跳过，不整张表失败
    if not scores:
        return {"ok": False, "raw": raw, "error": "未提取到有效成绩行"}
    return {"ok": True, "exam_name": str(parsed.get("exam_name", "")).strip(),
            "exam_date": _clean_exam_date(str(parsed.get("exam_date", ""))),
            "scores": scores, "raw": raw}


# ---------------------------------------------------------------- 错题提取

MISTAKE_PROMPT = """你是试卷识别助手。请把这张试卷照片里的【每一道题】都完整提取出来，
不要判断对错、不要筛选——对的题和错的题都要列出来。
只输出 JSON，不要任何解释。

要求：
1. 对每一道题提取：
   question_no(题号，字符串)、
   question_text(题目原文，尽量完整)、
   student_answer(学生在这道题上写的答案/作答内容，识别不到就填空字符串)、
   knowledge_point(该题考察的知识点，用简短名词，如「二次函数」「分数运算」)、
   bbox(这道题在照片中的位置，格式 [x1,y1,x2,y2]，归一化到 0~1000 的整数坐标，
   x1/y1 是题目区域左上角，x2/y2 是右下角，要完整框住这道题的文字和图)。
2. 只做「识别和转录」，绝对不要判断对错、不要写 correct_answer、不要写 solution、
   不要写 error_type。判对错由后续单独步骤完成。
3. 如果照片里某道题的题干或作答看不清，也要把能看到的题号列出来，题干/作答填"（看不清）"，
   不要因为看不清就整题跳过。
4. 用 JSON 数组返回，形如：
   {"questions":[{"question_no":"3","question_text":"...","student_answer":"...","knowledge_point":"...","bbox":[120,340,880,520]}, ...]}
5. 只输出 JSON。
6. 【重要】输出必须是合法 JSON：字符串内不要换行、不要尾逗号、用英文双引号。
   如果照片里确实连一道题都看不到（比如只拍了分数条/表头），才输出 {"questions":[]}，
   不要输出空文本或纯文字解释。"""


JUDGE_PROMPT_TMPL = """你是一位严谨的批卷老师。下面是一道题，请判断学生是否做错了。
只输出一个 JSON 对象，不要任何解释。

【题目】
{question}

【学生写的答案/作答】
{student_answer}

【考察知识点】
{knowledge_point}

请严格输出如下 JSON（只输出 JSON，不要任何额外文字）：
{{"is_wrong": true 或 false, "error_type": "计算错误 / 概念不清 / 审题失误 / 空白 四选一", "correct_answer": "正确答案", "solution": "关键步骤（最多4步，分号隔开，不换行）"}}

判断规则：
1. is_wrong 表示「学生是否做错了」。学生答案正确则 false，错误则 true。
   如果题目信息不足、或学生答案无法确定对错，宁可判 false（不误报），
   把原因写进 solution 开头。
2. 空白（学生完全没写）算做错，is_wrong=true，error_type=空白。
3. error_type 仅在 is_wrong=true 时需要准确，is_wrong=false 时给空字符串即可。
4. correct_answer 和 solution 仅在 is_wrong=true 时需要，is_wrong=false 时给空字符串。
5. solution 务必精简：只写关键公式和结论，最多4步，用①②③编号、分号隔开，绝对不要换行。"""


def _parse_bbox(v) -> list[int] | None:
    """解析模型返回的 bbox 为 [x1,y1,x2,y2]（0~1000 归一化整数）。
    容错：缺省/非法/顺序颠倒一律返回 None（调用方降级为不抠图，不报错）。"""
    if isinstance(v, dict):  # 模型偶尔输出 {"x1":..,"y1":..,"x2":..,"y2":..}
        v = [v.get("x1"), v.get("y1"), v.get("x2"), v.get("y2")]
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        x1, y1, x2, y2 = [int(float(n)) for n in v]
    except (TypeError, ValueError):
        return None
    # 归一化坐标应在 0~1000 内；越界/退化（宽高为 0）视为非法
    if not (0 <= x1 <= 1000 and 0 <= y1 <= 1000 and 0 <= x2 <= 1000 and 0 <= y2 <= 1000):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2, y2]


def _extract_questions_raw(image_path: str) -> tuple[list[dict] | None, str, str]:
    """只提取试卷题目（题干+作答+知识点+bbox，不判对错）。

    返回 (questions, raw, error)；questions 为 None 表示提取失败（error 说明原因）。
    供 extract_questions 和 extract_mistakes 共用，避免重复代码。
    """
    size = _image_size(image_path)
    hint = _shape_hint(size, "试卷")
    if hint:
        return None, "", hint
    try:
        img, mime = _encode_image(image_path)
        parsed, raw = _call_vision_with_retry(MISTAKE_PROMPT, img, mime)
    except Exception as e:  # noqa: BLE001
        return None, "", f"视觉模型调用失败：{e}"
    if isinstance(parsed, list):
        parsed = {"questions": parsed}          # 模型可能直接输出数组，包成对象
    if not parsed or "questions" not in parsed:
        return None, raw, "模型输出无法解析为题目 JSON（可能照片太糊或不是试卷）"
    questions = parsed.get("questions", [])
    if not questions:
        where = f"{size[0]}×{size[1]} 的图" if size else "这张图"
        return None, raw, (f"{where}里没有识别到题目：可能只拍到了分数/表头没拍到题目，"
                           "或照片太糊。请重拍整页试卷（含题目）再试。")
    return questions, raw, ""


def extract_questions(image_path: str) -> dict:
    """提取试卷题目列表（不判对错）。用于「试卷+答题卡」分离流程：试卷负责提供题目，
    答题卡负责提供学生作答，题目与作答的匹配由 match_questions 完成。

    返回 {"ok":True,"questions":[{question_no,question_text,student_answer,knowledge_point,bbox}]}
    或 {"ok":False,"error"}。注意：试卷本身可能没有手写作答，student_answer 常为空。
    """
    questions, raw, err = _extract_questions_raw(image_path)
    if questions is None:
        return {"ok": False, "raw": raw, "error": err}
    out = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        out.append({
            "question_no": str(q.get("question_no", "")).strip(),
            "question_text": str(q.get("question_text", "")).strip(),
            "student_answer": str(q.get("student_answer", "")).strip(),
            "knowledge_point": str(q.get("knowledge_point", "")).strip(),
            "bbox": _parse_bbox(q.get("bbox")),
        })
    if not out:
        return {"ok": False, "raw": raw, "error": "未提取到有效题目"}
    return {"ok": True, "questions": out, "raw": raw}


def extract_mistakes(image_path: str) -> dict:
    """提取错题。两步流程：
    1) 视觉模型无差别提取所有题目（题干+作答+bbox，不判对错、不写解题过程）；
    2) 对每道题用纯文本模型判对错，只保留判为「做错」的题。

    返回 {"ok":True,"mistakes":[...],"raw"} 或 {"ok":False,"error"}。
    """
    questions, raw, err = _extract_questions_raw(image_path)
    if questions is None:
        return {"ok": False, "raw": raw, "error": err}

    # 第二步：对每道题用纯文本模型判对错，只保留做错的
    items = []
    judged_wrong = 0
    for q in questions:
        if not isinstance(q, dict):
            continue
        question_text = str(q.get("question_text", "")).strip()
        student_answer = str(q.get("student_answer", "")).strip()
        knowledge_point = str(q.get("knowledge_point", "")).strip()
        judge = _judge_wrong(question_text, student_answer, knowledge_point)
        if judge is None:
            continue  # 判错失败：跳过该题（不误报），宁缺毋滥
        if not judge["is_wrong"]:
            continue  # 判为正确，不纳入错题
        judged_wrong += 1
        items.append({
            "question_no": str(q.get("question_no", "")).strip(),
            "question_text": question_text,
            "student_answer": student_answer,
            "error_type": judge["error_type"],
            "knowledge_point": knowledge_point,
            "correct_answer": judge["correct_answer"],
            "solution": judge["solution"],
            "bbox": _parse_bbox(q.get("bbox")),
        })

    if not items:
        return {"ok": False, "raw": raw,
                "error": "提取到题目但判对错未发现错题（可能全对，或作答/判分信息不足）。"
                         "如确有错题，请重拍更清晰的整页试卷再试。"}
    return {"ok": True, "mistakes": items, "raw": raw}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法：python extractor.py <图片路径> [scores|mistakes]")
        sys.exit(1)
    img = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "scores"
    fn = extract_scores if mode == "scores" else extract_mistakes
    result = fn(img)
    print(json.dumps(result, ensure_ascii=False, indent=2))
