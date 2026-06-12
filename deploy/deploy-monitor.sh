#!/bin/bash
# B站监控服务部署脚本
set -e

PROJECT_NAME="biliapi-monitor"
INSTALL_DIR="/opt/$PROJECT_NAME"
SERVICE_USER="biliapi"
PYTHON_VERSION="3.12"

echo "=== B站监控服务部署脚本 ==="
echo ""

# 检查root权限
if [ "$EUID" -ne 0 ]; then
    echo "请使用root权限运行此脚本"
    exit 1
fi

# 创建用户
if ! id "$SERVICE_USER" &>/dev/null; then
    echo "创建服务用户: $SERVICE_USER"
    useradd -r -s /bin/bash -m $SERVICE_USER
fi

# 安装依赖
echo "安装系统依赖..."
apt update -qq
apt install -y python3-pip python3-venv git curl

# 创建安装目录
echo "创建安装目录: $INSTALL_DIR"
mkdir -p $INSTALL_DIR
cd $INSTALL_DIR

# 创建虚拟环境
echo "创建Python虚拟环境..."
python3 -m venv venv
source venv/bin/activate

# 安装Python依赖
echo "安装Python依赖..."
pip install -q --upgrade pip
pip install -q aiohttp requests

echo ""
echo "请上传以下文件到 $INSTALL_DIR:"
echo "  - bilibili-api/ (整个目录)"
echo "  - src/ (整个目录)"
echo "  - credentials/ (凭据文件)"
echo ""
echo "上传完成后按回车继续..."
read

# 安装bilibili-api
if [ -d "bilibili-api" ]; then
    echo "安装bilibili-api..."
    cd bilibili-api
    pip install -q -r requirements.txt
    cd ..
else
    echo "错误: bilibili-api目录不存在"
    exit 1
fi

# 创建目录结构
mkdir -p logs screenshots data

# 设置权限
chown -R $SERVICE_USER:$SERVICE_USER $INSTALL_DIR

# 创建systemd服务
cat > /etc/systemd/system/$PROJECT_NAME.service <<EOF
[Unit]
Description=Bilibili Topic Monitor Service
After=network.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR/src
Environment="PATH=$INSTALL_DIR/venv/bin:/usr/bin"
Environment="PYTHONPATH=$INSTALL_DIR/bilibili-api"
ExecStart=$INSTALL_DIR/venv/bin/python3 monitor-topic-user.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# 启动服务
systemctl daemon-reload
systemctl enable $PROJECT_NAME

echo ""
echo "=== 部署完成 ==="
echo "配置文件: $INSTALL_DIR/src/config.py"
echo ""
echo "启动服务: systemctl start $PROJECT_NAME"
echo "查看状态: systemctl status $PROJECT_NAME"
echo "查看日志: journalctl -u $PROJECT_NAME -f"
echo "停止服务: systemctl stop $PROJECT_NAME"
