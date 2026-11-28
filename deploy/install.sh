#!/usr/bin/env bash
# 在服务器上执行：sudo bash deploy/install.sh
# 幂等：可重复运行。只碰 /opt/score-analyzer 和 Nginx 的 score 相关配置，
# 不修改 /opt/reconcile-agent、reconcile-web.service 或 80 端口的 reconcile server。
set -euo pipefail

APP=/opt/score-analyzer
SERVICE=score-web

echo "=== [1/6] 目录与权限 ==="
mkdir -p "$APP/data/uploads" "$APP/static"
chown -R ubuntu:ubuntu "$APP"
chmod 755 "$APP"

echo "=== [2/6] Python venv + 依赖 ==="
if [ ! -x "$APP/venv/bin/python" ]; then
  python3 -m venv "$APP/venv"
fi
"$APP/venv/bin/pip" install --quiet --upgrade pip
"$APP/venv/bin/pip" install --quiet -r "$APP/requirements.txt"
chown -R ubuntu:ubuntu "$APP/venv"

echo "=== [3/6] .env（首次生成，已存在则保留）==="
if [ ! -f "$APP/.env" ]; then
  cp "$APP/deploy/env.example" "$APP/.env"
  echo "  已生成 .env；短信和视觉 API 密钥需按模板填写后重启服务"
else
  echo "  .env 已存在，保留原配置"
fi
chown ubuntu:ubuntu "$APP/.env"
chmod 600 "$APP/.env"

echo "=== [4/6] systemd ==="
cp "$APP/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null

echo "=== [5/6] Nginx（独立 8765 端口）==="
cp "$APP/deploy/nginx-score-limit.conf" /etc/nginx/conf.d/score-limit.conf
cp "$APP/deploy/nginx-score.conf" /etc/nginx/sites-available/score
ln -sfn /etc/nginx/sites-available/score /etc/nginx/sites-enabled/score
nginx -t

echo "=== [6/6] 启动并重载 ==="
systemctl restart "$SERVICE"
systemctl reload nginx
sleep 2
systemctl is-active "$SERVICE"
echo "--- 本机直连后端 ---"
curl -s http://127.0.0.1:8766/api/meta; echo
echo "--- 经 Nginx 8765 ---"
curl -s http://127.0.0.1:8765/api/meta; echo
echo "=== 完成 ==="
echo "查看日志： journalctl -u $SERVICE -f"
echo "查看配置键： sudo cut -d= -f1 $APP/.env | grep -v '^#\|^$'"
