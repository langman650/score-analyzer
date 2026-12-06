# 小启程 · 成绩分析

给儿子用 + 家长群小范围分享。**一个账号 = 一个孩子**：每个用户只能看到自己的成绩、错题、照片，看不到别人的。

本地开发版跑 `127.0.0.1:8765`（默认本机 Ollama 视觉模型）；云端版独立部署在服务器 `<部署目录>/`，走云端视觉 API，详见文末「云端部署」。

## 为什么这么做（设计取舍 + 踩坑）

这是个「要上真机、要碰真实家长数据」的小项目，功能简单，但**出错的代价不对称**：识别错一道题只是重拍，串了一个孩子的成绩、或被刷掉几十条短信，就是事故。所以工程性优先于功能堆料——下面这几条是本项目最值得看的地方，每一条背后都踩过坑：

- **验收脚本比功能更硬**：`verify_users.py` 本地 59 项 + `smoke_online.py` 线上 26 项，一条命令跑完、退出码 0/1，改任何涉及认证/隔离/短信的代码必须全绿才能提交。**没写进验收的行为等于没实现**——早期 AI 只改前端、漏掉后端校验的坑，就是靠把这些检查固化成用例堵上的。
- **数据隔离是安全底线，不是特性**：`exams / scores / mistakes` 全部挂 `user_id`，所有查询强制 `WHERE user_id=?`——漏一条就串数据。越权改/删别人的错题一律 403。这是「一个账号 = 一个孩子」的硬保证，不是可选项。
- **限流两层兜底**：短信验证码「同号 60 秒 1 条 / 一天 5 条」是应用层限频；但发码按条计费，只按手机号限频挡不住「换号刷」，所以 Nginx 再按 IP 限流（短信接口 10 次/分钟）兜底。**业务限频管的是「谁」，IP 限流管的是「恶意」**，两者缺一不可。
- **凭据不进仓库**：管理员密码、短信/视觉 API 密钥只在服务器 `.env`（权限 600），README 里只写流程、写占位符，不写明文。历史上明文密码进过 git，靠 `filter-repo` 改写历史 + 轮换才清掉——教训写进了提交历史（见 `安全：` 前缀的 commit）。
- **识别结果一律先人工确认**：视觉提取（成绩、错题）没有「标准答案」，准确率取决于照片清晰度，所以产品上强制「入库前人工确认」，而不是赌模型一次识别对。

完整踩坑实录见「AI 协作开发说明」与提交历史；每条 `安全：` / `文档：` 前缀的 commit 都带了「场景 + 理由」，是对这块工程判断最直接的说明。

## 功能

