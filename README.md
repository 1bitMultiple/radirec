# radirec

radiko / NHK らじる★らじる のライブ放送を自動録音し、番組情報のタグを付けて Google ドライブへ保存するツールです。
Raspberry Pi での常駐運用を想定しており、Slack から番組表の確認・検索・録音予約ができます。

## 主な機能

- **録音**: radiko（プレミアムのエリアフリー対応）と らじる★らじる（NHK AM / NHK FM）を ffmpeg で録音
  - 配信が途切れた場合は再接続し、分割されたファイルを結合
- **タグ付け**: 番組名・出演者・放送日・番組画像（カバーアート）を m4a に書き込み
- **保存**: rclone で Google ドライブへ移動。失敗したファイルはローカルに残し自動で再送
- **自動予約**: キーワード（番組名・出演者・番組タグの部分一致、局の限定も可）で 1 週間先まで自動予約
- **Slack 操作**: 番組表・検索・予約・取消・キーワード管理。毎日決まった時刻に翌日の録音予定を通知
- **他エリアの番組表**: radiko プレミアム会員なら、全国のエリア（JP1〜JP47）の番組表を見て予約できる
- **安定運用**: 再起動で中断した録音・アップロードの復旧、録音していない時間帯だけのメンテナンス再起動

## 必要なもの

- Python 3.11 以上
- ffmpeg
- rclone（Google ドライブへ保存する場合）
- Slack アプリ（Slack から操作・通知する場合）

動作確認環境: Raspberry Pi 3 Model A+ / Raspberry Pi OS (Debian 13) / Python 3.13 / ffmpeg 7.1

## セットアップ

### 1. インストール

```bash
sudo apt install -y ffmpeg rclone python3-venv
git clone https://github.com/1bitMultiple/radirec.git ~/radirec
cd ~/radirec
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

### 2. 設定ファイル

```bash
mkdir -p ~/.config/radirec
cp config.example.toml ~/.config/radirec/config.toml
chmod 600 ~/.config/radirec/config.toml
nano ~/.config/radirec/config.toml
```

各項目の説明は [config.example.toml](config.example.toml) を参照してください。設定ファイルの場所は `-c` オプションか環境変数 `RADIREC_CONFIG` でも指定できます。

### 3. Google ドライブ（rclone）

rclone の標準クライアント ID は利用上限に達しやすいため、自分の OAuth クライアントを作成して使うことを推奨します。

1. [Google Cloud Console](https://console.cloud.google.com/) でプロジェクトを作成し、**Google Drive API** を有効化
2. **Google Auth Platform** で対象を「外部」にして構成し、**クライアント**から種類「デスクトップ アプリ」のクライアントを作成
3. Raspberry Pi で `rclone config` を実行し、リモート名 `gdrive`、Storage `drive`、作成した `client_id` / `client_secret` を入力
4. `Use auto config?` には `n` と答え、表示された `rclone authorize "drive" "..."` をブラウザのある PC で実行して得たトークンを貼り付け
5. `rclone lsd gdrive:` で接続を確認し、保存先フォルダを作成（例: `rclone mkdir gdrive:/radiko/raspberrypi`）

アプリが「テスト中」のままの場合、トークンは 7 日で失効します。アップロード失敗の通知が来たら `rclone config reconnect gdrive:` で再認証してください（失敗したファイルは再認証後に自動で再送されます）。

### 4. Slack アプリ

1. <https://api.slack.com/apps> で **Create New App** → **From a manifest** を選び、[slack/manifest.yml](slack/manifest.yml) を YAML として貼り付けて作成
2. **Basic Information** → **App-Level Tokens** でスコープ `connections:write` のトークン（`xapp-...`）を作成
3. **Install App** でワークスペースにインストールし、Bot User OAuth Token（`xoxb-...`）を取得
4. 通知先チャンネルで `/invite @radirec`
5. 2 つのトークンとチャンネルを `config.toml` の `[slack]` に設定

Socket Mode を使うため、Raspberry Pi を外部に公開する必要はありません。

### 5. 動作確認と常駐化

```bash
.venv/bin/radirec record TBS 1            # 1 分録音して Google ドライブへ保存
.venv/bin/radirec record JOAK 1 --no-upload
.venv/bin/radirec run                     # Slack で /radirec help を試す（Ctrl+C で停止）

