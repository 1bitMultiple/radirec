#!/usr/bin/env bash
# Raspberry Pi 側のインストール処理（deploy.sh から呼ばれる）
set -euo pipefail

readonly APP_DIR="$HOME/radirec"
readonly CONFIG="$HOME/.config/radirec/config.toml"
readonly SERVICE="radirec@$USER"
readonly REBOOT_TIMER="radirec-reboot@$USER.timer"
readonly SYSTEMD_DIR="/etc/systemd/system"
readonly IDLE_WINDOW_MIN=5

SKIP_TESTS=0
RESTART=1
FORCE=0

for arg in "$@"; do
  case "$arg" in
    --skip-tests) SKIP_TESTS=1 ;;
    --no-restart) RESTART=0 ;;
    --force-restart) FORCE=1 ;;
    *) echo "不明なオプション: $arg" >&2; exit 2 ;;
  esac
done

log() { printf '\033[1;32m  -> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m  !! %s\033[0m\n' "$*"; }

cd "$APP_DIR"

for cmd in ffmpeg rclone python3; do
  command -v "$cmd" >/dev/null || warn "$cmd が見つかりません（sudo apt install -y $cmd）"
done

if [[ ! -x .venv/bin/python ]]; then
  log "仮想環境を作成"
  python3 -m venv .venv
fi
log "パッケージをインストール"
.venv/bin/pip install -q -e '.[dev]'

if ((SKIP_TESTS == 0)); then
  log "テスト実行"
  .venv/bin/python -m pytest -q -p no:cacheprovider
fi

if [[ ! -f "$CONFIG" ]]; then
  mkdir -p "$(dirname "$CONFIG")"
  install -m 600 config.example.toml "$CONFIG"
  warn "設定ファイルを作成しました。編集してから再実行してください: nano $CONFIG"
  exit 0
fi
if [[ "$(stat -c %a "$CONFIG")" != "600" ]]; then
  chmod 600 "$CONFIG"
  log "設定ファイルの権限を 600 にしました"
fi

units_changed=0
for unit in systemd/*.service systemd/*.timer; do
  dest="$SYSTEMD_DIR/$(basename "$unit")"
  if ! cmp -s "$unit" "$dest"; then
    log "systemd ユニットを更新: $(basename "$unit")"
    sudo install -m 644 "$unit" "$dest"
    units_changed=1
  fi
done
if ((units_changed)); then
  sudo systemctl daemon-reload
fi
sudo systemctl enable --quiet "$SERVICE"
sudo systemctl enable --quiet --now "$REBOOT_TIMER"

if ((RESTART == 0)); then
  log "サービスの再起動を省略しました"
elif ((FORCE)) || .venv/bin/radirec idle-check --window-min "$IDLE_WINDOW_MIN"; then
  log "$SERVICE を再起動"
  sudo systemctl restart "$SERVICE"
  sleep 3
else
  warn "録音中または ${IDLE_WINDOW_MIN} 分以内に録音があるため再起動を見送りました"
  warn "後で実行: sudo systemctl restart $SERVICE（または ./deploy.sh --force-restart）"
fi

systemctl --no-pager --lines=5 status "$SERVICE" || true
systemctl --no-pager list-timers "$REBOOT_TIMER" || true
