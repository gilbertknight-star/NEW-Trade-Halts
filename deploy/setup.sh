#!/bin/bash
# setup.sh — One-command server setup for halt-strategy
# Run as root on the DigitalOcean droplet:
#   bash deploy/setup.sh

set -e
REPO_DIR="/root/halt-strategy"
VENV_DIR="$REPO_DIR/venv"

echo "=== Setting up halt-strategy ==="

# 1. Clone / pull repo
if [ -d "$REPO_DIR/.git" ]; then
    echo "Pulling latest..."
    cd "$REPO_DIR" && git pull
else
    echo "Cloning repo..."
    git clone https://github.com/gilbertknight-star/NEW-Trade-Halts.git "$REPO_DIR"
    cd "$REPO_DIR"
fi

# 2. Python venv
python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install --upgrade pip
"$VENV_DIR/bin/pip" install -r requirements.txt

# 3. .env file (user must fill in)
if [ ! -f "$REPO_DIR/.env" ]; then
    cp "$REPO_DIR/.env.example" "$REPO_DIR/.env"
    echo ""
    echo "IMPORTANT: Edit $REPO_DIR/.env with your API keys before starting services"
    echo ""
fi

# 4. Data directories
mkdir -p "$REPO_DIR/data/bars" "$REPO_DIR/data/events" \
         "$REPO_DIR/data/raw" "$REPO_DIR/logs" "$REPO_DIR/reports"

# 5. Install systemd services
cp "$REPO_DIR/deploy"/*.service /etc/systemd/system/
cp "$REPO_DIR/deploy"/*.timer   /etc/systemd/system/ 2>/dev/null || true
systemctl daemon-reload

echo ""
echo "=== Setup complete ==="
echo "Next steps:"
echo "  1. Edit /root/halt-strategy/.env"
echo "  2. Drop NASDAQ halt CSV into /root/halt-strategy/data/raw/"
echo "  3. Run historical backfill:"
echo "     cd /root/halt-strategy && venv/bin/python -m pipeline.scheduler --start 2025-06-01 --end 2026-06-04"
echo "  4. Start services:"
echo "     systemctl enable --now halt-trader pipeline-nightly.timer"