sudo cp systemd/radirec@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now radirec@$USER
journalctl -u radirec@$USER -f
```

## 使い方

### Slack

| コマンド | 内容 |
|---|---|
| `/radirec guide <局> [日付] [エリア]` | 番組表（各番組に［録音予約］ボタン） |
| `/radirec search <語> [局] [エリア]` | 1 週間分の番組を検索 |
| `/radirec rec <局> <日付> <時刻> [エリア]` | 指定時刻に放送中の番組を予約（例: `rec LFR 明日 25:00`） |
| `/radirec list` | 録音予定（各予約に［取消］ボタン） |
| `/radirec cancel <予約ID>` | 予約の取消 |
| `/radirec kw add <語> [局]` / `kw del <ID>` / `kw list` | 自動録音キーワード |
| `/radirec tomorrow` | 明日の録音予定 |
| `/radirec stations [エリア]` | 放送局 ID 一覧 |
| `/radirec areas` | エリア ID 一覧 |

日付は `今日` `明日` `あさって` `+3` `1230` `12/30` `20261230` の形式で指定できます。空白を含む語は `"..."` で囲みます。

### 他エリアの番組表（radiko プレミアム会員）

設定ファイルの `[radiko]` に `mail` と `password` を設定すると、最後の引数でエリアを指定できます。
エリアは `JP27`・`大阪`・`大阪府` のどれでも指定できます。省略すると `[radiko] area` のエリアを使います。

```
/radirec stations 大阪
/radirec guide ABC 明日 JP27
/radirec search 伊集院 MBS 大阪
/radirec rec ABC 明日 25:00 JP27
```

- 他エリアの番組表から出した［録音予約］ボタンで予約でき、エリアフリーの配信から録音します。
- プレミアム会員の設定がないときに他エリアを指定すると、エラーメッセージを返します。
- 引数が検索語だけのとき（例: `search 大阪`）は、エリアではなく検索語として扱います。
- キーワードによる自動予約の対象は、`[radiko] area` のエリアの番組だけです。

### CLI

```bash
radirec guide TBS 明日
radirec search 伊集院
radirec reserve TBS 明日 0100
radirec guide ABC 明日 --area JP27   # 他エリア（-a 大阪 でも可。プレミアム会員のみ）
radirec stations -a 大阪
radirec areas
radirec list
radirec cancel 12
radirec keyword add 伊集院光
radirec keyword list
radirec record JOAK-FM 30          # 今すぐ 30 分録音
radirec record ABC 1 --area JP27   # 他エリアの局（番組名をタグに使う。プレミアム会員のみ）
radirec notify                     # 明日の録音予定を Slack に送信
radirec idle-check                 # 再起動してよいか判定（0=可, 1=不可）
```

### 放送局 ID

radiko の局 ID を使います（例: `TBS` `QRR` `LFR` `INT` `FMT` `FMJ`）。NHK は `JOAK`（NHK AM）、`JOAK-FM`（NHK FM）で、
`[nhk] use_radiru = true` のときは らじる★らじる から録音します。一覧は `/radirec stations` で確認できます。

## 運用

### メンテナンス再起動

録音中・アップロード中・30 分以内に録音がある場合を避けて、04:00〜06:30 の空き時間に 1 日 1 回 Raspberry Pi を再起動します。

```bash
sudo cp systemd/radirec-reboot@.service systemd/radirec-reboot@.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now radirec-reboot@$USER.timer
systemctl list-timers 'radirec-reboot*'
```

### デプロイ（Mac などから Raspberry Pi へ）

```bash
./deploy.sh [ホスト]          # テスト → rsync → Pi でインストール → 再起動（録音中は見送り）
./deploy.sh --skip-tests
./deploy.sh --no-restart
./deploy.sh --force-restart
```

`config.toml`・データベース・録音ファイルは転送しません。

## トラブルシューティング

- **らじる★らじるで録音ファイルが空になる**: ffmpeg 7.1 ではプレイリスト再取得時の keep-alive 接続が失敗するため、NHK の録音には `-http_persistent 0` を付けています。手動で確認する場合も同じオプションを付けてください。
- **Google ドライブへのアップロードが失敗する**: `rclone lsd gdrive:` で接続を確認し、トークン失効なら `rclone config reconnect gdrive:`。
- **ログ**: `journalctl -u radirec@$USER --since today`。`radirec -v ...` で ffmpeg の出力を含む詳細ログを表示します。

## 開発

```bash
.venv/bin/python -m pytest -q --cov=radirec
```

## 注意

- 録音した番組は私的利用の範囲でお楽しみください。各サービスの利用規約を守ってご利用ください。
- radiko / らじる★らじる の非公式な利用方法に依存しているため、サービス側の仕様変更で動作しなくなる可能性があります。

## ライセンス

[MIT License](LICENSE)
