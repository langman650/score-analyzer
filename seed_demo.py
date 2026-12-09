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
mistakes = {
    "数学": [
        ("3", "解一元二次方程 x²-5x+6=0", "x=2", "计算错误", "一元二次方程"),
        ("5", "化简分式 (x²-1)/(x-1)", "x+1", "审题失误", "分式运算"),
        ("8", "求二次函数顶点", "（空）", "空白", "二次函数"),
        ("12", "证明三角形全等", "错用SAS", "概念不清", "三角形全等"),
    ],
    "英语": [
        ("1", "完形填空第2空", "选B", "概念不清", "动词时态"),
        ("4", "阅读理解第3题", "选C", "审题失误", "阅读理解"),
    ],
}
for subj, items in mistakes.items():
    for qno, qtext, ans, etype, kp in items:
        db.add_mistakes(user_id, SID, exam_ids[-1], subj, [{
            "question_no": qno, "question_text": qtext, "student_answer": ans,
            "error_type": etype, "knowledge_point": kp}], status="confirmed")

print("演示数据已写入（user_id=%d）：" % user_id)
print("  考试：", [e["name"] for e in db.list_exams(user_id, SID)])
print("  成绩条数：", len(db.list_scores(user_id, SID)))
print("  错题条数：", len(db.list_mistakes(user_id, SID)))
print("  薄弱点：", db.weak_points(user_id, SID))
