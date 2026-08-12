#!/usr/bin/env bash
# Установка и запуск логгера в одну команду: bash setup.sh
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Создан .env"
    read -rp "BOT_TOKEN (от @BotFather): " token
    read -rp "CHAT_ID (свой id или id группы): " chat
    sed -i.bak "s|^BOT_TOKEN=.*|BOT_TOKEN=${token}|" .env
    sed -i.bak "s|^CHAT_ID=.*|CHAT_ID=${chat}|" .env
    rm -f .env.bak
    echo "Токен записан в .env (файл в .gitignore, в git не попадёт)"
fi

if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    echo "Поднимаю через docker compose..."
    docker compose up -d --build
    echo "Готово. Логи: docker compose logs -f"
    exit 0
fi

echo "Docker не найден, ставлю зависимости локально..."
python3 -m venv .venv
./.venv/bin/pip install -q --upgrade pip
./.venv/bin/pip install -q -r requirements.txt

if command -v systemctl >/dev/null && [ "$(id -u)" = "0" ]; then
    cat > /etc/systemd/system/giftlogger.service <<EOF
[Unit]
Description=NFT Gift Logger
After=network.target

[Service]
WorkingDirectory=$(pwd)
ExecStart=$(pwd)/.venv/bin/python $(pwd)/main.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now giftlogger
    echo "Служба giftlogger запущена. Логи: journalctl -u giftlogger -f"
else
    echo "Запускаю в текущем терминале (Ctrl+C — стоп):"
    exec ./.venv/bin/python main.py
fi
