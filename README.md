# Quantum Circuit Platform — プロトタイプ

arXiv 論文のリポジトリから量子回路を収集・検証・登録し、検索 UI とバッジで公開する
プラットフォームのプロトタイプ。提示された構成（GitHub Actions / Cloudflare Pages /
Supabase / R2、週1クロール）をそのまま実装しつつ、実測で判明した問題点を3つ修正してある。

## 構成と役割

```
[計算: GitHub Actions 週1 cron]
  collect-validate ジョブ (secrets なし)
    1. arXiv API で論文取得 → abstract/comment から GitHub URL 抽出
    2. 浅いクローン (depth 1, commit SHA を固定) → .qasm 検出 + Python AST 走査
    3. 静的解析 (qubit数/depth/ゲート数/2量子ゲート比)・OpenQASM 3.0 正規化
       ・回路図 SVG 生成・Aer シミュレーション (seed/shots 記録)
    → records.json を artifact として渡す
  upload ジョブ (PLATFORM_API_TOKEN はここだけ)
    4. 結果 JSON + SVG + QASM をプラットフォーム API へ POST
        ▼ HTTPS POST / Bearer token
[Web & API: Cloudflare Pages + Pages Functions]
  静的フロントエンド (検索 UI) / POST /api/ingest / GET /api/circuits
  GET /api/badge/<id>.svg (immutable キャッシュでエッジ配信)
        ▼
[データ: Supabase + Cloudflare R2]
  Supabase PostgreSQL: 論文・回路メタデータ・ベンチマーク数値
  R2: OpenQASM テキスト・回路図 SVG (content-hash キー、転送料無料)
```

重い処理（クローン・シミュレーション）を週1のバッチに寄せ、Web 側は
「受け取って保存する・読んで返す」だけにすることで、無料枠のサーバーレスでも
応答が数ミリ秒〜数十ミリ秒に収まる、というのが元の設計の要点。

## 元の図からの修正点（実測・セキュリティ）

1. **API トークンをクローンするジョブに置かない。**
   論文リポジトリは未信頼コード。同じジョブにトークンがあると、依存関係の
   汚染や将来の「Python コード実行」追加でトークンが盗まれる。ジョブを
   collect-validate（secrets なし）と upload（トークンあり）に分割した。
   リポジトリのコードは一切実行せず、AST 解析と .qasm パースのみ。
2. **収集クエリがボトルネック。** 実測（2026-12-23）:
   `cat:quant-ph AND all:"quantum circuit"` の最新50件で GitHub URL が
   メタデータにあるのは **1件 (2%)**。一方 `all:"github.com"` を含む
   クエリでは直近7日で **15件**、全件 URL あり。つまり週1クロールの
   実処理量は論文15本規模で、計算資源は問題にならない。逆に「コード公開
   している論文のうち、メタデータに URL が無いもの」は取りこぼす
   （PDF 脚注のみ等）。補完するなら arXiv HTML 版の走査や
   Papers with Code / OpenAlex の併用が次の一手。
   なお15件のうち走査できた7リポジトリでは **.qasm ファイルは0件**、
   Qiskit を使う Python 候補があったのは1件（4ファイル）だけだった。
   1件は存在しないリポジトリへのリンクだった。つまり現実の歩留まりは
   「.qasm を拾う」ではなく「Python コードから回路を復元する」側で決まる。
3. **Python コードからの回路抽出は AST では完結しない。**
   ループ・パラメータ・ヘルパー関数で組み立てた回路は実行しないと
   復元できない。AST は「候補ファイルの検出」まで。本実装は .qasm を
   直接登録し、Python 候補は記録のみ。実行するなら secrets なし・
   ネットワーク遮断コンテナ・リソース制限付きの別ジョブが必要。
   ここがこのプラットフォームの本丸で、次に作るべきはそのサンドボックス。
4. **クローンより GitHub API 走査。** 上記サンプルでは浅いクローンが
   60秒タイムアウトするリポジトリが複数あった（データファイルが大きい）。
   tree API でファイル一覧を取り、.qasm/.py だけ取得する方式に変更済み。
   ただし未認証 API は60回/時で、15リポジトリ×3回で枯渇した（実測）。
   Actions では読み取り専用 `GITHUB_TOKEN` を渡すこと（workflow 設定済み）。