- **功能一：考试成绩曲线** — 拍成绩表照片 → 多模态提取（考试名/科目/分数/满分/名次/排名口径）→ 双轴曲线（绝对分 + 得分率），两条红色警戒线：得分率 < 50%、名次跌出前 N 名（N 可配）。
- **功能二：错题整理 V1** — 拍试卷 → 提取错题（题号/题目/学生答案）→ 错因归类（计算错误/概念不清/审题失误/空白）→ 按知识点统计薄弱点。提取结果可在「已入库错题」里复核、点「详情」看题目/你的答案/正确答案/解题过程（复习用）、删除。
- **功能二 V1.2：试卷 + 答题卡分离上传** — 把「试卷」和「答题卡」拆成两个独立上传对象：先传**试卷**（解析题目 + 检测是否有手写作答），再传**答题卡**（检测有效作答 → 同卷校验 → 题目答案匹配 → 判对错）。答题卡是学生作答的主来源；只传试卷且试卷有手写作答时，试卷手写答案作为临时兜底来源（页面提示建议上传答题卡更准）。题目答案匹配置信度 < 70% 的题会在确认页顶部高亮提示「需重点核对」；同卷校验存疑也会提示人工核对。MVP 先支持单张试卷 + 单张答题卡（多页/正反面后续迭代）。接口：`POST /api/extract/paper`、`POST /api/extract/answer-sheet`。
- **功能二·导出错题本 PDF** — 在「已入库错题」勾选部分/全部错题 → 点「导出错题本」→ 浏览器打印预览另存为 PDF。PDF 含每道题的原题截图、错因、知识点、题目/你的答案/正确答案/解题过程。导出时原题图走 `size=1000` 压缩接口（长边压到 1000、质量 75），并在 `window.print()` 前预解码全部图片 + 等渲染布局完成，避免"打印预览空白、落盘 PDF 先 0KB 再涨"。
- **功能三：用户管理** — 手机号 = 唯一账号，注册 / 登录 / 改密码 / 重置密码 / 改昵称，全部业务数据按用户隔离。
- **功能四：多学生档案（一个账号多个孩子）** — 账号下可建多个学生档案（如「大宝」「二宝」），顶部「孩子」切换器切换当前查看/录入的学生；曲线、错题、薄弱点、错题重练全部按学生切换。数据隔离细化到 `user_id + student_id`，跨学生不串数据。老用户升级后首次访问自动建默认「我的孩子」档案，`student_id=0` 的历史数据惰性归拢（不丢、不串）。接口：`GET /api/students`（列表，触发迁移）、`POST /api/students`（新建，同名 409）。
- **管理员查看意见建议** — 家长在页面底部「意见和建议」提交的内容，管理员登录后在「用户管理」tab 的「家长意见建议」卡片查看（最新在前），`GET /api/admin/suggests`（仅管理员）。否则意见只是单向留言。
- **功能二 V2：AI 补写解题过程** — 详情页里，凡「解题过程」为空的错题，可点「AI 生成解题过程」：用题目原文调文本模型补写「正确答案 + 分步解题过程」，结果显著标注「AI 生成，请核对」，单独存 `ai_solution` 字段，**不覆盖**人工确认过的 `solution`。可随时「重新生成」。文本模型走同一套视觉后端：云端用 `SCORE_TEXT_MODEL_API`（默认 `qwen-plus`），本地 Ollama 复用视觉模型。
- **图片存储（压缩 + 缩略图留存）** — 上传的照片识别后**不保留原图**，用 Pillow 压成缩略图（长边 ≤1080、质量 82、统一 JPEG，单张约 50~400KB）存 `uploads/<uid>/thumb/`，挂到 `exams.image` 字段；识别成功的原图即时删除，失败的原图也删（原因已写日志）。「我的考试」列表和确认页展示缩略图，走鉴权接口 `GET /api/exams/{id}/image` 与 `/api/upload-thumb`（防越权看图、防路径穿越）。启动时兜底清理超过 24h 的 `tmp/` 孤儿图。错题按 bbox 抠出题目区域存 `thumb/`（挂 `mistakes.question_image`），供详情页和错题本 PDF 展示。

## 用户管理规则（11/25 定稿）

**账号**

- 手机号 = 唯一账号，登录用手机号 + 密码；`users` 表：`id / phone(唯一索引) / password_hash / nickname / created_at`。
- 注册：手机号 + 密码 + 昵称。提交先查手机号是否已存在，存在则提示「该手机号已注册，可直接登录或重置密码」，**不创建、不覆盖**。
- 登录后发 token（7 天有效），后续请求带 `Authorization: Bearer <token>`。
- 修改密码：已登录状态下验旧密码，通过后设新密码。
- 昵称：注册时设置、后续可改；只用于显示（曲线标题、错题抬头），**不参与登录和隔离逻辑，身份永远是 user_id**。

**短信验证码（注册 + 重置密码都用）**

- 6 位纯数字，5 分钟有效，验证成功即失效（一个码不能又注册又重置）。
- 验证码与「手机号 + 用途」绑定：注册的码不能拿去重置密码。
- 限频：同号 60 秒 1 条、一天 5 条（短信按条扣费，不设限会被恶意刷爆）。
- 输错 5 次作废，防暴力猜码。
- 重置密码流程：输入手机号 → 收短信验证码 → 自己设新密码 → **旧密码立即失效、全部会话作废**。验证码只用于验证手机号归属，不是新密码。

**密码复杂度（前后端都验，后端不能省）**

- 只两条：长度 ≥ 8 位 + 必须同时含字母和数字。页面输入框下提示「密码至少 8 位，需包含字母和数字」。
- 明确不做：特殊符号强制、90 天强制改密、历史密码重复限制。

**数据隔离（安全底线）**

- `exams / scores / mistakes` 全部挂 `user_id`，所有查询强制 `WHERE user_id=?`——漏一条就串数据。
- `user_settings` 警戒线阈值也按用户隔离。
- 照片路径按用户分：`uploads/<user_id>/tmp/`，别人的确认页里看不到我的原图。
- 越权写操作（改/删别人的错题、往别人的考试里写错题）一律 403。

**V1 明确砍掉**：邮箱登录、第三方登录、角色权限体系、管理后台。

