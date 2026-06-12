#!/bin/bash
# Gotify服务安装脚本
set -e

GOTIFY_VERSION="2.5.0"
INSTALL_DIR="/opt/gotify"
SERVICE_USER="gotify"

echo "=== Gotify 安装脚本 ==="
echo "版本: ${GOTIFY_VERSION}"
echo ""

# 检查root权限
if [ "$EUID" -ne 0 ]; then
    echo "请使用root权限运行此脚本"
    exit 1
fi

# 创建用户
if ! id "$SERVICE_USER" &>/dev/null; then
    echo "创建服务用户: $SERVICE_USER"
    useradd -r -s /bin/false $SERVICE_USER
fi

# 创建目录
echo "创建安装目录: $INSTALL_DIR"
mkdir -p $INSTALL_DIR
cd $INSTALL_DIR

# 下载Gotify
echo "下载Gotify..."
wget -q https://github.com/gotify/server/releases/download/v${GOTIFY_VERSION}/gotify-linux-amd64.zip -O gotify.zip
unzip -q gotify.zip
rm gotify.zip
chmod +x gotify-linux-amd64

# 创建配置文件
cat > config.yml <<EOF
server:
  listenaddr: "0.0.0.0"
  port: 8008
  ssl:
    enabled: false
  responseheaders:
    Access-Control-Allow-Origin: "*"
  stream:
    allowedorigins:
      - "*"
database:
  dialect: sqlite3
  connection: data/gotify.db
defaultuser:
  name: admin
  pass: admin
passstrength: 10
uploadedimagesdir: data/images
EOF

# 设置权限
chown -R $SERVICE_USER:$SERVICE_USER $INSTALL_DIR

# 创建systemd服务
cat > /etc/systemd/system/gotify.service <<EOF
[Unit]
Description=Gotify Server
After=network.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/gotify-linux-amd64
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# 启动服务
systemctl daemon-reload
systemctl enable gotify
systemctl start gotify

echo ""
echo "=== 安装完成 ==="
echo "服务地址: http://$(hostname -I | awk '{print $1}'):8008"
echo "默认账号: admin / admin"
echo "请立即登录并修改密码！"
echo ""
echo "查看状态: systemctl status gotify"
echo "查看日志: journalctl -u gotify -f"
