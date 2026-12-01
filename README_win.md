# upload to confluence（Windows 11 用）

HTML / Markdown を、Confluence Cloud の親ページ・フォルダ配下に子ページとして作成・反映する。
Linux / WSL 向けの手順は [README.md](README.md) を参照。

> **この手順は Windows 上では実行確認していない**（作成・確認は Linux 環境）。
> コマンドは公式ドキュメントの標準的な方法に沿って書いている。動かないときは「困ったとき」を参照。

以降のコマンドは、**PowerShell**（Windows Terminal で開く「PowerShell」）で実行する。管理者権限は不要。

## 準備

### 1. uv のインストール

Python の実行環境とライブラリの管理に [uv](https://docs.astral.sh/uv/) を使う。
`uv --version` でバージョンが表示されれば、インストール済み。

未インストールの場合は、次のどちらかで入れる（公式: https://docs.astral.sh/uv/getting-started/installation/ ）。

```powershell
# winget を使う（Windows 11 に標準で入っている）
winget install --id=astral-sh.uv -e

# または、公式のインストールスクリプト
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

- インストール後は、**PowerShell を開き直す**と `uv` コマンドが使える。
- Python 本体は、uv が `.python-version`（3.12）に従って自動で用意する。別途のインストールは不要。
- 社内プロキシなどで `astral.sh` に接続できない場合は、社内で許可された方法で入れる。

### 2. Node.js のインストール（Markdown 内の Mermaid を図にする場合のみ）

HTML だけをアップロードするなら不要。`npm --version` でバージョンが表示されれば、インストール済み。

```powershell
winget install OpenJS.NodeJS.LTS
```

インストール後は、PowerShell を開き直す。

### 3. Google Chrome（HTML 内の SVG の図 / Mermaid の図を画像にする場合）

Chrome を入れる。入っていない場合は、Windows 11 に標準で入っている **Microsoft Edge** が自動で使われる。

```powershell
winget install Google.Chrome
```

標準の場所（`C:\Program Files\Google\Chrome\Application\chrome.exe` など）に入っていれば自動で見つかる。
別の場所に入れた場合は、環境変数 `CHROME_PATH` に `chrome.exe`（または `msedge.exe`）のパスを指定する（「困ったとき」参照）。

Chrome / Edge が無い場合は、SVG は注記に、Mermaid はコード表示に置き換えて処理を続ける（警告が出る）。

### 4. プロジェクトの環境構築

このプロジェクトのフォルダへ移動して実行する（`<プロジェクトのフォルダ>` は、実際に置いた場所に読み替える）。

```powershell
cd <プロジェクトのフォルダ>
uv sync                  # .venv を作成し、依存ライブラリ（pyproject.toml / uv.lock）を入れる
npm install mermaid      # Markdown 内の Mermaid を図にするために使う mermaid.js を入れる（下記）
```

### mermaid.js の取得方法（`npm install mermaid`）

Markdown 内の Mermaid（```` ```mermaid ````）を図にするために必要（HTML だけをアップロードするなら不要）。

- 実行すると `node_modules\mermaid\` が作られ（`package.json` / `package-lock.json` も作成・更新される）、
  `node_modules\mermaid\dist\mermaid.min.js` を自動で見つけて使う。以降の設定は不要。
- 社内プロキシ経由でしか npm のレジストリに接続できない環境では、npm のプロキシ設定が必要な場合がある。
- 版を固定したい場合は、版を指定して入れる（例: `npm install mermaid@10.9.1`）。
  版によって図の見た目（線の形、ラベルの折り返しなど）が少し変わる。Linux で動作を確認した版は 12.4.0。
- `node_modules` を置かない場合は、`mermaid.min.js` を別途入手して、このフォルダか `vendor\mermaid\` に置くか、
  環境変数 `MERMAID_JS` でファイルのパスを指定する。
- 確認: 次を実行し、警告（`mermaid.js が見つからない`）が出ずに `mermaid_*.png` の添付が表示されれば図になっている。
  ```powershell
  uv run python upload_to_confluence.py "<URL>" "<Mermaidを含む.md>" --dry-run
  ```

### 5. 環境変数の設定

Confluence へ反映するときに必要な環境変数:

| 変数 | 内容 |
|---|---|
| `CONFLUENCE_USER_EMAIL` | Confluence のユーザーのメールアドレス |
| `CONFLUENCE_API_TOKEN` | Atlassian の API トークン |
| `CONFLUENCE_BASE_URL` | （任意）`https://xxx.atlassian.net/wiki`。省略時は親URLから推定 |

#### API トークンの取得方法

`CONFLUENCE_API_TOKEN` には、Atlassian アカウントの API トークンを使う（Confluence のログインパスワードではない）。

1. Confluence にログインしているアカウントで、次のページを開く。
   https://id.atlassian.com/manage-profile/security/api-tokens
   （Confluence 右上のアイコン →「アカウント設定」→「セキュリティ」→「API トークンの作成と管理」からも開ける）
2. 「**API トークンを作成**（Create API token）」をクリックする。
   「スコープ付きの API トークンを作成」ではなく、**スコープ指定なし**の方を選ぶ。
   このスクリプトは `https://xxx.atlassian.net/wiki` に直接アクセスするため、スコープ付きトークンは使えない。
3. 名前（例: `confluence-upload`）と有効期限を入力して作成する。
4. 表示されたトークンをコピーする。**この画面を閉じると二度と表示されない**ので、必ずこの時点で控える。

`CONFLUENCE_USER_EMAIL` は、同じアカウントのメールアドレスを指定する。

#### 環境変数の設定例（PowerShell）

ずっと使う場合は、ユーザー環境変数として保存する（**設定後に開いた PowerShell から有効**になる）。

```powershell
[Environment]::SetEnvironmentVariable("CONFLUENCE_USER_EMAIL", "you@example.com", "User")
[Environment]::SetEnvironmentVariable("CONFLUENCE_API_TOKEN", "取得したトークン", "User")
```

そのPowerShellの中だけで一時的に使う場合（閉じると消える）:

```powershell
$env:CONFLUENCE_USER_EMAIL = "you@example.com"
$env:CONFLUENCE_API_TOKEN  = "取得したトークン"
```

GUI で設定する場合は、スタートメニューで「環境変数」と検索 →「アカウントの環境変数を編集」から追加する。

注意:

- トークンはパスワードと同じ扱いにする。リポジトリや共有フォルダ、チャットには書かない。
- 有効期限が切れた場合や、漏れた可能性がある場合は、上のページで該当トークンを取り消して、作り直す。
- 認証に失敗する（`401` が出る）ときは、メールアドレスとトークンの組み合わせが同じアカウントのものか確認する。

## 実行

プロジェクトのフォルダで、次を実行する（URL とパスは `"` で囲む）。

```powershell
uv run python upload_to_confluence.py "<親ページ/フォルダのURL>" "<ファイル.html | ファイル.md>" [--title "タイトル"]
```

例:

```powershell
uv run python upload_to_confluence.py "https://xxx.atlassian.net/wiki/spaces/XX/pages/123456/Parent" "C:\Users\you\docs\sample.md"
```

主なオプション:

- `--dry-run` : Confluence に接続せず、変換結果（Storage Format）だけを `--save-storage` のパスに保存する。環境変数は不要。
- `--run-scripts` : HTML 内の JavaScript で生成される内容も反映する（Chrome で描画した後の DOM を変換）。
- `--title` : 子ページのタイトル（省略時はファイル名から、先頭の「数字_」を除いたもの）。

### 複数のファイルをまとめて実行する

PowerShell 用のスクリプト [upload_to_confluence.ps1](upload_to_confluence.ps1) を使うと、複数のファイルを、
それぞれ個別にアップロードできる（Linux / WSL 用の `upload_to_confluence` と同等の処理）。

```powershell
.\upload_to_confluence.ps1 <親ページ/フォルダのURL> <ファイル1> <ファイル2> ...
```

例（どのフォルダからでも実行できる。ファイルのパスは相対パスでもよい）:

```powershell
$url = "https://xxx.atlassian.net/wiki/spaces/XX/pages/123456/Parent"

<プロジェクトのフォルダ>\upload_to_confluence.ps1 $url sample\0201_a.md sample\0202_b.md ..\docs\report.html
<プロジェクトのフォルダ>\upload_to_confluence.ps1 $url sample\*.md                  # フォルダ内の .md をすべて
<プロジェクトのフォルダ>\upload_to_confluence.ps1 --dry-run $url sample\*.md         # 先に変換だけ確認する（Confluence には接続しない）
```

**スクリプトの実行ポリシーについて:** Windows 11 の既定の設定では、PowerShell のスクリプト（`.ps1`）の実行が
「このシステムではスクリプトの実行が無効になっているため…」と拒否されることがある。次のどちらかで対処する。

```powershell
# 方法1: 1回だけ、実行ポリシーを無視して実行する
powershell -NoProfile -ExecutionPolicy Bypass -File .\upload_to_confluence.ps1 $url sample\*.md

# 方法2: 現在のユーザーについて、ローカルのスクリプトを許可する（1回設定すれば以降は不要）
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

動作:

1. 呼び出したフォルダから見たファイルのパスを、すべて絶対パスにする（`*.md` などのワイルドカードもここで展開する）。
   **1つでも存在しないファイルがあれば、何も実行せずに終了する。**
2. このスクリプトのあるフォルダ（プロジェクトのフォルダ）へ移動し、ファイルごとに次を実行する。
   ```powershell
   uv run python upload_to_confluence.py <URL> <ファイル1の絶対パス>
   uv run python upload_to_confluence.py <URL> <ファイル2の絶対パス>
   ```
3. 途中のファイルが失敗しても、残りのファイルは続けて実行する。最後に「N 件中 M 件 成功」と、失敗したファイルの一覧を表示する。
   1 件でも失敗したときの終了コードは 1。

補足:

- `--dry-run` や `--run-scripts` のように**値を取らないオプション**は、そのまま各ファイルの実行に渡す。
  `--title "タイトル"` のように値を取るオプションは、ファイルと区別できないため渡せない
  （1 つのファイルに `--title` を付けたいときは、上の `uv run python upload_to_confluence.py …` を直接使う）。
- `--dry-run` で `--save-storage` を付けない場合、変換結果は**プロジェクトのフォルダの `storage_preview.xml`** に書かれ、ファイルごとに上書きされる。
- 呼び出す Python スクリプトは、環境変数 `UPLOAD_SCRIPT` で変更できる（既定: `upload_to_confluence.py`）。
- プロジェクトのフォルダは、このスクリプトの置き場所から自動で決まる（Linux 版のように書き換える必要はない）。
- 日本語が文字化けしないよう、実行中だけ `PYTHONUTF8=1` とコンソールの出力を UTF-8 にしている（終了時に元へ戻す）。
- Linux 版の `upload_to_confluence`（bash）と `makefile` は、Windows の PowerShell では使えない
  （WSL や Git Bash から使う場合は、Linux 版の手順 [README.md](README.md) に従う）。
- **このスクリプトは Windows 上では実行確認していない**（作成・確認は Linux 環境のため）。動かない場合は、エラーの内容を連絡してほしい。

## 困ったとき

| 症状 | 対処 |
|---|---|
| `uv` / `npm` が見つからない | インストール後に PowerShell を開き直す。それでも出る場合は、インストーラの案内に従って PATH を確認する |
| SVG / Mermaid の図が画像にならず、警告が出る | Chrome / Edge が標準の場所に無い可能性。`$env:CHROME_PATH = "C:\...\chrome.exe"`（ユーザー環境変数に保存してもよい）で指定する |
| 日本語が文字化けする、`UnicodeEncodeError` が出る | `$env:PYTHONUTF8 = "1"` を設定してから実行する |
| 社内プロキシで接続できない | `$env:HTTPS_PROXY = "http://proxy:8080"` のように設定する（`requests` / `uv` / `npm` が参照する。npm は `npm config set proxy` / `https-proxy` も使える） |
| `401` が出る | メールアドレスとトークンが同じアカウントのものか確認する。トークンの期限切れも確認する |
| スクリプトの実行がポリシーで拒否される | uv のインストールスクリプトは `-ExecutionPolicy ByPass` を付けた形で実行する（上記）。`.ps1` を直接実行する場合は、実行ポリシーの設定が必要 |

## Python 以外に必要なもの（任意）

| 用途 | 必要なもの |
|---|---|
| HTML 内の SVG の図を画像にする / `--run-scripts` / Mermaid の図 | Google Chrome または Microsoft Edge。探す順: 環境変数 `CHROME_PATH` → PATH 上の `chrome` / `msedge` など → 標準のインストール先（Chrome、Edge） |
| Markdown 内の Mermaid の図を画像にする | `mermaid.js`（`globalThis.mermaid` を公開する単一ファイル版）。探す場所: 環境変数 `MERMAID_JS` → このフォルダの `mermaid.min.js` / `mermaid.js` → `vendor\mermaid\mermaid.min.js` → `node_modules\mermaid\dist\mermaid.min.js` / `mermaid.js`（`npm install mermaid` した場合） |

Chrome や mermaid.js が無い場合は、SVG は注記に、Mermaid はコード表示に置き換えて処理を続ける（警告が出る）。
