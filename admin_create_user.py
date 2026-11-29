"""管理员命令行：预置 / 管理家长账号（线上关闭自助注册后用它开号）。

用法：
  python admin_create_user.py create --phone 138XXXXXXXX --nickname 小明 --password "$P"
  python admin_create_user.py list
  python admin_create_user.py set-password --phone 138XXXXXXXX --password "$P"

注意：示例中的 138XXXXXXXX 为占位测试号，$P 为交互输入的密码（勿写进命令行历史）。

说明：
- 直接写库，不走 /api/auth/register，因此不受「关闭自助注册」开关影响。
- 密码复杂度照样校验（>=8 位 + 同时含字母和数字）；手机号做格式校验和查重。
- 脚本会读项目根 .env，线上和 Web 服务用的是同一个库（SCORE_DB_PATH）。
"""
import argparse
import sys

import auth
import db


def cmd_create(args) -> int:
    phone = args.phone.strip()
    if not auth.validate_phone(phone):
        print("手机号格式不正确（应为 11 位，1 开头）")
        return 1
    if db.get_user_by_phone(phone):
        print(f"手机号 {phone} 已存在，可用 list 查看，或用 set-password 改密码")
        return 1
    err = auth.validate_password(args.password)
    if err:
        print(err)
        return 1
    nickname = args.nickname.strip()
    if not nickname or len(nickname) > 20:
        print("昵称不能为空且最长 20 个字符")
        return 1
    uid = db.create_user(phone, auth.hash_password(args.password), nickname)
    if uid is None:
        print("创建失败（手机号可能已被占用）")
        return 1
    print(f"已创建：id={uid} 手机号={phone} 昵称={nickname}")
    print("把初始密码私下告知家长，建议家长登录后自行修改密码。")
    return 0


def cmd_list(args) -> int:
    with db._db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id, phone, nickname, created_at FROM users ORDER BY id")]
    if not rows:
        print("暂无账号")
        return 0
    print(f"共 {len(rows)} 个账号：")
    for r in rows:
        print(f"  id={r['id']:<4} {r['phone']}  {r['nickname']}  {r['created_at']}")
    return 0


def cmd_set_password(args) -> int:
    phone = args.phone.strip()
    user = db.get_user_by_phone(phone)
    if not user:
        print(f"手机号 {phone} 未注册")
        return 1
    err = auth.validate_password(args.password)
    if err:
        print(err)
        return 1
    db.update_password(user["id"], auth.hash_password(args.password))
    print(f"已重置 {user['nickname']}({phone}) 的密码")
    return 0


def main() -> int:
    db.init_db()
    ap = argparse.ArgumentParser(description="家长账号管理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("create", help="创建账号")
    p.add_argument("--phone", required=True)
    p.add_argument("--nickname", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("list", help="列出账号")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("set-password", help="重置某账号密码")
    p.add_argument("--phone", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_set_password)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
