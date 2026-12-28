#!/usr/bin/env bash
# Mac から Raspberry Pi へ radirec をデプロイする
#   ./deploy.sh [オプション] [ホスト]
set -euo pipefail

readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly REMOTE_DIR="radirec"   # Pi のホームからの相対パス

HOST="pi-radiko"
SKIP_LOCAL_TESTS=0
REMOTE_ARGS=()

usage() {
  cat <<'EOF'
使い方: ./deploy.sh [オプション] [ホスト]
  ホスト            ssh 接続先（既定: pi-radiko）
  --skip-tests      Mac・Pi 両方のテストを省略
  --no-restart      サービスを再起動しない
  --force-restart   録音中でも再起動する（録音は再起動後に続きから再開）
  -h, --help        このヘルプ
EOF
}

while (($#)); do
  case "$1" in
    --skip-tests) SKIP_LOCAL_TESTS=1; REMOTE_ARGS+=("--skip-tests") ;;
    --no-restart | --force-restart) REMOTE_ARGS+=("$1") ;;
    -h | --help) usage; exit 0 ;;
    -*) echo "不明なオプション: $1" >&2; usage >&2; exit 2 ;;
    *) HOST="$1" ;;
  esac
  shift
done

log() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }

if ((SKIP_LOCAL_TESTS == 0)); then
  if [[ -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
    log "Mac でテスト実行"
    (cd "$SCRIPT_DIR" && .venv/bin/python -m pytest -q -p no:cacheprovider)
  else
    log "Mac に .venv がないためローカルテストを省略"
  fi
fi

log "$HOST:~/$REMOTE_DIR/ へ転送"
rsync -az --itemize-changes \
  --exclude .venv --exclude __pycache__ --exclude '*.egg-info' --exclude .coverage \
  --exclude .claude --exclude .pytest_cache --exclude work/ \
  --exclude '*.db' --exclude '*.sqlite' --exclude config.toml \
  "$SCRIPT_DIR/" "$HOST:$REMOTE_DIR/"

log "$HOST でインストール"
# -t: sudo のパスワード入力のため端末を割り当てる
ssh -t "$HOST" "bash ~/$REMOTE_DIR/scripts/remote_install.sh ${REMOTE_ARGS[*]:-}"

log "完了"
