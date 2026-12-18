#!/usr/bin/env bash
# 在服务器上执行：sudo bash deploy/install.sh
# 幂等：可重复运行。只碰部署目录和 Nginx 的本项目配置，
# 不修改旧项目目录、旧项目 service 或 80 端口的旧项目 server。
# 部署目录/服务名/属主用户名从环境变量读取，执行前：
#   export SCORE_APP_DIR=<部署目录> SCORE_SERVICE=<服务名> SCORE_OWNER=<用户>
set -euo pipefail

APP="${SCORE_APP_DIR:?请先 export SCORE_APP_DIR=<部署目录>}"
SERVICE="${SCORE_SERVICE:?请先 export SCORE_SERVICE=<服务名>}"
OWNER="${SCORE_OWNER:?请先 export SCORE_OWNER=<用户>}"

echo "=== [1/6] 目录与权限 ==="
mkdir -p "$APP/data/uploads" "$APP/static"
chown -R "$OWNER":"$OWNER" "$APP"
chmod 755 "$APP"

echo "=== [2/6] Python venv + 依赖 ==="
if [ ! -x "$APP/venv/bin/python" ]; then
  python3 -m venv "$APP/venv"
fi
"$APP/venv/bin/pip" install --quiet --upgrade pip
"$APP/venv/bin/pip" install --quiet -r "$APP/requirements.txt"
chown -R "$OWNER":"$OWNER" "$APP/venv"

echo "=== [3/6] .env（首次生成，已存在则保留）==="
if [ ! -f "$APP/.env" ]; then
  sed -e "s|<部署目录>|$APP|g" \
      -e "s|<数据文件名>|scores.db|g" \
      -e "s|<上传目录名>|uploads|g" \
      "$APP/deploy/env.example" > "$APP/.env"
  echo "  已生成 .env；短信和视觉 API 密钥需按模板填写后重启服务"
else
  echo "  .env 已存在，保留原配置"
fi
chown "$OWNER":"$OWNER" "$APP/.env"
chmod 600 "$APP/.env"

echo "=== [4/6] systemd ==="
sed "s|<用户>|$OWNER|g; s|<部署目录>|$APP|g" "$APP/deploy/$SERVICE.service" > "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null

echo "=== [5/6] Nginx（独立端口）==="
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