## DBスキーマ分離（v2）とSVGサニタイズ

v1 は1テーブル `circuits` に論文・回路・シミュレーション結果を同居させていた。
v2 では4テーブルに分離した（`web/supabase/schema.sql`、ローカル SQLite も同形）:

| テーブル | 主キー | 内容 |
|---|---|---|
| `papers` | arxiv_id | 論文メタデータ |
| `circuit_bodies` | content_hash（QASMのsha256） | 回路本体: qubit数/depth/ゲート数/metrics、`analysis_version`、R2キー |
| `circuit_sources` | arxiv+repo+commit+path+content の複合ハッシュ | 来歴: どの論文・repo・commit・パスで見つけたか。API/バッジの公開ID |
| `benchmark_runs` | body+engine+backend+shots+seed+config のハッシュ | ベンチマーク結果（append-only） |

これで、同一回路が複数論文に現れても本体は1行・来歴は複数行になり、
Aer/実機・shots・seed・トランスパイル条件を変えた再実行は履歴として
積み上がる（同一設定の再実行は冪等に1行のまま）。seed 無しの実行は
結果自体を同一性に含めるので、繰り返すたびに新しい行になる。
検索API用に4テーブルを結合した `circuit_entries` ビュー（最新run付き）を
用意した。v1 からの移行は `web/supabase/migration-001-split.sql`
（ローカル SQLite は起動時に自動移行し、旧テーブルは
`circuits_legacy_v1` として残す）。

SVG は保存前サニタイズを必須にした。回路図SVGのテキスト（論文タイトル・
パス・ゲート名）は未信頼リポジトリ由来であり、自オリジンから配信される
SVG内の `<script>` やイベントハンドラは stored XSS になるため:

1. **ingest時サニタイズ**（`svg_sanitize.py` と Pages Function 内のJS実装、
   同一allowlist）: 許可要素/属性のみ残し、`script` / `foreignObject` /
   `a` / `image` / `animate` / `on*` / `href` / `style` / `url(...)` 等を
   除去。DOCTYPE/ENTITY は拒否（エンティティ展開対策）。除去内容は
   ingest レスポンスの `svg_removed` に返す。
2. **配信時CSP**: SVG/バッジに `Content-Security-Policy: default-src 'none'; sandbox`
   と `nosniff` を付ける（直接開いてもスクリプトが動かない）。
3. **表示側**: フロントエンドは SVG を `innerHTML` ではなく `<img>` で表示
   （画像として読まれたSVGのスクリプトは実行されない）。

## SNS用OGP画像とフレームワーク変換スニペット

**OGP**: X / Slack は SVG の `og:image` を安定してプレビューしないため、
共有画像は 1200×630 の PNG にした。生成はエッジではなくワーカー
（GitHub Actions）側で、**サニタイズ済みSVG** を Pillow でラスタライズし
（`worker/og_image.py`、タイトル・qubit数/depth/ゲート数・arXiv ID入り、
日本語タイトル用に Noto CJK フォント使用）、ingest 時に R2 へ
content-addressed 保存する（`circuit_bodies.og_key`）。
共有ページはサーバーレンダリングで、クローラがJSを実行しなくても
タグが読める:

- `GET /c/<circuit-id>` — 回路の共有ページ（og:/twitter: タグ、絶対URLの og:image）
- `GET /p/<arxiv-id>` — 論文の共有ページ（OGP画像は最初の回路のカード）
- `GET /og/<circuit-id>.png` — OGPカード本体（immutable キャッシュ）

**変換スニペット**: 詳細ページに Qiskit / Cirq / PennyLane / Braket の
タブとコピーボタンを付けた。変換サービスは不要で、各フレームワークの
公式インポータにこのプラットフォームの QASM URL を食わせる形。
方言がフレームワークごとに違うため、API は OpenQASM 3.0 と 2.0 の
両方を返す（`GET /api/circuits/<id>/qasm?format=3|2`、
スニペット自体は `GET /api/circuits/<id>/snippets`）:

