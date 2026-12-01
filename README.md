# upload to confluence

HTML / Markdown を、Confluence Cloud の親ページ・フォルダ配下に子ページとして作成・反映する。

## Confluenceアップロード機能の改善点
従来、Confluence機能でHTML/Markdownファイルをアップロードした際に、元ファイルの内容が正しく反映されない以下の課題に対応した。

|    **項目**     |          **従来の課題**          |                         **今回の対応内容**                         |
| :-----------: | :-------------------------: | :---------------------------------------------------------: |
| **画像ファイルの参照** | 画像を個別にキャプチャして手動で貼り付ける手間があった | HTML/Markdownファイルからの**相対パス**で参照画像を自動検知し、Confluenceへアップロードする |
| **Mermaid図**  |   Mermaid図がそのままでは反映されなかった   |    Markdown内のMermaid図を**画像へ変換**したうえでConfluenceへアップロードする     |
|  **文字色・背景色**  |    文字色などの装飾が正常に反映されなかった     |         HTMLで指定された**文字色や背景色**をConfluence側にもそのまま反映する         |
| **表の列幅・背景色**  |    全列が均等幅になり、背景色も無視されていた    |      セル内の**文字数に応じて列幅を自動調整**し、HTML等で指定された**表の背景色**も反映する。また、列の全てのセルが英数組合せの１単語だけの場合は、中央寄りで表示する。      |


Windows 11（PowerShell）で使う場合は [README_win.md](README_win.md) を参照。

## 使い方

```
uv run python upload_to_confluence.py <親ページ/フォルダのURL> <ファイル.html | ファイル.md> [--title タイトル]
```

例:

```
uv run python upload_to_confluence.py  https://xxx.atlassian.net/wiki/spaces/XX/pages/123456/Parent  report.html
```

主なオプション:

- `--dry-run` : Confluence に接続せず、変換結果（Storage Format）だけを `--save-storage` のパスに保存する（省略時は `storage_preview.xml`）。環境変数は不要。
- `--run-scripts` : HTML 内の JavaScript で生成される内容も反映する（Chrome で描画した後の DOM を変換）。
- `--title` : 子ページのタイトル。省略時はファイル名から作る（先頭の `0205_` のような「数字_」は除く）。

アップロード時の動作:

- **配置先:** 指定した URL のページ（またはフォルダ）の**直下**に、子ページとして作る。
- **同名のページがある場合:**
  - 指定した URL の直下にあれば、そのページを更新する（再実行しても重複しない）。
  - 別の場所（スペース内の他のページの配下）にあれば、Confluence はスペース内で同じタイトルを許さないため、
    そのページには触れず、タイトル末尾に ` (2)`、` (3)` … を付けて、指定した URL の直下に新規作成する。
- **アップロードしない章:** 見出しが `AI Prompt`、`Related Notes` の章は、見出しごと除く。
- **Markdown:** `![[画像.png|640]]`（Obsidian 形式の画像）、`> [!abstract]` などのコールアウト（情報パネルになる）、
  ` ```mermaid ` の図（画像になる）に対応する。`[[内部リンク|表示名]]` は表示名の文字列になる。

## 複数のファイルをまとめて実行する

シェルスクリプト [upload_to_confluence](upload_to_confluence)（拡張子なし）を使うと、複数のファイルを、
それぞれ個別にアップロードできる。
但し、下記コマンド内の`PROJECT_DIR = このプロジェクトフォルダ`を設定してください。

```
./upload_to_confluence <親ページ/フォルダのURL> <ファイル1> <ファイル2> ...
```

例（どのフォルダからでも実行できる。ファイルのパスは相対パスでもよい）:

```
URL="https://xxx.atlassian.net/wiki/spaces/XX/pages/123456/Parent"