## 短信通道 / 重置密码（当前：短信验证码）

注册和重置密码都用短信验证码（`SCORE_SMS_MODE=aliyun`，阿里云「短信认证」真发）：家长在重置页输入手机号 → 收 6 位码 → 自己设新密码。验证码只验证手机号归属，不是新密码；密码哈希不可逆，原密码无法找回，只能重置。一人一码、5 分钟有效、用完即焚、输错 5 次作废、同号 60 秒 1 条 / 一天 5 条。

**全局固定口令已停用**：历史上「口令 + 手机号就能改他人密码」的设计风险太高，代码不再读取 `SCORE_RESET_TOKEN`，线上 `.env` 里的该行已于 2026-11-29 删除。

**登录防爆破**：同手机号连续输错密码 5 次锁定 15 分钟（按手机号计数，不存在的号也算），返回 429；锁定期内即使密码正确也拒绝；成功登录或密码重置后清零。计数存 `login_attempts` 表，重启服务不丢。

## 云端部署（与老项目完全隔离）

**部署位置**：腾讯云广州（服务器公网 IP 与 SSH 登录方式见内部运维记录，不写进仓库），独立目录 `<部署目录>/`，独立 venv、独立 SQLite 库、独立 systemd 服务、独立端口。不碰老项目目录、老项目的 systemd 服务和 80 端口的 Nginx 配置。

| 项 | 新项目（本项目） | 老项目 |
|---|---|---|
| 代码目录 | `<部署目录>/` | `<老项目部署目录>/` |
| systemd 服务 | `<新项目服务名>` | `<旧项目服务名>` |
| 后端端口 | `127.0.0.1:8766` | `127.0.0.1:8000` |
| 对外端口 | `8765`（Nginx 独立 server） | `80`（default_server） |
| 数据库 | `<部署目录>/data/<数据文件名>` | 老项目自己的库 |
| 上传目录 | `<部署目录>/data/<上传目录名>/` | — |

**访问地址**：`http://<服务器公网IP>:8765/`（**需在腾讯云控制台安全组放行 TCP 8765**，服务器本地防火墙未拦，Nginx 已监听）。

**线上开关**（`<部署目录>/.env`，权限 600）：
- `SCORE_REGISTER_ENABLED=true` — 开启自助注册（当前线上）；关闭时前端隐藏注册入口并禁用「获取验证码」按钮，注册接口返回 403，但**重置密码的验证码仍可用**。
- `SCORE_SMS_MODE=aliyun` — 阿里云短信认证真发验证码；`disabled` 会同时关掉注册和重置密码，谨慎使用。
- 重置密码不再需要口令：`SCORE_RESET_TOKEN` 已停用并从线上 `.env` 删除（2026-11-29）。
- 管理员账号：`phone` 见服务器 `adXXXXXX.txt`（该文件只记账号信息，不含明文密码，权限 600）。重置密码用下面的 `set-password`。

**改配置的规矩**（2026-12-06 起）：可配项只在 `config.py` 的 `SPECS` 里登记一次，`deploy/env.example` 是
`python config.py env-example --write` 生成出来的，**不要手改模板**——手工改完下次生成就覆盖，两边又不一致。
三条命令够用：

```bash
python config.py                      # 看每项生效值 + 来源（env / 默认）+ 疑点警告
python config.py env-example --write  # 改了 SPECS 后重新生成模板
python config.py check-env-example    # 校验模板有没有漂移（不一致退出码 1，可挂 CI）
```

服务启动时会把同一份清单打到 journal（密钥只显示「已配置/空」）。看到 `[...] [默认]` 就说明
这项没有在 `.env` 里给值，等于写死在代码里；看到 `⚠ VISION_API_MODEL 未在 .env 显式配置`
而你又换过供应商，就是模型名没改，调下去会 400。

**两道闸**（2026-12-06 起，拦「模板漂移」和「语法错」）：

- **本地 commit 前**：`.githooks/pre-commit` 自动跑 `check-env-example` 和改动文件的语法检查。
  新克隆要启用一次（`core.hooksPath` 是本机配置，不跟着仓库走）：

  ```bash
  git config core.hooksPath .githooks
  ```

  误报时用 `git commit --no-verify` 跳过；机器上没 python 会提示后放行，不挡提交。
- **远端 push / PR**：`.github/workflows/config-check.yml` 跑同样两项（外加一次 `config.py` 解析）。
  不装依赖，十几秒跑完。PR 上红叉＝模板没重新生成，或某个 `.py` 有语法错。

