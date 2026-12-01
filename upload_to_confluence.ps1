# 複数のファイル（HTML / Markdown）を、それぞれ個別に Confluence へアップロードする（Windows 11 / PowerShell 用）。
# Linux / WSL 用の upload_to_confluence（bash）と同等の処理。
#
#   .\upload_to_confluence.ps1 [オプション...] URL ファイル1 ファイル2 ...
#
# 呼び出したときのカレントフォルダから見たファイルのパス（相対パスでも可、*.md のようなワイルドカードも可）を
# 絶対パスにしてから、このスクリプトのあるフォルダ（プロジェクトのフォルダ）へ移動し、ファイルごとに次を実行する。
#
#   uv run python upload_to_confluence.py URL ファイル1の絶対パス
#   uv run python upload_to_confluence.py URL ファイル2の絶対パス
#
# オプション: "-" で始まる引数（例: --dry-run, --run-scripts）は、値を取らないものに限り、
#             そのまま各ファイルの実行に渡す。
#
# 環境変数: UPLOAD_SCRIPT で呼び出す Python スクリプトを変更できる（既定: upload_to_confluence.py）。

# プロジェクトのフォルダ = このスクリプトのあるフォルダ
$ProjectDir = $PSScriptRoot
$UploadScript = if ($env:UPLOAD_SCRIPT) { $env:UPLOAD_SCRIPT } else { 'upload_to_confluence.py' }

function Show-Usage {
    Write-Host '使い方: .\upload_to_confluence.ps1 [オプション...] URL ファイル1 [ファイル2 ...]'
    Write-Host '  例: .\upload_to_confluence.ps1 "https://xxx.atlassian.net/wiki/spaces/XX/pages/123/title" a.md ..\b.html'
    Write-Host '  例: .\upload_to_confluence.ps1 --dry-run "https://..." sample\*.md'
}

# 引数を、オプション（"-" で始まるもの）とそれ以外に分ける
$options = @()
$positional = @()
foreach ($a in $args) {
    $s = [string]$a
    if ($s -eq '-h' -or $s -eq '--help' -or $s -eq '-?') { Show-Usage; exit 0 }
    elseif ($s.StartsWith('-')) { $options += $s }
    else { $positional += $s }
}

if ($positional.Count -lt 2) {
    Show-Usage
    exit 2
}

$url = $positional[0]
$files = $positional[1..($positional.Count - 1)]

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host '[エラー] uv が見つかりません。README_win.md の「uv のインストール」を参照してください。' -ForegroundColor Red
    exit 1
}

# 1. 移動する前（呼び出し元のカレントフォルダ基準）に、すべてのファイルを絶対パスにする。
#    1つでも存在しなければ、何も実行せずに終了する。
$absFiles = New-Object System.Collections.Generic.List[string]
$missing = $false
foreach ($f in $files) {
    if (Test-Path -LiteralPath $f -PathType Leaf) {
        $absFiles.Add((Resolve-Path -LiteralPath $f).ProviderPath)
    }
    elseif ([System.Management.Automation.WildcardPattern]::ContainsWildcardCharacters($f)) {
        # PowerShell はスクリプトの引数のワイルドカードを展開しないため、ここで展開する
        $found = @(Resolve-Path -Path $f -ErrorAction SilentlyContinue |
            Where-Object { Test-Path -LiteralPath $_.ProviderPath -PathType Leaf })
        if ($found.Count -eq 0) {
            Write-Host "[エラー] ファイルが見つかりません: $f" -ForegroundColor Red
            $missing = $true
        }
        else {
            foreach ($m in $found) { $absFiles.Add($m.ProviderPath) }
        }
    }
    else {
        Write-Host "[エラー] ファイルが見つかりません: $f" -ForegroundColor Red
        $missing = $true
    }
}
if ($missing) { exit 1 }

# 2. プロジェクトのフォルダへ移動し、ファイルごとに個別に実行する。
#    失敗しても残りのファイルは続行し、最後にまとめて報告する。
$failed = @()
$prevOutputEncoding = [Console]::OutputEncoding
$prevPythonUtf8 = $env:PYTHONUTF8
Push-Location -LiteralPath $ProjectDir
try {
    # 日本語の表示・入出力が文字化けしないよう、UTF-8 にそろえる（終了時に元へ戻す）
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
    if (-not $env:PYTHONUTF8) { $env:PYTHONUTF8 = '1' }

    foreach ($abs in $absFiles) {
        Write-Host "=== $abs"
        & uv run python $UploadScript @options $url $abs
        if ($LASTEXITCODE -ne 0) { $failed += $abs }
    }
}
finally {
    Pop-Location
    try { [Console]::OutputEncoding = $prevOutputEncoding } catch { }
    $env:PYTHONUTF8 = $prevPythonUtf8
}

Write-Host ''
Write-Host ("完了: {0} 件中 {1} 件 成功" -f $absFiles.Count, ($absFiles.Count - $failed.Count))
if ($failed.Count -gt 0) {
    Write-Host '失敗したファイル:' -ForegroundColor Red
    foreach ($f in $failed) { Write-Host "  $f" -ForegroundColor Red }
    exit 1
}