./upload_to_confluence "$URL" sample/0201_a.md sample/0202_b.md ../docs/report.html
./upload_to_confluence "$URL" sample/*.md          # フォルダ内の .md をすべて
./upload_to_confluence --dry-run "$URL" sample/*.md   # 先に変換だけ確認する（Confluence には接続しない）
```

動作:

1. 呼び出したフォルダから見たファイルのパスを、すべて絶対パスにする。**1つでも存在しないファイルがあれば、何も実行せずに終了する。**
2. このプロジェクトのフォルダへ移動し、ファイルごとに次を実行する。
   ```
   uv run python upload_to_confluence.py <URL> <ファイル1の絶対パス>
   uv run python upload_to_confluence.py <URL> <ファイル2の絶対パス>
   ```
3. 途中のファイルが失敗しても、残りのファイルは続けて実行する。最後に「N 件中 M 件 成功」と、失敗したファイルの一覧を表示する。
   1 件でも失敗したときの終了コードは 1。

補足:

- `--dry-run` や `--run-scripts` のように**値を取らないオプション**は、そのまま各ファイルの実行に渡す。
  `--title タイトル` のように値を取るオプションは、ファイルと区別できないため渡せない
  （1 つのファイルに `--title` を付けたいときは、上の `uv run python upload_to_confluence.py …` を直接使う）。
- 各ファイルのタイトルは、ファイル名から作られる（`0201_a.md` → `a`）。タイトルが重複する場合の動作は、上の「同名のページがある場合」のとおり。
- `--dry-run` で `--save-storage` を付けない場合、変換結果は**プロジェクトのフォルダの `storage_preview.xml`** に書かれ、ファイルごとに上書きされる。
- 呼び出す Python スクリプトは、環境変数 `UPLOAD_SCRIPT` で変更できる（既定: `upload_to_confluence.py`）。
- どこからでも `upload_to_confluence` だけで呼べるようにするには、PATH の通った場所にシンボリックリンクを置く。
  ```
  ln -s /home/tanaka/admin/confluence_upload/upload_to_confluence ~/bin/upload_to_confluence
  ```
- スクリプト内でプロジェクトのフォルダを `PROJECT_DIR="/home/tanaka/admin/confluence_upload"` と決め打ちにしている。
  別の場所に置いた場合は、このスクリプトの `PROJECT_DIR` を書き換える。

## 環境構築

### uv のインストール

Python の実行環境とライブラリの管理に [uv](https://docs.astral.sh/uv/) を使う。`uv --version` でバージョンが表示されれば、インストール済み。

未インストールの場合は、次のどれかで入れる（公式: https://docs.astral.sh/uv/getting-started/installation/ ）。

```
# 公式のインストールスクリプト（Linux / macOS / WSL）
curl -LsSf https://astral.sh/uv/install.sh | sh

# pipx / pip が使える場合
pipx install uv        # または: pip install --user uv
```

- インストール後、シェルを開き直す（または `source ~/.bashrc`）と `uv` コマンドが使える。
- Python 本体は、uv が `.python-version`（3.12）に従って自動で用意する。別途のインストールは不要。
- 社内プロキシなどで `astral.sh` に接続できない場合は、`pipx install uv` / `pip install --user uv` を使うか、
  社内で許可された方法で入れる。

### プロジェクトの環境構築

```
uv sync               # .venv を作成し、依存ライブラリ（pyproject.toml / uv.lock）を入れる
npm install mermaid   # Markdown 内の Mermaid を図にするために使う mermaid.js を入れる（下記）
```

### mermaid.js の取得方法（`npm install mermaid`）

Markdown 内の Mermaid（```` ```mermaid ````）を図にするために必要（HTML だけをアップロードするなら不要）。Node.js / npm が必要。

- 実行すると `node_modules/mermaid/` が作られ（`package.json` / `package-lock.json` も作成・更新される）、
  `node_modules/mermaid/dist/mermaid.min.js` を自動で見つけて使う。以降の設定は不要。
- 社内プロキシ経由でしか npm のレジストリに接続できない環境では、npm のプロキシ設定が必要な場合がある。
- 版を固定したい場合は、版を指定して入れる（例: `npm install mermaid@10.9.1`）。
  版によって図の見た目（線の形、ラベルの折り返しなど）が少し変わる。動作を確認した版は 12.4.0。
- `node_modules` を置かない場合は、`mermaid.min.js` を別途入手して、このフォルダか `vendor/mermaid/` に置くか、
  環境変数 `MERMAID_JS` でファイルのパスを指定する。
- 確認: `uv run python upload_to_confluence.py <URL> <Mermaidを含む.md> --dry-run` を実行し、
  警告（`mermaid.js が見つからない`）が出ずに `mermaid_*.png` の添付が表示されれば図になっている。

Confluence へ反映するときに必要な環境変数:

| 変数 | 内容 |
|---|---|
| `CONFLUENCE_USER_EMAIL` | Confluence のユーザーのメールアドレス |
| `CONFLUENCE_API_TOKEN` | Atlassian の API トークン |
| `CONFLUENCE_BASE_URL` | （任意）`https://xxx.atlassian.net/wiki`。省略時は親URLから推定 |

### API トークンの取得方法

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

環境変数の設定例（`~/.bashrc` などに書いて、シェルを開き直すか `source ~/.bashrc` する）:

```
export CONFLUENCE_USER_EMAIL="you@example.com"
export CONFLUENCE_API_TOKEN="取得したトークン"
```

注意:

- トークンはパスワードと同じ扱いにする。リポジトリや共有フォルダ、チャットには書かない。
- 有効期限が切れた場合や、漏れた可能性がある場合は、上のページで該当トークンを取り消して、作り直す。
- 認証に失敗する（`401` が出る）ときは、メールアドレスとトークンの組み合わせが同じアカウントのものか確認する。



## Python 以外に必要なもの（任意）

| 用途 | 必要なもの |
|---|---|
| HTML 内の SVG の図を画像にする / `--run-scripts` / Mermaid の図 | Google Chrome または Chromium（`google-chrome`, `chromium` などが PATH にあること。別の場所にある場合は、環境変数 `CHROME_PATH` にそのパスを指定する） |
| Markdown 内の Mermaid の図を画像にする | `mermaid.js`（`globalThis.mermaid` を公開する単一ファイル版）。探す場所: 環境変数 `MERMAID_JS` → このフォルダの `mermaid.min.js` / `mermaid.js` → `vendor/mermaid/mermaid.min.js` → `node_modules/mermaid/dist/mermaid.min.js` / `mermaid.js`（`npm install mermaid` した場合） |

Chrome や mermaid.js が無い場合は、SVG は注記に、Mermaid はコード表示に置き換えて処理を続ける（警告が出る）。
mermaid.js の入れ方は「準備」の「mermaid.js の取得方法」を参照。