**开号 / 改密**（在服务器 `<部署目录>/` 下）：
```bash
# 用强随机初始密码（勿用示例值、勿把明文写进 shell 历史——用 read 读入变量）
read -rs -p "初始密码: " P && echo
./venv/bin/python admin_create_user.py create --phone 138XXXXXXXX --nickname 小明 --password "$P"
./venv/bin/python admin_create_user.py list
read -rs -p "新密码: " P && echo
./venv/bin/python admin_create_user.py set-password --phone 138XXXXXXXX --password "$P"
unset P
```
> 密码必须 ≥8 位且含字母和数字。直接用 `--password 明文` 会留在 `~/.bash_history` 和 `ps` 输出里。

**云端视觉 API（已配置）**：阿里云百炼专属实例（OpenAI 兼容端点），模型 `qwen3-vl-plus`，密钥在服务器 `.env`。2026-11-26 实测：合成成绩表（三科分数+名次）识别全部准确。换模型/换密钥：改 `.env` 三项后 `sudo systemctl restart <服务名>`。当时选云端 API 的原因：本机 `qwen2.5-vl-7b` 约 6GB 权重，服务器只有 3.6G 内存，跑不动。

**运维**：
```bash
sudo systemctl status <服务名>
sudo journalctl -u <服务名> -f
sudo systemctl restart <服务名>
sudo nginx -t && sudo systemctl reload nginx
# 重新部署：本地打包后 scp，再 sudo bash deploy/install.sh（幂等，保留 .env）
```

**部署产物**（`deploy/`）：`install.sh` 安装脚本、`<服务名>.service` systemd unit、Nginx 配置（server + 限流两段）、`env.example` 环境变量模板、`smoke_online.py` 线上冒烟验收。

**安全说明**：当前是 HTTP 明文（无域名无法上 Let's Encrypt），密码在传输层未加密，仅限家长群小范围使用。若要正式对外开放，建议绑域名 + HTTPS。Nginx 限流：登录/重置接口 30 次/分钟（按 IP），**短信验证码接口 10 次/分钟（按 IP）**——发码按条计费，应用层只按「手机号」限频，必须靠 IP 兜底防止换号刷爆短信。

**凭据管理**：管理员初始密码不写进本仓库，也不留在服务器明文文件里。`adXXXXXX.txt` 只记录账号信息，重置密码用 `admin_create_user.py set-password`（服务端执行，见该文件内的注释）。`.env` 里的密钥（短信、视觉 API）同样只存在于服务器，权限 600。

## 怎么跑（本地开发）

```bash
# 1. 启动服务（默认只绑 127.0.0.1）
python app.py
# 浏览器打开 http://127.0.0.1:8765/

# 2.（可选）给账号造演示数据
python seed_demo.py --phone 138XXXXXXXX

# 3.（可选）把加用户体系之前的无主老数据归到自己的账号
python migrate_legacy.py --phone 138XXXXXXXX            # 预览
python migrate_legacy.py --phone 138XXXXXXXX --apply    # 执行
```

## 验收

```bash
python verify_users.py          # 本地 59 项（临时库 + 真实 HTTP）
```

覆盖：未登录拦截、注册查重、密码复杂度、登录/token、双账号数据隔离、越权改删、改密码、重置密码（短信验证码）、验证码限频/用途绑定/输错 5 次作废/用完即焚/日限、昵称显示、照片目录按用户分、登出，以及**线上开关**（注册关闭 403、云端 API 未配密钥时明确报错、meta 不泄露密钥）。

验收脚本本身有三个刻意的设计，比"能跑通"更重要：

- **临时库隔离**：`verify_users.py` 用 `tempfile.mkdtemp` 起独立 SQLite 库 + 独立上传目录，跑完不碰真实业务库。验收可以反复跑、随时跑，不会污染线上数据。
- **真实 HTTP，不是 mock**：起真实 uvicorn + `urllib` 发真实请求，走完整「Nginx→FastAPI→鉴权→DB」链路。只 mock 服务层会把鉴权链路的漏洞藏过去——早期「只改前端、后端漏校验」的坑，就是靠真实请求暴露的。
- **验收不触发真实短信**：本地跑设 `SCORE_SMS_MODE=none`；线上冒烟只用测试号段（1380000000x 等字面量），且不打印凭据。验收本身不产生短信费、不泄露任何真实手机号。