| フレームワーク | インポータ | 方言 | 追加依存 |
|---|---|---|---|
| Qiskit | `qiskit.qasm3.loads` | OpenQASM 3.0 | `qiskit[qasm3-import]` |
| Cirq | `cirq.contrib.qasm_import.circuit_from_qasm` | 2.0/3.0 部分集合 | `ply` |
| PennyLane | `pennylane.from_qasm` | OpenQASM 2.0 | `pennylane-qiskit`（新版は `from_qasm3` も） |
| Braket | `braket.circuits.Circuit.from_ir` / `Program(source=...)` | OpenQASM 3.0（Braket方言） | `amazon-braket-sdk` |

実測で判明した方言差: Braket のインタプリタは `include "stdgates.inc";` を
ファイルとして開こうとして失敗し、`cx` も未定義（`cnot` が必要）。
そのため `?format=braket` で include 除去 + `cx→cnot` / `ccx→ccnot` 変換した
版を返す。PennyLane は測定付き回路に `qml.probs()` を重ねると失敗するので、
スニペットは `from_qasm(qasm, measurements=[])` で読み込む。
サンプル3回路 × 4フレームワーク = 12スニペット全てを実フレームワーク
（Qiskit 2.6.3 / Cirq 1.8.0 / PennyLane 0.45.1 / amazon-braket-sdk 1.128.2）で
実行し、Bell/GHZ の確率が 0.5/0.5 になることまで確認済み。

## 正規化ハッシュ（重複排除）とマルチエンジン比較

**正規化**: `content_hash` は生テキストではなく正規形（canonical
OpenQASM 3）のハッシュ（analysis_version 2）。パイプライン前処理で吸収するもの:

- コメント・空白（パース時点で消える）
- レジスタ名（`q[0]` / `qubit[0]` / 任意名 → インデックス解決後に `q`/`c` へ統一）
- ゲート別名（`cnot→cx`, `ccnot→ccx`, `phase→p`。パース時点で畳むので
  metrics・シミュレーション・SVG・export 全てが同一名を見る）
- パラメータ式（`ry(pi/2)` と `ry(1.5707963268)` は同一）
- barrier / identity ゲートの除去
- **交換可能な隣接ゲートの並べ替え**（量子ビットが重ならないゲート、
  対角ゲート同士、同軸回転同士のみ。交換できない順序は絶対に変えない）

吸収しないもの（正直な限界）: 一般のユニタリ等価（`h;h` と `id`、
トランスパイル済み形、qubit の付け替え）。それには ZX-calculus 等の
等価性判定が要り、別研究テーマ。未対応構文を含む回路は正規化せず、
コメント/空白だけ正規化したテキストのハッシュにフォールバックし、
`metrics.canonicalisation.hash_basis` にその旨を記録する。
注意: ハッシュ定義の変更は body ID の変更を意味する（既存DBは再ingestで移行）。

**マルチエンジン比較**: ワーカーが1回路に対して複数エンジンを実行し、
全て `benchmark_runs` に積む（`worker/engines.py`）:

| エンジン | 条件 | ノイズ版 |
|---|---|---|
| builtin-statevector | 常時（厳密確率、基準ラン） | — |
| Qiskit Aer | インストール時 | depolarizing p1=0.001/p2=0.01 + readout 0.02 |
| Stim | Clifford回路のみ | DEPOLARIZE1 p=0.001 |
| cuQuantum | NVIDIA GPU + パッケージ必須 | — |
| 実機 | IBM/Braket 資格情報必須 | デバイス固有 |

実行できないエンジンは捏造せず `status: skipped` + 理由で記録する
（Stim に非Clifford、GPU無し、資格情報無し等）。
比較API `GET /api/circuits/<id>/comparison` が読み取り時に
忠実度 `F=(Σ√pq)²`（分布忠実度）と TVD を理想基準ランに対して計算し、
詳細ページに実行時間（logスケール）と忠実度の棒グラフで1画面表示する。
指標を保存せず読み取り時計算にすることで、定義改善時に過去ランも
再比較できる。

