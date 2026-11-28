# ボイス秘書 (Voice Secretary)

声で「やること」「お金」「メール」を管理するアシスタント。2つの部品でできています。

| 部品 | 場所 | 役割 |
|---|---|---|
| 画面（claude.ai アーティファクト） | `web/voice-secretary.html` | 音声入力・読み上げ・Gmail・タスク・家計簿。claude.ai 上で動く |
| MCP サーバー | `server.py` | タスクと家計簿を MCP で公開。Meta Muse・Claude・Cursor などから同じデータを操作できる |

> 現状、画面のデータは claude.ai 側に、MCP サーバーのデータはサーバーの SQLite に保存されるため、まだ別々です。
> 一本化するには、画面からこの MCP サーバーを呼ぶように切り替えます（サーバーを公開した後の次のステップ）。

## MCP サーバーのツール

| ツール | 内容 |
|---|---|
| `get_today` | 今日の日付・曜日・時刻（`ASSISTANT_TZ`、既定は Asia/Tokyo） |
| `briefing` | 期限切れ・今日・3日以内のタスク、重要タスク、今月の収支と予算残り |
| `list_tasks` / `add_task` / `update_task` / `delete_task` | やること管理（`update_task(done=true)` で完了） |
| `add_transaction` / `list_transactions` / `delete_transaction` | 家計簿（円・カテゴリ・メモ・日付） |
| `set_budget` | 月の支出予算 |

Gmail は Muse や Claude がそれぞれ自分の Gmail 連携を持っているので、このサーバーには入れていません。

## ローカルで動かす

```bash
cd assistant
pip install -r requirements.txt
export ASSISTANT_TOKEN=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
python server.py   # http://127.0.0.1:8000/mcp
```

すべてのリクエストに `Authorization: Bearer $ASSISTANT_TOKEN` が必要です（`/healthz` を除く）。

## 公開する（Muse から使うには必須）

Muse はインターネット上の HTTPS の MCP サーバーにしかつながりません。

### Fly.io（推奨・`fly.toml` 同梱）

```bash
cd assistant
# 1. fly.toml の app = "voice-secretary-change-me" を、誰も使っていない名前に書き換える
fly apps create <その名前>
fly volumes create data --region nrt --size 1
TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))"); echo "$TOKEN"   # 表示された値を控える
fly secrets set ASSISTANT_TOKEN="$TOKEN"
fly deploy
fly scale count 1            # SQLite はマシン1台で使う
curl https://<その名前>.fly.dev/healthz   # → ok
```

Fly に登録したトークンは後から表示できません。忘れたら上の2行をもう一度実行して作り直してください（クライアント側の設定も更新が必要です）。

### その他（Docker が動く所ならどこでも）

```bash
docker build -t voice-secretary .
docker run -p 8000:8000 -v $PWD/data:/data \
  -e ASSISTANT_TOKEN=... -e PUBLIC_HOST=assistant.example.com voice-secretary
```

- `/data` は永続ボリュームにしてください（SQLite の保存先）。
- `PUBLIC_HOST` に公開ホスト名を入れると Host ヘッダーの検証が有効になります。

## 接続のしかた（2通り）

| 方式 | 使う場面 | やり方 |
|---|---|---|
| **OAuth（ログイン画面）** | claude.ai のコネクタ、Meta Muse など | URL `https://<host>/mcp` を登録するだけ。接続時にログイン画面が開くので、合言葉（`ASSISTANT_TOKEN`）を入れて「許可する」 |
| **合言葉をヘッダーで送る** | Claude Code、curl など | `Authorization: Bearer <ASSISTANT_TOKEN>` |

OAuth の中身：クライアントの自動登録（Dynamic Client Registration）、PKCE、アクセストークン1時間、リフレッシュトークン90日（使うたびに入れ替え）。トークンはハッシュ化して SQLite に保存するので、再起動しても接続は切れません。

### claude.ai につなぐ

設定 → コネクタ → カスタムコネクタを追加 → URL に `https://<host>/mcp` → 追加 → ログイン画面で合言葉を入力。

### Meta Muse につなぐ

**自分だけで使う（審査なし）**：Muse の 設定 → コネクタ → カスタムコネクタを追加 → URL `https://<host>/mcp` → サインイン画面で合言葉を入力。
画面に設定がない場合は、Muse のチャットで「`https://<host>/mcp` の MCP サーバーをカスタムコネクタとして追加して」と頼む。

Muse は自動登録（DCR）・秘密鍵なしの公開クライアント・PKCE で接続し、コールバックは `https://agent.meta.ai/api/hatch/oauth/callback` などと報告されています。このサーバーは自動登録されたどのリダイレクト先も受け付けるので、追加の設定は不要です。

**みんなに公開する（審査あり）**：platform.muse.ai から申請。審査には事業者確認とテスト用アカウントが必要とされており、個人用のこのサーバーには向きません。

Claude Code（`claude mcp add --transport http voice-secretary https://<host>/mcp --header "Authorization: Bearer <token>"`）からも同じサーバーを使えます。

## 注意

- 個人用の単一ユーザー設計です。トークンを知っている人は誰でもデータを読み書きできます。
- Muse の Connector Platform は 2026年9月に始まったばかりで、要件が変わる可能性があります。
- 合言葉を変えると（`fly secrets set`）、ヘッダー方式の接続はやり直しになります。OAuth で接続済みのアプリはそのまま使えます。
