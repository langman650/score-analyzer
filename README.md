# 启程 · 成绩分析

给家长用的孩子成绩分析工具：拍成绩表 / 试卷照片，自动提取成绩与错题，生成成绩曲线、错题本和薄弱点分析。

**一个账号可以建多个孩子档案，每个孩子的成绩和错题各自独立；不同账号之间的数据完全隔离，谁也别想看到别人的孩子。** 数据层强制带 `user_id + student_id`，多孩子家庭切换档案即可，不需要一人开一个号。

> 命名说明：产品名是 **启程**，仓库名沿用早期的 `score-analyzer`（`pip` 里的包名、部署脚本里的目录名也是它），指的都是同一个东西。

> ⚠️ **安全提示**：当前演示环境是 HTTP 明文，**请勿上传真实姓名、学校、班级、真实分数等敏感信息**，用脱敏或示例数据体验即可。正式使用请按 [docs/云端部署.md](docs/云端部署.md) 绑域名并启用 HTTPS，见 [Issue #3](https://github.com/langman650/score-analyzer/issues/3)。

本地开发版跑 `127.0.0.1:8765`（默认本机 Ollama 视觉模型）；云端版独立部署在服务器，走云端视觉 API，详见 [docs/云端部署.md](docs/云端部署.md)。

## 界面预览

**成绩曲线** —— 双轴曲线（绝对分 + 得分率），两条红色警戒线（得分率 < 50%、名次跌出前 N 名）

![成绩曲线](docs/screenshots/home.png)

**错题详情** —— 题目原图 + 你的答案 / 正确答案对比 + 错因 + 解题过程，复习用

![错题详情](docs/screenshots/mistake-detail.png)

**薄弱点** —— 按知识点汇总错题，定位最该补的地方

![薄弱点](docs/screenshots/weak.png)

## 功能一览

| 功能 | 一句话 |
| --- | --- |
| **成绩曲线** | 拍成绩表 → 多模态提取 → 双轴曲线 + 红色警戒线 |
| **错题整理** | 拍试卷 + 答题卡 → 提取错题 → 错因归类 + 薄弱点统计 + 导出 PDF |
| **多孩子档案** | 一个账号多个孩子，数据按 `user_id + student_id` 隔离 |
| **用户体系** | 手机号注册 / 登录 / 短信验证码重置，数据强制按用户隔离 |

核心设计取舍见 [docs/开发协作与踩坑.md](docs/开发协作与踩坑.md)：**工程性优先于功能堆料**——识别错一道题只是重拍，串了一个孩子的成绩就是事故。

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
static/                前端页面（Chart.js 曲线 + 部署开关适配）
deploy/                云端部署产物（install.sh / systemd / nginx / .env 模板 / 线上冒烟）
docs/                  功能详解 / 用户与安全 / 多孩子隔离 / 云端部署 / 开发协作 / 视觉模型
```

## 更多文档

- [docs/功能详解.md](docs/功能详解.md) —— 各功能完整说明
- [docs/用户与安全.md](docs/用户与安全.md) —— 账号 / 短信验证码 / 密码复杂度 / 数据隔离
- [docs/多孩子账号与数据隔离.md](docs/多孩子账号与数据隔离.md) —— 一账号多孩子的隔离模型、越权拦截、真踩过的坑
- [docs/云端部署.md](docs/云端部署.md) —— 线上部署、运维、凭据管理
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
- 名次为空时不判「跌出前 N 名」警戒线 —— 见 [Issue #2](https://github.com/langman650/score-analyzer/issues/2)。
- 当前线上是 HTTP 明文（没绑域名，暂未上 HTTPS），**请勿上传真实成绩和个人身份信息**，仅限家庭内部试用 —— 见 [Issue #3](https://github.com/langman650/score-analyzer/issues/3)。
