"""把老数据（user_id=0 的无主数据）归到某个账号。

加用户体系之后，之前单机版建的考试/成绩/错题默认 user_id=0，任何账号都看不到，
避免老数据串给新注册的人。确认要把这些数据归到自己账号时跑一次：

    python migrate_legacy.py --phone 138XXXXXXXX          # 查看会迁多少
    python migrate_legacy.py --phone 138XXXXXXXX --apply  # 真迁

手机号必须是已注册账号。
"""
import argparse
import sys

import db


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phone", required=True, help="目标账号手机号（须已注册）")
    ap.add_argument("--apply", action="store_true", help="真正写入；不加只预览")
    args = ap.parse_args()

    db.init_db()
    user = db.get_user_by_phone(args.phone.strip())
    if not user:
        print(f"手机号 {args.phone} 尚未注册，先在页面注册再迁。")
        return 1

    with db._db() as c:
        counts = {}
        for table in ("exams", "scores", "mistakes"):
            counts[table] = c.execute(
                f"SELECT COUNT(*) FROM {table} WHERE user_id=0").fetchone()[0]

    print(f"目标账号：{user['nickname']}（id={user['id']}，{user['phone']}）")
    print(f"无主数据：考试 {counts['exams']} 场 / 成绩 {counts['scores']} 条 / 错题 {counts['mistakes']} 条")
    if not args.apply:
        print("预览模式，未写入。确认无误后加 --apply 执行。")
        return 0

    moved = db.migrate_legacy_data(user["id"])
    print("已迁移：" + " / ".join(f"{k} {v} 条" for k, v in moved.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
