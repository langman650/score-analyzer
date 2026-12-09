"""造演示数据：不用拍照就能先看曲线/薄弱点效果。

用法：
  python seed_demo.py --phone 138XXXXXXXX    # 数据写到指定账号（推荐，须已注册）
  python seed_demo.py                        # 不指定账号 -> 写成无主数据(user_id=0)，
                                             # 谁都看不到，需要 migrate_legacy.py 认领
"""
import argparse
import sys

import db

db.init_db()

ap = argparse.ArgumentParser()
ap.add_argument("--phone", default="", help="写到哪个账号（手机号，须已注册）")
args = ap.parse_args()

user_id = 0
if args.phone:
    u = db.get_user_by_phone(args.phone.strip())
    if not u:
        print(f"手机号 {args.phone} 尚未注册，先开页面注册再跑本脚本。")
        sys.exit(1)
    user_id = u["id"]
else:
    print("未指定 --phone：数据写成无主数据（user_id=0），任何账号都看不到；")
    print("要归到某账号请用：python migrate_legacy.py --phone <手机号> --apply\n")

# 多学生档案后，所有业务表都带 student_id；演示数据统一写到默认档案（student_id=0 =「我的孩子」）
SID = 0

if db.list_exams(user_id, SID):
    print(f"user_id={user_id} 已有 {len(db.list_exams(user_id, SID))} 场考试，不再重复造演示数据。")
    print("（要重造请先清库，或换一个账号）")
    sys.exit(0)

# 三个考试，语数英三科
exams = [
    ("初二上第一次月考", "2026-09-20", ""),
    ("初二上期中", "2026-10-28", ""),
    ("初二上第二次月考", "2026-11-20", ""),
]
exam_ids = [db.add_exam(user_id, SID, n, d, note) for n, d, note in exams]

# (subject, score, full, rank, rank_total)
scores = [
    ("语文", [ (88,120,35,52), (95,120,20,52), (72,120,58,52) ]),
    ("数学", [ (105,120,12,52), (112,120,8,52),  (89,120,30,52) ]),
    ("英语", [ (55,100,48,52), (61,100,44,52),  (47,100,60,52) ]),
]

for subj, seq in scores:
    for eid, (s, f, r, rt) in zip(exam_ids, seq):
        db.upsert_scores(user_id, SID, eid, [{"subject": subj, "score": s, "full_score": f,
                                              "rank": r, "rank_total": rt}])

# 错题（直接 confirmed，演示薄弱点统计）
# (题号, 题目, 学生答案, 错因, 知识点, 正确答案, 解题过程)
mistakes = {
    "数学": [
        ("3", "解一元二次方程 x²-5x+6=0", "x=2", "计算错误", "一元二次方程",
         "x=2 或 x=3",
         "因式分解：x²-5x+6=(x-2)(x-3)=0，得 x=2 或 x=3。学生只写了 x=2，漏了 x=3 这个根。"),
        ("5", "化简分式 (x²-1)/(x-1)", "x+1", "审题失误", "分式运算",
         "x+1（x≠1）",
         "x²-1=(x-1)(x+1)，约去 (x-1) 得 x+1，但需注明 x≠1（分母不为零）。学生漏写了定义域限制。"),
        ("8", "求二次函数 y=x²-4x+3 的顶点坐标", "（空）", "空白", "二次函数",
         "顶点 (2, -1)",
         "配方法：y=(x-2)²-1，顶点为 (2, -1)。也可用顶点公式 x=-b/2a=2，再代入求 y。"),
        ("12", "证明：两三角形满足两边及其夹角对应相等，则全等", "错用SAS", "概念不清", "三角形全等",
         "用 SAS 判定定理",
         "两边及其夹角对应相等的两个三角形全等（SAS）。学生误把「夹角」写成「任意角」，条件不成立。"),
    ],
    "英语": [
        ("1", "完形填空第2空：She ___ to school every day.", "选B(go)", "概念不清", "动词时态",
         "goes",
         "主语 She 为第三人称单数，一般现在时动词加 -s，故用 goes。"),
        ("4", "阅读理解第3题：The word \"it\" refers to ___", "选C", "审题失误", "阅读理解",
         "选 A（前一句的主语 the plan）",
         "代词 it 指代前一句出现的主语 the plan，需回到原文定位，不能凭语感猜。"),
    ],
}
for subj, items in mistakes.items():
    for qno, qtext, ans, etype, kp, correct, solution in items:
        db.add_mistakes(user_id, SID, exam_ids[-1], subj, [{
            "question_no": qno, "question_text": qtext, "student_answer": ans,
            "error_type": etype, "knowledge_point": kp,
            "correct_answer": correct, "solution": solution}], status="confirmed")

print("演示数据已写入（user_id=%d）：" % user_id)
print("  考试：", [e["name"] for e in db.list_exams(user_id, SID)])
print("  成绩条数：", len(db.list_scores(user_id, SID)))
print("  错题条数：", len(db.list_mistakes(user_id, SID)))
print("  薄弱点：", db.weak_points(user_id, SID))
