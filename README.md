# 启程 · 成绩分析

给家长和中小型教培机构用的成绩分析工具：拍成绩表 / 试卷照片，自动提取成绩与错题，生成成绩曲线、错题本和薄弱点分析。

**一个账号可以建多个孩子档案，每个孩子的成绩和错题各自独立；不同账号之间的数据完全隔离，谁也别想看到别人的孩子。** 数据层强制带 `user_id + student_id`，多孩子家庭切换档案即可，不需要一人开一个号。

目前 5 个家庭在真实使用（真实成绩单、真实错题，不是演示数据）。机构版（多租户 + 班级）已在同一套数据层上跑通，见下文。

> 命名说明：产品名是 **启程**，仓库名沿用早期的 `score-analyzer`（`pip` 里的包名、部署脚本里的目录名也是它），指的都是同一个东西。

> ⚠️ **安全提示**：当前线上还是 HTTP 明文，**请勿上传真实姓名、学校、班级、真实分数等敏感信息**，用脱敏或示例数据体验即可。正式使用请按 [docs/云端部署.md](docs/云端部署.md) 绑域名并启用 HTTPS，见 [Issue #3](https://github.com/langman650/score-analyzer/issues/3)。

本地开发版跑 `127.0.0.1:8765`（默认本机 Ollama 视觉模型）；云端版独立部署在服务器，走云端视觉 API，详见 [docs/云端部署.md](docs/云端部署.md)。

## 界面预览

**成绩曲线** —— 双轴曲线（绝对分 + 得分率），两条红色警戒线（得分率 < 50%、名次跌出前 N 名）

![成绩曲线](docs/screenshots/home.png)

**错题详情** —— 题目原图 + 你的答案 / 正确答案对比 + 错因 + 解题过程，复习用

![错题详情](docs/screenshots/mistake-detail.png)

**薄弱点** —— 按知识点汇总错题，定位最该补的地方

![薄弱点](docs/screenshots/weak.png)

## 机构版（To B）

同一套提取与曲线能力，外面加了一层多租户：**机构 → 成员 → 班级 → 学员**。

| 表 | 作用 |
| --- | --- |
| `orgs` | 机构，`owner_user_id` 指向创建者 |
| `org_members` | 机构成员，`role` 分 owner / admin / teacher 三级，`UNIQUE(org_id, user_id)` |
| `org_students` | 机构级学员档案 |
| `classes` | 班级 |
| `class_students` | 班级与学员的多对多关联 |

这里有一个业务上的取舍值得说：**学员是机构级实体，不挂在班级下面。**

教培场景里一个孩子经常同时上数学班和英语班。如果把学员直接挂在班下，同一个人会有两份互不相干的档案，看板永远算不出这个孩子的全科情况，退班重进还会变成两个人。所以学员挂在机构，班级只是他和这门课之间的一条关系（`class_students`）。

接口层面已经把 To B 的骨架铺完了：

- `GET /api/classes/{id}/dashboard` —— 班级看板：学生数、错因分布、薄弱点 TOP10、成绩分布
- `POST /api/classes/{id}/import-scores` + `GET .../scores-template` —— 下载 CSV 模板，填完批量导入，不用一个个敲
- `/api/orgs/{id}/members/*` —— 成员增删与角色调整（owner > admin > teacher；建班、管成员只对 owner / admin 开放，teacher 只能录数据）
- 所有班级数据都要过 `_require_class_member`，非本机构成员在接口层直接拦掉

前端是 `static/tob.html` + `tob.js`，和 C 端共用同一套后端，不重复实现提取与曲线。

## 功能一览

| 功能 | 一句话 |
| --- | --- |
| **成绩曲线** | 拍成绩表 → 多模态提取 → 双轴曲线 + 红色警戒线 |
| **错题整理** | 拍试卷 + 答题卡 → 提取错题 → 错因归类 + 薄弱点统计 + 导出 PDF |
| **多孩子档案** | 一个账号多个孩子，数据按 `user_id + student_id` 隔离 |
| **机构版** | 多租户 + 班级看板 + 成绩批量导入 + 成员角色 |
| **用户体系** | 手机号注册 / 登录 / 短信验证码重置，数据强制按用户隔离 |

核心设计取舍见 [docs/开发协作与踩坑.md](docs/开发协作与踩坑.md)：**工程性优先于功能堆料**——识别错一道题只是重拍，串了一个孩子的成绩就是事故。

## 技术取舍

三个决定，当时都是"选小的"，现在回看也没后悔：

- **SQLite，不上 MySQL。** 单机部署、读多写少，一个机构撑死几千条成绩。备份就是拷 `scores.db` 一个文件，校长自己都能拷走。MySQL 能换来的并发能力这里用不上，运维成本倒是实打实的。
- **原生 JS，不上 Vue / React。** 没有构建链，手机浏览器打开就能用，改一行刷新即生效，部署不用 `node_modules`。代价是代码只能靠约定组织，`static/app.js` 已经 100KB——**这基本是它的上限了**，再长下去该拆。
- **提取结果一律人工确认后才入库。** 不给"自动入库"这个开关。识别错一道题只是重拍一次，串了一个孩子的成绩就是事故。

## 怎么跑（本地开发）

```bash
pip install -r requirements.txt
python app.py                 # 默认只绑 127.0.0.1:8765

# 造演示数据（先注册账号，再指定手机号）
python seed_demo.py --phone 138XXXXXXXX
```

## 验收

```bash
python verify_users.py          # 本地 88 项（临时库 + 真实 HTTP），一条命令退出码 0/1
python verify_judge_rules.py    # 错因验收三层（空白短路/计算题短路/evidence·confidence）20 项
python eval_judge.py            # 错因判题标注集评测（一致率 + 混淆矩阵，读 eval_dataset.jsonl）
python eval_regression.py       # 双跑 diff 清单 + 带版本回归日志（eval_runs/，改提示词/换模型后跑）
```

线上冒烟 `python3 deploy/smoke_online.py`（24 项检查）。详细验收口径与设计见 [docs/开发协作与踩坑.md](docs/开发协作与踩坑.md)。

### 错因判题：能不问模型就不问模型

错因判定最容易犯的错，是拿模型当判官。实际做法是三层往下漏：

1. **空白短路** —— 学生答案是空，错因直接定「空白」，不调模型。
2. **计算题短路** —— 能在本地复算的纯算式，本地算一遍就知道对错，不调模型。
3. **evidence + confidence** —— 真需要模型的题，要求先给证据（指出题目里哪一步出了问题）再给结论；置信度不够的一律标成「待人工确认」，宁可空着也不硬猜。

`eval_judge.py` 对标注集输出整体一致率 + 错因混淆矩阵（只统计双方都判错的题，看错在哪一类）；`eval_regression.py` 做双跑 diff，改提示词或换模型后能直接看出哪几条翻转了。

**当前标注集只有 5 条，跑出来 5/5 全一致——这个数字没有统计意义**，只说明链路通、短路没误伤。标注集扩容是第一优先级，扩到上百条之前，这里的数字都不该被当成质量结论。

## 目录

```
app.py                 FastAPI 服务（认证 + 业务接口，全部按 user_id + student_id 鉴权）
auth.py                密码哈希/复杂度校验、短信验证码、session token
db.py                  SQLite 数据层（users/sessions/sms_codes + 业务表全部带 user_id）
extractor.py           多模态提取（云端 OpenAI 兼容 API / 本机 Ollama 双后端）
config.py              配置唯一出处（SPECS 登记每个可配项；env.example 由它生成）
admin_create_user.py   管理员命令行开号/列账号/改密
seed_demo.py           演示数据（可指定 --phone 写到某账号）
migrate_legacy.py      老数据（user_id=0）认领到某账号
verify_users.py        本地硬验收 88 项
verify_judge_rules.py  错因验收三层规则兜底验收（20 项，不调模型）
eval_judge.py          错因判题标注集评测（一致率 + 混淆矩阵）
eval_regression.py     双跑 diff 清单 + 带版本回归日志（eval_runs/，双跑翻转分桶 + 版本指纹）
eval_dataset.jsonl     错因判题标注集（每行一题，跑本地短路）
static/                前端页面（index.html C 端 / tob.html 机构版 / app.js / tob.js / Chart.js）
deploy/                云端部署产物（install.sh / systemd / nginx / .env 模板 / 线上冒烟）
docs/                  功能详解 / 用户与安全 / 多孩子隔离 / 云端部署 / 开发协作 / 视觉模型
```

## 更多文档

- [docs/功能详解.md](docs/功能详解.md) —— 各功能完整说明
- [docs/用户与安全.md](docs/用户与安全.md) —— 账号 / 短信验证码 / 密码复杂度 / 数据隔离
- [docs/多孩子账号与数据隔离.md](docs/多孩子账号与数据隔离.md) —— 一账号多孩子的隔离模型、越权拦截、真踩过的坑
- [docs/云端部署.md](docs/云端部署.md) —— 线上部署、运维、凭据管理
- [docs/上线HTTPS.md](docs/上线HTTPS.md) —— 备案期间的过渡措施、备案通过后的证书上线步骤
- [docs/开发协作与踩坑.md](docs/开发协作与踩坑.md) —— 人与 AI 结对协作、踩坑实录、验收设计
- [docs/视觉模型.md](docs/视觉模型.md) —— 本机 Ollama 视觉模型配置

## Roadmap / Issues

后续规划与待办都在 [GitHub Issues](https://github.com/langman650/score-analyzer/issues)，按优先级：

- **安全加固**：[#3 绑域名上 HTTPS](https://github.com/langman650/score-analyzer/issues/3)
- **产品功能（P1）**：[#6 班级均分对比线](https://github.com/langman650/score-analyzer/issues/6) · [#8 知识点标签批量复核](https://github.com/langman650/score-analyzer/issues/8)
- **信任兑现**：[#4 数据导出备份](https://github.com/langman650/score-analyzer/issues/4)
- **体验优化**：[#9 导出错题本 PDF 体积偏大](https://github.com/langman650/score-analyzer/issues/9)

## 已知限制

- 提取准确率取决于照片清晰度，识别结果一律先人工确认再入库。
- 错因评测标注集只有 5 条，一致率不构成质量结论（见上文「错因判题」）。
- 机构版的角色只做到 owner / admin / teacher 三级功能分级，还没细到「teacher 只能看自己带的班」——目前同机构内 teacher 能看到全部班级。
- 名次为空时不判「跌出前 N 名」警戒线 —— 见 [Issue #2](https://github.com/langman650/score-analyzer/issues/2)。
- 当前线上是 HTTP 明文（没绑域名，暂未上 HTTPS），这是必须先解决的问题 —— 见 [Issue #3](https://github.com/langman650/score-analyzer/issues/3)。