## 逆引き・商用利用フィルタ・構造ハッシュ・サンドボックス実行

**逆引き**: `GET /api/circuits/<id>/sources` が同一 `body_hash` の
論文・リポジトリ一覧を返し、詳細ページに表示する。

**商用利用フィルタ**: extractor が LICENSE 本文も取得し、
`worker/license_classify.py` が SPDX 識別（MIT / Apache-2.0 / BSD /
GPL / LGPL / AGPL / MPL / CC0 / CC-BY-NC 等）と商用可否
（`yes` / `conditional` / `no` / `unknown`）を判定して
`circuit_sources.license_spdx` / `commercial_use` に保存する。
検索は `?commercial=1` / `?license=MIT` で絞り込める。
ライセンス無しは「自由」ではなくデフォルト著作権として `unknown` に
する（フィルタが最も表面化すべきケース）。法的助言ではない。

**構造ハッシュ**: `circuit_bodies.structure_hash` は正規形回路の
数値パラメータを `theta_0, theta_1, ...` に置換したハッシュ。
同一値は同一プレースホルダになるので、角度の束縛（tying）は保持される。
`GET /api/circuits/<id>/structure` が「パラメータ違いの同一Ansatz」
（VQE/QAOA の論文群）を body 単位でグルーピングして返す。

**隔離サンドボックス実行**: AST候補（Qiskit/Cirq/PennyLane）の
Pythonファイルは `worker/sandbox.py` 経由でのみ実行される。
隔離は強い順に、Docker（`--network none` / memory / cpus /
`--read-only` / cap-drop、`worker/Dockerfile.sandbox`）、
Linux network namespace（`unshare -n`）+ rlimits（CPU/メモリ/ファイル）、
素の subprocess+rlimits。共通して環境変数は全消去（トークンは存在
しない）、作業ディレクトリは一時領域、壁時計タイムアウト＋
プロセスグループkill。結果には実際に使った隔離方式を明記する。
ランナー（`worker/sandbox_runner.py`）は実行前に
`QuantumCircuit` / `cirq.Circuit` / `pennylane.QNode` のコンストラクタを
モンキーパッチして生成オブジェクトを登録し、OpenQASMとして吐き出す
（PennyLane はダミー角0.5で構造を復元）。結果はstdoutではなく
ファイル経由で返すので、候補コードのprintや偽JSONで結果を偽装できない。
CIは3ジョブ分離: collect（ネットワーク有・シークレット無・実行無）→
sandbox-validate（Docker隔離実行・シークレット無）→ upload（トークン有）。

## コードリンク補完・関数フォールバック・実機ジョブ分離

**リンク補完**（`worker/link_discovery.py`）: collect時に各論文へ
arXiv HTML版（本文・脚注の正規表現スキャン）とOpenAlex API
（locations・要約からの抽出、arXiv DOIで引く／検索で発見）を併用し、
`repo_provenance` に発見元を記録する。実測（2026-12-23、quant-ph
最新20件）: メタデータにGitHubリンクがあったのは **0/20**、HTML版が
存在したのは19/20、非定型文リンクがあったのは **9/20**。ただし
HTML内のリンクには他人のリポジトリへの引用も混ざるため、
「code available」等の文脈スコアで順位付けし、arXiv HTML定型文の
2リポジトリ（html_feedback / LaTeXML、19/19件に出現）は除外する。
OpenAlexはクレジット制に移行しており、未認証ではIP共有の
日次予算が枯渇して429（Retry-After約17時間）になることを実測した。
無料APIキーを `OPENALEX_API_KEY` に設定すると自前の予算になる。
レート制限時は補完を諦めて収集を止めない。

**関数フォールバック**: サンドボックスでトップレベル実行が失敗した
場合、または回路が1つも生成されなかった場合、ファイル内の関数定義を
検査し、`build_ansatz` 等のビルダー関数をダミー引数
（num_qubits=4、theta=[0.5]*16、depth=2、デフォルト値は作者のものを
優先）で直接呼ぶ。失敗がdef実行前なら、importと定義だけをASTから
再実行してスクリプト本体を回避する。