线上验收（在服务器执行）：`python3 deploy/smoke_online.py`（26 项，只用测试号、不打印凭据）。逐项复查用 `deploy/服务器内部验收清单.md`。

## AI 协作开发说明

本项目全部由**人与 AI 结对**完成，AI 负责生成与执行，人负责定方向、把关、验收。这不是"AI 一把梭"，而是把 AI 当"随时在线的结对程序员"用。

**用到的 AI 工具**：
- **WorkBuddy**（AI 编程助手）：主力，负责写代码、跑命令、部署上线、回归验收、Git 提交推送、安全审查。
- **本地大模型 Ollama**（`qwen2.5-vl-7b` 视觉 / `qwen-plus` 文本）：项目**功能本身**调用它做成绩单识别和 AI 解题——注意这是"产品能力"，不是"开发工具"。

**怎么拆任务（一个迭代的标准动作）**：
1. 先定"验收口径"再动手——比如"日期校验"先写清：必填、格式对、真实存在、留空默认当天、非法 400。
2. 把需求拆成可独立验收的小块（F1~F11 是逐条登记的功能/缺陷项），每块做完立刻跑对应验收，不攒批。
3. 每轮改动 AI 先出"改了什么 + 怎么验"，人确认后落地，避免方向跑偏。

**怎么验收（两层，缺一不可）**：
- **自动化回归**：`verify_users.py` 本地 59 项、`smoke_online.py` 线上 26 项，一条命令跑完，退出码 0/1。改完任何涉及认证/隔离/短信的代码必须全绿才能提交。
- **人工核对**：识别类功能（拍照提取）没有"标准答案"，靠人拿真实照片核对；安全类改动（越权、限流）逐条手工复测。

**AI 踩坑实录**（每条都是真实踩过、然后固化成验收/代码的坑，完整清单见 `deploy/服务器内部验收清单.md` 和提交历史）：

| 坑 | 现象 | 根因 | 修复 |
|---|---|---|---|
| **编日期（F9）** | 照片上没有日期，AI 自己造一个填进去，用户拿到的考试日期是假的 | 视觉模型倾向于"补全"缺失字段，而不是留空 | prompt 强制「识别不到就填空字符串」；代码再加 `_clean_exam_date()` 清洗，非法值一律归空 |
| **日期校验漏网（F11）** | 留空/非法日期没拦住，脏数据直接进库 | 曾"已实证未修"——只做了提示，没在接口层拒绝 | `_parse_exam_date()` + `date.fromisoformat`：留空默认当天，传了值但格式错/日期不存在直接 400 |
| **只改前端，漏后端校验** | 前端拦住了，直接调接口还是能写进去 | AI 习惯改"看得见"的前端，忽略"看不见"的接口层 | 验收用**真实 HTTP** 直连接口（非 mock），把后端校验也纳入用例，漏一条就 FAIL |
| **示例密码写进文档** | README/脚本里出现明文密码，进了 git 历史 | 写文档时图方便，直接贴了"能跑"的示例值 | 文档一律用占位符 + `read` 读入变量；历史用 `filter-repo` 改写 + 密码轮换才清干净 |

对策一句话：**这些坑不是"改完就忘"，而是每条都反向固化**——编日期→prompt+代码双层兜底，漏校验→真实 HTTP 用例，明文密码→脱敏规则写进提交纪律。让 AI 下次想犯同样的错都犯不了。

## 视觉模型（本地开发用）

本机 Ollama 需有 `qwen2.5-vl-7b` 视觉模型。实测走通的 GGUF 本地注册方式（Ollama 0.40）：

```bash
# 1. 下载两个文件（来源：modelscope.cn/bartowski/Qwen_Qwen2.5-VL-7B-Instruct-GGUF）
#    Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf（主模型，约 4.7GB）
#    mmproj-Qwen_Qwen2.5-VL-7B-Instruct-f16.gguf（视觉投影，约 1.35GB）

# 2. 写 Modelfile（关键：两条 FROM，第二条挂 mmproj 投影器）
#    FROM ./Qwen_Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf
#    FROM ./mmproj-Qwen_Qwen2.5-VL-7B-Instruct-f16.gguf
#    TEMPLATE """{{- if .System }}<|im_start|>system {{ .System }}<|im_end|>
#    {{- end }}{{- if .Prompt }}<|im_start|>user {{ if .Images }}{{ .Images }}{{ end }}{{ .Prompt }}<|im_end|>
#    {{- end }}<|im_start|>assistant {{ .Response }}<|im_end|>"""

# 3. 注册
#    ollama create qwen2.5-vl-7b -f Modelfile

# 4. 验证（ollama show 应显示 Capabilities: vision）
#    ollama show qwen2.5-vl-7b
```

