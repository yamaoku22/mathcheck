# ボイス秘書 (Voice Secretary)

声で「やること」「お金」「メール」を管理するアシスタント。2つの部品でできています。

| 部品 | 場所 | 役割 |
|---|---|---|
| 画面（claude.ai アーティファクト） | `web/voice-secretary.html` | PC 向け。音声入力・読み上げ・AI・Gmail |
| スマホアプリ（PWA） | `app/` → `https://<host>/app` | iPhone のホーム画面に追加して使う。見る・タップで追加/完了/削除 |
| MCP サーバー | `server.py`, `auth.py` | すべてのデータの保存先。Muse・Claude・画面・アプリが同じデータを使う |

> 現状、画面のデータは claude.ai 側に、MCP サーバーのデータはサーバーの SQLite に保存されるため、まだ別々です。
> 一本化するには、画面からこの MCP サーバーを呼ぶように切り替えます（サーバーを公開した後の次のステップ）。

## MCP サーバーのツール

| 分野 | ツール | 内容 |
|---|---|---|
| 共通 | `get_today` / `briefing` | 今日の日付。ブリーフィング（今日と3日以内の予定、期限が近いタスク、要対応メール、今月の収支） |
| 予定 | `add_event` / `list_events` / `update_event` / `delete_event` | 日付・時刻・場所。終日も可 |
| タスク | `add_task` / `list_tasks` / `update_task` / `delete_task` | `update_task(done=true)` で完了 |
| お金 | `add_transaction` / `list_transactions` / `delete_transaction` / `set_budget` / `money_trend` | 円・カテゴリ・メモ・日付、月予算、月ごとの推移 |
| 総資産 | `set_account_balance` / `list_accounts` / `delete_account` | 口座ごとの残高（銀行・証券・現金・電子マネー・ポイント・暗号資産・カード未払い・ローン）、純資産、残高推移 |
| 外の情報 | `get_weather` / `get_news` | 天気（Open-Meteo、登録不要）と最新ニュース（NHK の公開 RSS、話題指定は Google ニュース） |
| 習慣 | `log_activity` / `activity_summary` / `delete_activity` | ジム・ランニング・勉強などの記録、今週の回数、連続日数 |
| Muse への伝言 | `ask_muse` / `list_muse_requests` / `complete_muse_request` / `cancel_muse_request` | ここでできない操作（Google カレンダー登録など）を Muse に頼む伝言板。Muse で「ボイス秘書のお願いを処理して」と言うと実行される |
| メール | `save_mail` / `list_mails` / `update_mail` / `delete_mail` | 対応が必要なメールだけを保存（open / waiting / done） |

**取り込み時の重複防止**：`add_event`・`add_transaction`・`save_mail` に元のアプリでの ID を `external_id` として渡すと、同じ ID は更新になり、何度取り込んでも重複しません（Google カレンダー、Money Forward、Gmail など）。

Gmail をサーバーが直接読むことはしません（Google の開発者登録が必要で、テスト用の登録では7日ごとに再ログインが必要なため）。Gmail は Muse や画面の AI が読み、対応が必要なものだけを `save_mail` で保存します。

## スマホアプリ（iPhone）

1. Safari で `https://<host>/app` を開き、合言葉でログイン（180日有効。iPhone のパスワード保存が使える）。
2. 共有ボタン → **ホーム画面に追加**。アイコンから全画面で起動する。
3. 話しかけて記録するのは Muse。アプリには自動で反映される（画面に戻ったとき・1分ごと・⟳ボタン）。

アプリは `/api/call`（ログイン済みの Cookie が必要、JSON と `X-VS: 1` ヘッダー必須）で MCP と同じツールを呼びます。

## スマホアプリで話しかける（Claude を使う）

アプリの「今日」タブの球体をタップするか TALK 欄に入力すると、サーバーが Claude（Messages API の Tool Runner）を呼び、このサーバーのツール（予定・タスク・お金・習慣・天気・ニュース・Muse への伝言など）を使って答えます。

```bash
fly secrets set ANTHROPIC_API_KEY=sk-ant-...          # console.anthropic.com で作ったキー
fly secrets set ASSISTANT_MODEL=claude-haiku-5-5      # 任意。既定は claude-opus-5-5
fly secrets set ASSISTANT_CHAT_LIMIT=60               # 任意。1時間あたりの上限回数（使いすぎ防止）
```

- 既定モデル `claude-opus-5-5`（effort low、拒否時はサーバー側フォールバック）。`claude-haiku-5-5` にすると料金は約 1/40。
- お金ロック中は、金額を読み取るツールを渡さず、金額を言わないよう指示します。
- `/api/chat` はログイン済みセッション + `X-VS: 1` ヘッダー必須。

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