**実機ジョブ分離**: `benchmark_runs.external_job_id` を追加し、
投入cron（`POST /api/hardware/submit`、status='submitted'）と
回収cron（`GET /api/hardware/pending` → provider.poll →
`POST /api/hardware/complete` で status='ok'）を分離した
（`.github/workflows/hardware-jobs.yml`、投入は日次・回収は15分毎）。
同一body+engineの未完了ジョブ重複投入は409、完了の二重実行は冪等。
プロバイダは mock（状態機械検証用、engine='mock-device' と明記し
実機結果として表示しない）と IBM（資格情報＋qiskit-ibm-runtime が
ある場合のみ）。

## CLIクライアント・パラメータ付きQASM・observables

**qcp CLI**: `pip install .`（エンジン込みは `pip install ".[engines]"`）で
`qcp` コマンドが入る。`analyse`（ローカル解析）、`register`
（POST /api/ingest）、`collect`、`sandbox-test`、`hardware-submit/poll`、
`observable`。認証は個人トークン: 管理者がマスタートークンで
`POST /api/tokens {"user_label": "..."}` を叩くと `qcp_...` トークンが
一度だけ返り、DBにはSHA-256ハッシュのみ保存される（`api_tokens`）。
CLIは環境変数 `QCP_API_URL` / `QCP_API_TOKEN` を読む（引数渡しは
シェル履歴に残るため不可）。

**パラメータ付きQASM**: `input float theta;` 宣言と未束縛シンボルを
検出し `circuit_bodies.is_parameterized` に記録する。最適パラメータは
`{"values": {"theta": 0.7}, "source": "...", "energy": ...}` 形式で
R2の `<content_hash>.parameters.<digest>.json` に保存され
（`parameters_key`、内容アドレスなので後続投稿が上書きしない）、シミュレーションと比較は束縛後の回路で実行される。
パラメータ無しではシミュレーションを skipped として理由を記録する。
構造ハッシュは数値版Ansatzと一致する。

**observables**: ハミルトニアンはPauli和
`[{"pauli": "ZZ", "coeff": 1.0}, ...]`（文字列位置iがqubit i）。
正規形（同項マージ・ゼロ除去・ソート）のハッシュがIDで、
`observables` テーブルに body 単位で保存される。厳密期待値は内蔵
statevectorで計算し、各ベンチマークランの `result.expectations` に
counts由来の推定値（対角項のみ。X/Y項は基底変換測定が必要なため
推定不可としてnull）を入れる。比較APIは期待値誤差
`|推定値 − 厳密値|` を忠実度/TVDと並べて返す。

## 隔離ランタイム・重み・ユニタリ等価・Claim・コミュニティ投稿

**隔離ランタイム**: `SANDBOX_RUNTIME=runsc`（gVisor）や
Firecracker系ランタイム（kata-fc等）を指定すると
`docker run --runtime=<name>` で実行され、結果の isolation ラベルに
実際に使った境界が記録される。GitHub-hosted runnerには
runsc/Firecrackerが無いため、これらはself-hosted runnerが必要。
候補とランナーはread-onlyマウント、書き込み可能は結果ディレクトリのみ。

**学習済み重み**: JSON/NPZを回路本体に紐づけてR2へホストできる
（`qcp weights upload/download <circuit-id>`）。NPZはコンテナ検証と
配列ヘッダ（名前/shape/dtype）抽出のみ行い、pickleを含むobject配列は
拒否する。ロードは数値dtypeのみ対応し、パラメータ値として取り出せる。

**ユニタリ等価**: 全基底状態への適用でユニタリ行列を構成し、
大域位相を正規化してハッシュ化する（`unitary_hash`、10量子ビットまで）。
ゲート分解やトランスパイルが違っても数学的に同じ回路は同じハッシュに
なり、`GET /api/circuits/<id>/equivalence` で紐づく。11量子ビット以上・
非ユニタリ・未束縛パラメータではハッシュ無し＝等価を主張しない。

**Claim**: 著者が個人トークンで `POST /api/circuits/<id>/claims`
（`qcp claim`）から確認申請・修正QASM提案ができ、管理者が
`POST /api/claims/<id>/decide` でverified/rejectedを判定する。

