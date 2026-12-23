# Cloudflare WAF / Rate Limiting 設定

## 前提（重要）

WAFとRate Limitingルールは **自分のゾーン（カスタムドメイン）** にしか
設定できない。`*.pages.dev` サブドメインのままでは使えないので、
本番では Pages プロジェクトにカスタムドメインを接続すること。
それまでの間、および多層防御として、アプリ側にも同じポリシーの
トークンバケット制限が入っている（`web/functions/_middleware.js` /
`rate_limit.py`。ただし isolate メモリ内なので近似）。

無料プランの枠（2026-12確認）: カスタムルール5件、Rate Limiting
ルール1件（IP単位・10秒ウィンドウ・10秒ブロック、パス条件のみ）。
Proで2件・1分ウィンドウ、Businessで5件・10分。

## 無料プランでの推奨1ルール

集計・比較系が一番重いので、そこに1枠を使う。

- ルール名: `expensive-api`
- 条件（URI Path contains）: `/comparison` OR `/leaderboard`
  OR `/dataset`
  - 無料プランはパス条件のみ。contains の OR が組めない場合は
    `/api/circuits/` 配下全体を対象にし、閾値を上げる。
- 閾値: 10秒あたり 20リクエスト / IP
- アクション: Block（10秒）

式で書くと:

```
(http.request.uri.path contains "/comparison") or
(http.request.uri.path contains "/leaderboard") or
(http.request.uri.path contains "/dataset")
```

## カスタムルール（5枠の使い道）

1. 書き込み系へのボット対策: `/api/ingest` `/api/tokens` への
   リクエストで Authorization ヘッダが無いものを Block
   （正規クライアントは必ずトークンを付ける）。
2. 既知のスキャンパス（`/.env`, `/wp-admin` 等）を Block。
3. Bot Fight Mode を有効化（無料）。

## キャッシュで受ける

連打対策の本命はキャッシュ。`/comparison` は60秒、バッジ・OG画像・
SVG/QASMオブジェクトは immutable で長期キャッシュ済み。
Cache Rule で `/api/circuits/*/leaderboard` にも60秒程度の
エッジキャッシュを付けると、集計クエリ自体が減る。

## 大容量ダウンロード

dataset / weights は署名付きURLにできる。
`SIGNING_SECRET` を設定し `REQUIRE_SIGNED_DOWNLOADS=1` にすると、
トークンか有効期限付き署名URL（`POST /api/circuits/<id>/signed-url`
で発行、既定15分・最大24時間）が無いと403になる。
R2オブジェクト自体は非公開バケットのまま、Functions経由でのみ出す。