注意：
- 不要用 `ADAPTER`（Ollama 0.40 已移除 LoRA adapter 支持），用**第二条 `FROM`** 挂 mmproj。
- `/api/generate` 的 `images` 参数要**纯 base64**，不要带 `data:image/...` 前缀，否则报 400（云端 OpenAI 兼容接口要的是 `data:image/...;base64,` 前缀，代码里已按后端区分）。
- 首次调用 7B 视觉模型有约 20-30 秒冷启动（加载 6GB 权重），之后会快。
- 切后端：`SCORE_VISION_BACKEND=ollama`（本地默认）或 `api`（线上，填 `.env` 三项）。

## 已知限制

- 提取准确率取决于照片清晰度，识别结果一律先人工确认再入库。
- 名次为空时不判「跌出前 N 名」警戒线 —— 见 [Issue #2](https://github.com/langman650/score-analyzer/issues/2)。
- 线上视觉 API 已接阿里云百炼 `qwen3-vl-plus`（2026-11-26），识别准确率取决于照片清晰度，识别结果一律先人工确认再入库。
- 线上已开启自助注册（手机号+短信验证码）；账号也可由管理员用 `admin_create_user.py` 预置。重置密码用短信验证码，不再有全局口令。
- 当前线上是 HTTP 明文（无域名没上 HTTPS），仅限家长群小范围使用；对外开放前建议绑域名 + HTTPS —— 见 [Issue #3](https://github.com/langman650/score-analyzer/issues/3)。
- 公网访问需在腾讯云安全组放行 TCP 8765。
- 已支持「一个账号多个孩子」（2026-12-01）：账号下可建多个学生档案，数据隔离细化到 `user_id + student_id`，跨学生不串数据。老数据在首次登录访问时自动归到默认「我的孩子」档案。

## Roadmap / Issues

后续规划与待办都在 [GitHub Issues](https://github.com/langman650/score-analyzer/issues)，按优先级：

- **安全加固**：[#3 绑域名上 HTTPS](https://github.com/langman650/score-analyzer/issues/3)（当前 HTTP 明文，密码/验证码未加密传输）
- **产品功能（P1）**：[#6 班级均分对比线](https://github.com/langman650/score-analyzer/issues/6) · [#8 知识点标签批量复核](https://github.com/langman650/score-analyzer/issues/8)
- **已完成**：[#5 多孩管理](https://github.com/langman650/score-analyzer/issues/5)（2026-12-01 上线）· [#7 错题重练](https://github.com/langman650/score-analyzer/issues/7)（2026-12-01 上线）
- **信任兑现**：[#4 数据导出备份](https://github.com/langman650/score-analyzer/issues/4)（「数据永远在家长手里」要靠可导出兑现）
- **体验优化**：[#9 导出错题本 PDF 体积偏大](https://github.com/langman650/score-analyzer/issues/9)（61 道题约 5.4MB，可再压到约 2.5MB）
- **已知缺陷**：[#1 reset 字段名误导（F7）](https://github.com/langman650/score-analyzer/issues/1) · [#2 名次为空不判警戒线](https://github.com/langman650/score-analyzer/issues/2)

## 目录

```
app.py                 FastAPI 服务（认证 + 业务接口，全部按 user_id 鉴权 + /api/meta）
auth.py                密码哈希/复杂度校验、短信验证码、session token
db.py                  SQLite 数据层（users/sessions/sms_codes + 业务表全部带 user_id）
extractor.py           多模态提取（云端 OpenAI 兼容 API / 本机 Ollama 双后端）
config.py              配置唯一出处（SPECS 登记每个可配项；env.example 由它生成；启动打印生效值+来源）
admin_create_user.py   管理员命令行开号/列账号/改密（线上关自助注册后用它）
seed_demo.py           演示数据（可指定 --phone 写到某账号）
migrate_legacy.py      老数据（user_id=0）认领到某账号
verify_users.py        本地硬验收 59 项（临时库 + 真实 HTTP）
requirements.txt       Python 依赖
static/                前端页面（登录/注册/重置浮层 + Chart.js 曲线 + 部署开关适配）
deploy/                云端部署产物（install.sh / systemd / nginx / .env 模板 / 线上冒烟）
```