**コミュニティ投稿**: 他の研究者が個人トークンで
`POST /api/circuits/<id>/benchmarks`（`qcp contribute`）から実機結果等を
追記でき、`contributed_by` 付きで比較ビューに並ぶ。counts合計と
shotsの一致を検証する。

## 手動投稿・ライセンス判定・リンク補完の拡張

**外部からの手動投稿**: 個人トークン保持者はWeb UIフォームまたは
`qcp submit circuit.qasm --arxiv-id ... --title ...` で投稿でき、
`submissions` テーブルにpendingで積まれる。解析・登録はワーカー
（`pipeline.py process-submissions`、cron想定）が行い、エッジAPIでは
解析コードを実行しない。失敗した投稿は理由付きでrejectedになる。

**ライセンス判定の自動化**: GitHub APIのLicensee判定
（`license.spdx_id`）を第一信号とし、NOASSERTION/未検出の場合は
LICENSE本文のテキスト分類にフォールバックする。どちらでも判定
できない場合はunknown（デフォルト著作権）として扱う。

**リンク発見の補完**: arXiv HTML / OpenAlexに加え、Papers with Code
（paperswithcode.co API v1、officialリポジトリ優先）とarXiv PDF
（FlateDecode展開＋リンク注釈走査、依存ライブラリ無し）を追加した。
PDFは重いため `--pdf-fallback` 指定時、安いソースで見つからなかった
論文にだけ使う。実測（2026-12-23）: PDF走査はHTML版と同じ3リポジトリを
回収、Papers with CodeはTransformer論文でofficial実装
（tensorflow/tensor2tensor）を返した。

**サンドボックス**: AST候補のPython実行は隔離コンテナ
（Docker/gVisor/Firecracker系ランタイム、ネットワーク遮断、
リソース制限、シークレット無し）でのみ行い、生成された回路
オブジェクトをフックしてQASMにダンプする（前節参照）。

## 1行ロード・リーダーボード・データセット

```python
import qcp
qc = qcp.load("circuit_id", framework="qiskit")   # cirq/pennylane/braket/qasm
bundle = qcp.load("circuit_id", with_data=True)    # +最適パラメータ/重み/実測データ/引用
```

ホスト済み最適パラメータがあれば束縛済みで返るため、最適化をやり直さず
そのまま実行できる。`GET /api/circuits/<id>/dataset` はQASM＋
パラメータ＋重み＋benchmark_runs＋BibTeX引用を1つの再現性バンドルで返す。

**タスク別リーダーボード**: `GET /api/circuits/<id>/leaderboard` は
同一Ansatz構造（structure_hash）の中で、検証済み到達エネルギー
（verified_energy）の低い順にランキングし、
パラメータ/重み/実測データの有無と1行ロード方法を併記する。
「何時間も最適化したパラメータ」と「実機マシンタイムの測定データ」が
勝者の回路と一緒に1行で手に入ることが、ダウンロードと投稿の
インセンティブになる。

## 権限分離・レスポンス分割・エネルギー検証

**Scopes**: トークンに `admin / worker / user` のロールを持たせる
（発行時に `role` 指定、デフォルトuser、マスタートークンはadmin）。
一般ユーザーは submissions・claims・benchmarks・weights・observables
のみ。ingest・hardware・投稿キューの処理はworker以上、トークン発行と
Claim判定はadminのみ。

**レスポンス分割**: 詳細APIはデフォルトで軽量版を返し、SVG本文は
オブジェクトストアのURL（CDNキャッシュ可能）、counts等の巨大な結果は
`/api/circuits/<id>/benchmarks` やdatasetバンドルから取得する。
`?full=1` で従来のインライン形式に戻せる。

**VQEエネルギーの検証**: リーダーボードに載るのは、登録された
observablesとパラメータからシミュレータで再計算した期待値と
申告エネルギーが一致（許容誤差1e-3）したものだけ。検証できない
申告は記録されるがランキングからは除外され、除外件数が返る。
同一bodyへの再投稿では、申告値・検証フラグ・再計算値・
parameters_key を1組として原子的にマージする（未検証の申告が
既存の検証済み記録のフラグを引き継いだり、パラメータを
上書きしたりしない。到着順によらない）。

