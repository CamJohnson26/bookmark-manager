#!/bin/bash

# Usage: ./deploy.sh <destination_server> <destination_path> [env_file]
set -euo pipefail

if [ "$#" -lt 2 ]; then
    echo "Usage: $0 <destination_server> <destination_path> [env_file]" >&2
    exit 1
fi

DESTINATION_SERVER=$1
DESTINATION_PATH=$2
ENV_FILE=${3:-.env}

if [ ! -f "$ENV_FILE" ]; then
    echo "Error: Environment file $ENV_FILE not found!" >&2
    exit 1
fi

# Authenticate up front, then reuse the private socket for ssh, scp, and rsync.
SSH_DIR=$(mktemp -d "${TMPDIR:-/tmp}/bookmark-deploy.XXXXXXXX")
SSH_SOCKET="$SSH_DIR/control"
cleanup() {
    ssh -S "$SSH_SOCKET" -O exit "$DESTINATION_SERVER" >/dev/null 2>&1 || true
    rm -rf -- "$SSH_DIR"
}
trap cleanup EXIT

SSH_OPTS=(-o "ControlPath=$SSH_SOCKET" -o BatchMode=yes)
printf -v RSYNC_SSH 'ssh -o "ControlPath=%s" -o BatchMode=yes' "${SSH_SOCKET//\"/\"\"}"
printf -v REMOTE_PATH '%q' "$DESTINATION_PATH"

echo "Opening SSH connection to $DESTINATION_SERVER..."
ssh -M -N -f -S "$SSH_SOCKET" "$DESTINATION_SERVER"

echo "Transferring application files..."
ssh "${SSH_OPTS[@]}" "$DESTINATION_SERVER" "mkdir -p -- $REMOTE_PATH"
rsync -avz --protect-args --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
    --exclude '*.pyc' --exclude '.idea' --exclude '.env*' \
    -e "$RSYNC_SSH" ./ "$DESTINATION_SERVER:$DESTINATION_PATH/"
scp "${SSH_OPTS[@]}" "$ENV_FILE" "$DESTINATION_SERVER:$DESTINATION_PATH/.env"

# Keep all sudo calls on one remote terminal so they share sudo's credential cache.
# Send the script as a command, not via stdin, so sudo can read from the terminal.
REMOTE_SETUP=$(cat <<'REMOTE'
set -euo pipefail
cd -- "$1"

echo "Installing system dependencies (sudo may prompt)..."
bash setup.sh

echo "Setting up Python environment..."
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install --upgrade --force-reinstall -r requirements.txt

echo "Running headless Selenium smoke test..."
if ! timeout 60s .venv/bin/python scripts/selenium_smoke_test.py; then
    echo "Error: Headless Firefox could not start through Selenium. Check the server's Firefox and GECKODRIVER_PATH." >&2
    exit 1
fi

echo "Installing and restarting the systemd service..."
unit=$(mktemp)
trap 'rm -f -- "$unit"' EXIT
# Escape characters meaningful in a sed replacement.
path=$(printf '%s' "$PWD" | sed 's/[\&|]/\\&/g')
sed -e "s|USER_PLACEHOLDER|$(id -un)|g" -e "s|PATH_PLACEHOLDER|$path|g" bookmark-manager.service > "$unit"
sudo install -m 0644 "$unit" /etc/systemd/system/bookmark-manager.service
sudo systemctl daemon-reload
sudo systemctl enable bookmark-manager.service
sudo systemctl restart bookmark-manager.service
REMOTE
)
printf -v REMOTE_COMMAND 'bash -c %q bookmark-deploy %q' "$REMOTE_SETUP" "$DESTINATION_PATH"
ssh -t "${SSH_OPTS[@]}" "$DESTINATION_SERVER" "$REMOTE_COMMAND"

echo "Deployment completed successfully!"
echo "Check logs with: ssh $DESTINATION_SERVER 'journalctl -u bookmark-manager.service'"
