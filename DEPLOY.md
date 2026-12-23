# 無料で公開する手順（詳細版）

所要時間の目安: 初めてでも30〜60分。全部無料枠に収まる。
必要なアカウントは GitHub / Supabase / Cloudflare の3つ。
（議事録ガチャで Cloudflare は既に持っているはずなので実質2つ）

| 部品 | サービス | 無料枠 |
|---|---|---|
| Web UI + API | Cloudflare Pages + Functions | 帯域無制限、Functions 10万req/日 |
| DB | Supabase (PostgreSQL) | 500MB、egress 5GB/月 |
| ファイル (QASM/SVG/重み) | Cloudflare R2 | 10GB、egress無料 |
| 週次クロール+検証 | GitHub Actions | public repo は無料・無制限 |

事前に決めておくもの:

- **プロジェクト名**: そのまま `https://<名前>.pages.dev` になる。
  例: `quantum-circuits` → `https://quantum-circuits.pages.dev`
  （取られていたら末尾に数字等を足す。後から変更はできない）
- **INGEST_TOKEN**: マスタートークン。長いランダム文字列を生成する。
  例: `openssl rand -hex 32`（Windowsなら PowerShell で
  `[Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))`）
- **SIGNING_SECRET**: 同様にもう1つ（署名付きURL用）。

---

## 手順0. GitHubリポジトリを作る

1. zipを展開する。
2. GitHub → New repository → 名前は任意（例 `quantum-circuit-platform`）、
   **Public** を選ぶ（Actions無料・無制限のため。秘密情報は
   リポジトリに入れないので公開して問題ない）。
   README や .gitignore の初期化オプションは付けない（空のリポジトリにする）。
3. 展開したフォルダで以下を実行して push する。
   `.github/workflows/` がリポジトリ直下に来る形にすること。
   （フォルダごと1階層深く置くと Actions も Pages も認識しない）

   ```bash
   cd /path/to/your-folder
   git init
   git branch -M main
   git add .
   git commit -m "Initial commit"
   git remote add origin https://github.com/<ユーザー名>/<リポジトリ名>.git
   git push -u origin main
   ```

確認: リポジトリの Actions タブに `weekly-collect` と
`hardware-jobs` が表示されればOK（まだ失敗してよい。設定が後）。

## 手順1. Supabase（DB）

1. https://supabase.com → Start your project → GitHubでログイン。
2. New project:
   - Name: `quantum-circuits`（任意）
   - Database Password: 強いものを生成して保存（後で使わないが必須）
   - Region: `Northeast Asia (Tokyo)`
   - Plan: Free
3. プロジェクトが立ち上がったら（1〜2分）、左メニュー **SQL Editor** →
   New query → `web/supabase/schema.sql` の全文を貼って **Run**。
   - 新規構築はこの1本で全テーブル（papers / circuit_bodies /
     circuit_sources / benchmark_runs / observables / api_tokens /
     claims / submissions）が揃う。`migration-*.sql` は既存DBの
     更新用なので実行しない。
   - 「Success. No rows returned」が出ればOK。
     pg_trgm 拡張のエラーが出たら、Database → Extensions で
     `pg_trgm` を有効化してから再実行。
4. 左メニュー **Project Settings → API** で控える:
   - **Project URL**（`https://xxxx.supabase.co`）→ `SUPABASE_URL`
   - **anon public** キー → `SUPABASE_ANON_KEY`（読み取り用）
   - **service_role** キー → `SUPABASE_SERVICE_ROLE_KEY`
     （書き込み用。**絶対に公開しない**。GitHubにも書かない。
     Pages の secret にだけ入れる）
5. Table Editor でテーブル一覧が見えることを確認。

無料枠の注意: 1週間低活動でプロジェクトが pause する。
週次クロールの登録がDB活動になるので通常は止まらない。
止まったらダッシュボードの「Restore project」で再開できる。

## 手順2. Cloudflare R2（ファイル置き場）

1. Cloudflare ダッシュボード → 左メニュー **R2 Object Storage**。
   - 初回は「R2の有効化」でクレジットカード登録を求められる場合がある。
     無料枠（10GB・egress無料）内なら課金されないが、カードを
     出したくない場合は末尾の自宅PC方式へ。
2. **Create bucket** → 名前 `quantum-circuits` → Create。
3. バケットの Settings で **Public access は無効のまま**にする。
   配信は Pages Functions 経由だけにする（署名付きURLの前提）。

## 手順3. Cloudflare Pages（Web + API）

1. Cloudflare → **Workers & Pages** → **Create** → **Pages** →
   **Connect to Git** → 手順0のリポジトリを選択。
2. ビルド設定:
   - Project name: 決めた名前（→ `<名前>.pages.dev`）
   - Production branch: `main`
   - Framework preset: `None`
   - Build command: **空欄**
   - Build output directory: `.`
   - Root directory: `web`
   Functions はルートディレクトリ直下の `functions/` が認識されるため、
   ルートを `web` にする必要がある（出力 `web`+ルート空欄だと
   APIがHTMLを返す。2026-12-24実測）。
3. **Save and Deploy**。初回デプロイが終わると
   `https://<名前>.pages.dev` が発行される。
   この時点ではまだAPIが動かない（次の設定が要る）。