## 比較・SVG・保存の堅牢化

- **不正counts**: benchmarks投稿時にビット列キーと非負整数を検証し、
  比較側でも負・NaN・無限大を含む分布は除外する（500にしない）。
- **参照ランの保護**: 理想基準（reference）に選ばれるのは
  プラットフォーム生成ランだけ。コミュニティ投稿が
  noise=None・巨大shotsを名乗っても基準を乗っ取れない。
- **ビット順**: 正規形はbig-endian表示（Qiskit準拠）。Cirq/Braket/
  PennyLane系はlittle-endianとしてキーを反転して比較し、
  `bit_order`（投稿時 `--bit-order`）で明示もできる。
- **SVG**: `<tspan>` / `<clipPath>` と `clip-path="url(#id)"`
  （同一文書内フラグメントのみ）を許可し、Qiskit/Matplotlib系SVGの
  文字位置・クリッピングを壊さない。外部url()は引き続き除去。
- **孤児ファイル防止**: オブジェクト（R2/ローカル）の書き込みは
  DB書き込み成功後に遅延実行し、DB失敗時にゴミを残さない。

## 運用まわりの堅牢化

- **SQLite**: WAL + busy_timeout 30s + synchronous=NORMAL。
  リーダーボードは集計JOINの1クエリ（N+1なし）で、
  structure_hash / (body_hash,status) にインデックス。
- **公開URL**: `PUBLIC_BASE_URL` 環境変数が最優先、なければ
  `X-Forwarded-Proto` を尊重するので、本番HTTPSでBibTeX引用や
  共有URLが http:// にならない。
- **スニペット単一ソース**: テンプレートは `snippets.json` が正で、
  `tools/sync_snippets.py` が `web/functions/_snippets.js` を生成。
  ドリフトするとテストが落ちる。
- **共有ページCSP + SVGテキスト上限**: 共有HTMLにCSP/nosniff/
  Referrer-Policy、SVG内テキストは1ノード2,000字・合計20,000字で
  打ち切り（`text-truncated` として報告）。

## レート制限・大容量対策

- **アプリ側レート制限**: IP単位トークンバケット。集計系
  （comparison/leaderboard/dataset/benchmarks）は30/分・バースト10、
  書き込み60/分、読み取り300/分。超過は429 + Retry-After。
  ローカルは `rate_limit.py`、Pagesは `_middleware.js`（isolate内近似）。
- **Cloudflare WAF**: 本番の第一防衛線。ただし自分のゾーン
  （カスタムドメイン）が必要で `*.pages.dev` では使えない。
  無料枠はRate Limiting 1ルール（IP・10秒）なので集計系パスに使う。
  設定手順と式は `cloudflare/waf-rate-limiting.md`。
- **署名付きURL**: `SIGNING_SECRET` + `REQUIRE_SIGNED_DOWNLOADS=1`
  で dataset/weights がトークンか期限付き署名URL必須になる
  （発行は `POST /api/circuits/<id>/signed-url`、既定15分）。

その他の注意:

- **実機実行のポーリング待機を Actions に置かない。** 実機キューは
  数時間〜数日かかり得るが、Actions の1ジョブ上限は6時間。投入ジョブと
  ポーリング用 cron を分け、job ID を DB に保存する状態機械にする。
- **冪等性**: 行 ID は arxiv+repo+commit+path+content-hash の複合ハッシュ、
  R2 オブジェクトは content-hash キー。週次ジョブを再実行しても重複登録
  されず、別論文が同一回路を公開していれば来歴は別行として残る（実証済み）。
- **来歴の固定**: repo の HEAD ではなく commit SHA を保存。ベンチマーク数値は
  engine / shots / seed とセットで保存しないと比較できない。
- **ライセンス**: 論文メタデータは CC0 だが、リポジトリのコードは各ライセンス
  に従う。license ファイルの有無を記録している。再配布条件の確認は要る。