4. プロジェクト → **Settings → Bindings**（または Functions →
   R2 bucket bindings）→ Add:
   - Variable name: `CIRCUITS`
   - R2 bucket: `quantum-circuits`
5. **Settings → Environment variables**（Production）に登録。
   秘密のものは「Encrypt」を付ける:
   - `INGEST_TOKEN` = 生成したマスタートークン
   - `SUPABASE_URL` = 手順1の Project URL
   - `SUPABASE_ANON_KEY` = anon キー
   - `SUPABASE_SERVICE_ROLE_KEY` = service_role キー
   - `SIGNING_SECRET` = 生成した署名用シークレット
   - `REQUIRE_SIGNED_DOWNLOADS` = `1`（dataset/weights を
     署名必須にしたい場合のみ。最初は無しでもよい）
6. **Deployments → 最新のデプロイ → Retry deployment**
   （バインディングと環境変数は再デプロイで反映される）。

## 手順4. 動作確認（クロールの前に）

```bash
# 1. 検索APIが空配列で返ること
curl https://<名前>.pages.dev/api/circuits
# → []

# 2. サンプル回路を手元から登録
QCP_API_URL=https://<名前>.pages.dev \
QCP_API_TOKEN=<INGEST_TOKEN> \
python3 worker/pipeline.py demo

# 3. ブラウザで開いて Bell/GHZ/variational が見えること
#    https://<名前>.pages.dev/
```

- 401/403 が返る → `INGEST_TOKEN` の値が Pages と手元で違う。
- 500/502 が返る → Pages → プロジェクト → **Logs**（Functions の
  ログ）を見る。大抵は Supabase のキー取り違えか、R2バインディング名
  `CIRCUITS` のタイプミス。
- 個人トークン（一般ユーザー用）の発行:
  ```bash
  curl -X POST https://<名前>.pages.dev/api/tokens \
    -H "Authorization: Bearer <INGEST_TOKEN>" \
    -H 'Content-Type: application/json' \
    -d '{"user_label":"def","role":"user"}'
  ```

## 手順5. GitHub Actions（週次クロール）

リポジトリ → **Settings → Secrets and variables → Actions**:

1. **Variables** タブ → New repository variable:
   - `PLATFORM_API_URL` = `https://<名前>.pages.dev`
2. **Secrets** タブ → New repository secret:
   - `PLATFORM_API_TOKEN` = `INGEST_TOKEN` と同じ値
   - （任意）`OPENALEX_API_KEY`: https://openalex.org の無料キー。
     リンク発見の予算が自前になる。
   - （任意）`IBM_QUANTUM_TOKEN`: 実機ジョブ用。
3. **Actions** タブ → `weekly-collect` → **Run workflow** で手動実行。
   3ジョブ（collect → sandbox-validate → upload）が緑になれば完成。
   以後は毎週月曜 03:17 UTC（日本時間12:17）に自動実行される。

トークンは upload ジョブにしか渡らない設計なので、クロール対象の
リポジトリのコードがトークンを盗むことはできない。

## 手順6. 公開後の運用

- **更新**: GitHub に push すれば Pages が自動再デプロイ。
  DBスキーマ変更を伴う更新では、先に Supabase SQL Editor で
  対応する `migration-*.sql` を実行してから push する。
- **監視**: Supabase の pause、Actions の失敗通知（GitHubの
  メール通知）を有効にしておく。
- **独自ドメイン + WAF**（任意）: `*.pages.dev` のままでは
  WAF / Rate Limiting ルールが使えない（アプリ側レート制限は
  効いている）。ドメインを Cloudflare に接続したら
  `cloudflare/waf-rate-limiting.md` の設定を入れる。
  ドメイン代だけが唯一の実費（年1,000円前後〜）。

## トラブルシューティング

| 症状 | 原因と対処 |
|---|---|
| APIが404 | output directory が `web` でない／`functions` が `web/` 直下にない |
| ingest が403 | トークン不一致、または user ロールのトークンで ingest している（worker以上が必要。マスタートークンはadmin） |
| ingest が502 | Supabaseキー取り違え、schema未実行、R2バインディング名違い。PagesのLogsを見る |
| 検索は出るが回路図が出ない | R2バインディング未設定か再デプロイ忘れ |
| Actionsのuploadだけ失敗 | `PLATFORM_API_URL` の末尾スラッシュ／トークン不一致 |
| 数日後に全部500 | Supabase pause。ダッシュボードから Restore |

## 代替: 自宅PCで無料公開（カード登録なし）

常時起動PCがあるなら、`local_server.py`（SQLite+ローカルファイルで
全機能入り）をそのまま公開できる。SupabaseもR2も不要。

```bash
PLATFORM_API_TOKEN=<長いランダム文字列> \
SIGNING_SECRET=<別のランダム文字列> \
REQUIRE_SIGNED_DOWNLOADS=1 \
PUBLIC_BASE_URL=https://<公開URL> \
python3 local_server.py
```

公開経路は Tailscale Funnel（無料、ドメイン不要、`*.ts.net`）か
Cloudflare Tunnel（無料、要ドメイン）。週次クロールは GitHub Actions
から `PLATFORM_API_URL` をその公開URLに向ければ同じように回る。
弱点は自宅回線・電気代・PC停止時に落ちること。