- **大きなペイロード**: SVG/QASM が大きい場合は API POST ではなく
  R2 への直接アップロード（署名付き URL）+ メタデータ POST に分ける。
- **Supabase 無料枠の pause**: 1週間低活動でプロジェクトが pause する。
  週次 ingest 自体が DB 活動になるが、失敗が続くと止まる。監視を入れること。
- **Next.js**: Pages 上の SSR はアダプタが要る。検索 UI 程度なら静的書き出し +
  Pages Functions で足り、R2 バインディングも同一プラットフォームで済む。
  Vercel Hobby は非商用制限がある点も注意。

## 無料枠の実数（2026-12 時点で確認）

| サービス | 無料枠 | この用途での当たり |
|---|---|---|
| GitHub Actions | public repo は標準ランナー無料・無制限、private は月2,000分相当、1ジョブ6時間上限 | 週15論文規模なら private でも余裕 |
| arXiv API | キー不要、**3秒に1リクエスト・単一接続**（全マシン合算） | クライアント側で間隔を強制済み |
| Supabase | DB 500MB、1週間低活動で pause、egress 5GB | メタデータのみなら数万回路分 |
| Cloudflare R2 | 10GB/月、Class A 100万・Class B 1,000万回/月、egress 無料 | SVG+QASM で1回路数十KB → 数十万回路分 |

## ローカル実行（アカウント不要）

```bash
# 1. ローカルサーバ (SQLite=Supabase 代替, data/objects=R2 代替)
PLATFORM_API_TOKEN=dev-token python3 local_server.py        # :8787

# 2. サンプル回路 (Bell / GHZ-4 / variational) を検証して登録
python3 worker/pipeline.py demo
#    → http://127.0.0.1:8787/ で検索、/api/badge/<id>.svg でバッジ

# 3. 個別コマンド
python3 worker/pipeline.py collect --max-results 50         # arXiv 実取得 + ヒット率
python3 worker/pipeline.py extract https://github.com/owner/repo
python3 worker/pipeline.py validate worker/samples/bell.qasm
python3 tests/test_pipeline.py
python3 tests/test_schema_and_sanitize.py
python3 tests/test_og_and_snippets.py
python3 tests/test_canonical_and_compare.py
python3 tests/test_structure_license_sandbox.py
python3 tests/test_discovery_fallback_hardware.py
python3 tests/test_cli_params_observables.py
python3 tests/test_community.py
python3 tests/test_submission_discovery.py
python3 tests/test_load_leaderboard.py
python3 tests/test_scopes_energy.py
python3 tests/test_compare_hardening.py
python3 tests/test_snippets_sync.py
python3 tests/test_rate_limit_signed.py
# サンドボックス単体確認（要 qiskit/cirq/pennylane 入りインタプリタ）
python3 worker/pipeline.py sandbox-test path/to/candidate.py
```

Qiskit + Aer が入っていれば Aer で、無ければ内蔵 statevector
シミュレータ（主要ゲート部分集合、20 qubit まで）で実行する。
どちらで計算したかは結果 JSON の `simulation.engine` に残る。

## 本番デプロイ手順

1. Supabase プロジェクト作成 → `web/supabase/schema.sql` を実行
   （pg_trgm 拡張を有効化してから trigram インデックスを作成）。
2. R2 バケット作成 → Cloudflare Pages プロジェクトに `CIRCUITS` として
   バインドし、`web/` をデプロイ。Pages の secrets に
   `INGEST_TOKEN` / `SUPABASE_URL` / `SUPABASE_ANON_KEY` /
   `SUPABASE_SERVICE_ROLE_KEY` を設定。
3. このリポジトリを GitHub に置き、Actions の variable
   `PLATFORM_API_URL` と secret `PLATFORM_API_TOKEN`（= `INGEST_TOKEN`）を設定。
   `.github/workflows/weekly-collect.yml` が週1で回る。

未検証: 実 Supabase / R2 / Pages への接続（アカウントが必要なため）。
Pages Functions はローカルサーバと同一の HTTP 契約で書いてあり、
契約側はローカルで実証済み。

Thank you to arXiv for use of its open access interoperability.
