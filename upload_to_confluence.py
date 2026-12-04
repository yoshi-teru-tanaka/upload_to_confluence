import argparse
import hashlib
from html import escape as html_escape
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup, NavigableString, Tag
import requests

ENV_BASE_URL = os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/")
EMAIL = os.environ.get("CONFLUENCE_USER_EMAIL", "")
TOKEN = os.environ.get("CONFLUENCE_API_TOKEN", "")

AUTH = (EMAIL, TOKEN)
JSON_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
UPLOAD_HEADERS = {"X-Atlassian-Token": "nocheck"}


@dataclass
class ParentLocation:
    base_url: str
    space_key: str | None
    parent_id: str
    parent_type: str  # "folder" | "page" | "unknown"


def check_response(resp: requests.Response) -> None:
    """HTTPエラー時に、Confluence が返した理由（レスポンス本文）も含めて例外にする"""
    if resp.ok:
        return
    detail = resp.text.strip().replace("\n", " ")[:500]
    raise requests.HTTPError(
        f"{resp.status_code} {resp.reason} ({resp.request.method} {resp.url}) {detail}", response=resp
    )


def extract_base_url_from_url(page_url: str) -> str:
    """
    親ページ／フォルダURLからConfluence CloudのAPIベースURL（例: https://xxx.atlassian.net/wiki）を推定する。
    """
    parsed = urlparse(page_url.strip())
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"不正なURLです: {page_url}")

    origin = f"{parsed.scheme}://{parsed.netloc}"

    match = re.search(r"^(/.*?/wiki|/wiki)(?:/|$)", parsed.path)
    if match:
        return f"{origin}{match.group(1)}"

    return origin


def extract_parent_info_from_url(page_url: str) -> ParentLocation:
    """
    ConfluenceのページまたはフォルダURLから、base_url・space_key・parent_id・parent_typeを抽出する。
    対応例:
      - https://xxx.atlassian.net/wiki/spaces/~626792eb185ac2006930935c/folder/3424846510
      - https://xxx.atlassian.net/wiki/spaces/~626792eb185ac2006930935c/pages/3424191778/check1
      - https://xxx.atlassian.net/wiki/pages/viewpage.action?pageId=123456789
    """
    parsed = urlparse(page_url.strip())
    base_url = (ENV_BASE_URL or extract_base_url_from_url(page_url)).rstrip("/")

    # スペースキーの抽出（~を含むパーソナルスペースにも対応）
    space_match = re.search(r"/spaces/([^/]+)", parsed.path)
    space_key = unquote(space_match.group(1)) if space_match else None

    # /folder/<ID> または /pages/<ID> の抽出
    item_match = re.search(r"/(folder|pages)/(\d+)(?:/|$)", parsed.path)
    if item_match:
        raw_kind, parent_id = item_match.group(1), item_match.group(2)
        parent_type = "folder" if raw_kind == "folder" else "page"
        return ParentLocation(
            base_url=base_url,
            space_key=space_key,
            parent_id=parent_id,
            parent_type=parent_type,
        )

    # クエリパラメータ pageId へのフォールバック
    qs = parse_qs(parsed.query)
    if "pageId" in qs and qs["pageId"]:
        candidate = qs["pageId"][0].strip()
        if candidate.isdigit():
            return ParentLocation(
                base_url=base_url,
                space_key=space_key,
                parent_id=candidate,
                parent_type="page",
            )

    raise ValueError(
        f"URLから親ID（/pages/<数字> または /folder/<数字>）を抽出できませんでした: {page_url}"
    )


def parse_inline_style(style_str: str) -> dict[str, str]:
    styles = {}
    if not style_str:
        return styles
    for item in style_str.split(";"):
        if ":" in item:
            k, v = item.split(":", 1)
            styles[k.strip().lower()] = v.strip()
    return styles


def build_inline_style(styles: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in styles.items() if v) + (";" if styles else "")


def normalize_color_and_table_styles(soup: BeautifulSoup) -> None:
    """文字色とテーブルセル背景色をConfluence Storage Format向けに正規化する"""
    for font in soup.find_all("font"):
        color = font.get("color")
        span = soup.new_tag("span")
        if color:
            span["style"] = f"color: {color.strip()};"
        span.extend(font.contents)
        font.replace_with(span)

    allowed_text_props = {
        "color",
        "background-color",
        "text-align",
        "font-weight",
        "font-style",
        "text-decoration",
    }
    for tag in soup.find_all(
        ["span", "p", "div", "strong", "em", "li", "h1", "h2", "h3", "h4", "h5", "h6"]
    ):
        styles = parse_inline_style(tag.get("style", ""))
        if not styles:
            continue
        if "background" in styles and "background-color" not in styles:
            bg_val = styles["background"]
            if re.match(r"^(#[0-9a-fA-F]{3,8}|rgb\(|rgba\(|[a-zA-Z]+)$", bg_val):
                styles["background-color"] = bg_val

        filtered = {k: v for k, v in styles.items() if k in allowed_text_props}
        if filtered:
            tag["style"] = build_inline_style(filtered)
        elif "style" in tag.attrs:
            del tag["style"]

    for table in soup.find_all("table"):
        if "class" in table.attrs:
            del table["class"]

    for cell in soup.find_all(["th", "td"]):
        styles = parse_inline_style(cell.get("style", ""))
        bgcolor = cell.get("bgcolor")

        bg_color = styles.get("background-color") or bgcolor
        if not bg_color and "background" in styles:
            bg_candidate = styles["background"]
            if re.match(r"^(#[0-9a-fA-F]{3,8}|rgb\(|rgba\(|[a-zA-Z]+)$", bg_candidate):
                bg_color = bg_candidate

        cell_styles = {}
        if bg_color:
            cell_styles["background-color"] = bg_color
            if bg_color.startswith("#"):
                cell["data-highlight-colour"] = bg_color.lower()
        if "color" in styles:
            cell_styles["color"] = styles["color"]
        if "text-align" in styles:
            cell_styles["text-align"] = styles["text-align"]
        if "width" in styles:
            cell_styles["width"] = styles["width"]

        if cell_styles:
            cell["style"] = build_inline_style(cell_styles)
        elif "style" in cell.attrs:
            del cell["style"]

        if "bgcolor" in cell.attrs:
            del cell["bgcolor"]


def convert_callouts_to_confluence_macro(soup: BeautifulSoup) -> None:
    """info / note / warning / tip クラスのdivを情報パネルマクロへ変換する"""
    macro_types = {"info", "note", "warning", "tip"}
    for div in soup.find_all("div"):
        classes = set(div.get("class") or [])
        matched = classes & macro_types
        if not matched:
            continue
        macro_name = next(iter(matched))

        macro = soup.new_tag("ac:structured-macro")
        macro["ac:name"] = macro_name
        rich_body = soup.new_tag("ac:rich-text-body")
        rich_body.extend(div.contents)
        macro.append(rich_body)
        div.replace_with(macro)


def center_column_headers(container: Tag) -> None:
    """列名（見出し行のセル）を中央揃えにする。見出し行 = thead 内、または全セルが th の行。
    本文行の先頭にある行見出し(th)は対象外"""
    for table in container.find_all("table"):
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue  # 入れ子の表の行は、その表の処理で扱う
            cells = tr.find_all(["th", "td"], recursive=False)
            if not cells:
                continue
            in_thead = tr.find_parent("thead") is not None and tr.find_parent("table") is table
            if not (in_thead or all(c.name == "th" for c in cells)):
                continue
            for cell in cells:
                styles = parse_inline_style(cell.get("style", ""))
                styles["text-align"] = "center"
                cell["style"] = build_inline_style(styles)


NUMERIC_TEXT_RE = re.compile(r"[0-9][0-9.,%+\-−±$¥€/〜~()\s]*|[+\-−±$¥€]\s*[0-9][0-9.,%+\-−±$¥€/〜~()\s]*")
PLACEHOLDER_TEXTS = {"", "·", "・", "-", "−", "–", "—", "ー", "－", "n/a", "N/A"}


def is_numeric_text(text: str) -> bool:
    """数字・%・通貨記号・区切りだけで書かれた文字列か（例: 78.7%, 1,234, $0.0304, 28/108(26%), 10〜20）"""
    return bool(NUMERIC_TEXT_RE.fullmatch(text.strip())) and any(ch.isdigit() for ch in text)


def is_symbol_text(text: str) -> bool:
    """文字・数字を含まず、記号だけで書かれた文字列か（例: ○ × △ ◎ ✓ → ・ —）"""
    chars = [ch for ch in text if not ch.isspace()]
    return bool(chars) and not any(ch.isalnum() for ch in chars)


SHORT_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*")


def is_short_token_text(text: str) -> bool:
    """1文字だけ、またはアルファベット・数字で表された1単語か（例: S, 高, L1S, A2, gemma4, qwen3.6）"""
    t = text.strip()
    return len(t) == 1 or bool(SHORT_WORD_RE.fullmatch(t))


def center_numeric_columns(container: Tag) -> None:
    """本文セルが次のいずれかだけの列は、列全体（見出しも）を中央揃えにする。
      - 数字・パーセンテージ  - 記号（○ × △ など）
      - 1文字  - アルファベット・数字で表された1単語（L1S, A2 など）
    ゼロや空欄を表す記号（· - など）は判定を妨げない"""
    for table in container.find_all("table"):
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        occupied: set[tuple[int, int]] = set()
        placed: list[tuple[Tag, bool, int, int]] = []  # (セル, 見出し行か, 開始列, 列数)
        for r, tr in enumerate(rows):
            cells = tr.find_all(["th", "td"], recursive=False)
            is_header_row = bool(cells) and (
                tr.find_parent("thead") is not None or all(c.name == "th" for c in cells)
            )
            c = 0
            for cell in cells:
                while (r, c) in occupied:
                    c += 1
                try:
                    colspan = max(1, int(cell.get("colspan", 1)))
                    rowspan = max(1, int(cell.get("rowspan", 1)))
                except ValueError:
                    colspan = rowspan = 1
                for dr in range(rowspan):
                    for dc in range(colspan):
                        occupied.add((r + dr, c + dc))
                placed.append((cell, is_header_row, c, colspan))
                c += colspan

        columns: dict[int, list[Tag]] = {}
        numeric_seen: dict[int, bool] = {}
        blocked: set[int] = set()
        for cell, is_header_row, start, span in placed:
            if is_header_row:
                continue
            if span != 1:
                blocked.update(range(start, start + span))  # 結合セルを含む列は判定しない
                continue
            text = cell.get_text(" ", strip=True)
            columns.setdefault(start, []).append(cell)
            if text in PLACEHOLDER_TEXTS:
                continue
            if is_numeric_text(text) or is_symbol_text(text) or is_short_token_text(text):
                numeric_seen[start] = True
            else:
                blocked.add(start)

        numeric_cols = {c for c in columns if numeric_seen.get(c) and c not in blocked}
        for cell, _is_header_row, start, span in placed:
            if span == 1 and start in numeric_cols:
                styles = parse_inline_style(cell.get("style", ""))
                styles["text-align"] = "center"
                cell["style"] = build_inline_style(styles)


LEADING_NUMBER_RE = re.compile(r"^\d+_")


def title_from_filename(path: Path) -> str:
    """ファイル名からタイトルを作る。先頭の「数字_」（例: 0205_）は除く。除くと空になる場合はそのまま使う"""
    stem = path.stem
    return LEADING_NUMBER_RE.sub("", stem, count=1) or stem


# アップロードしない章（見出しの文字列。大文字小文字・前後の空白・末尾のコロンは区別しない）
EXCLUDED_SECTION_TITLES = {"ai prompt", "related notes"}


def _normalize_heading(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(":：").strip().lower()


def remove_excluded_sections(container: Tag) -> list[str]:
    """EXCLUDED_SECTION_TITLES に一致する見出しの章を、見出しごと削除する。
    範囲は、その見出しから、同じ階層以上（h2 なら h1・h2）の次の見出しの手前まで。削除した章の見出しを返す"""
    removed: list[str] = []
    levels = {f"h{i}": i for i in range(1, 7)}
    for heading in list(container.find_all(list(levels))):
        if heading.parent is None:  # 既に他の章と一緒に削除済み
            continue
        if _normalize_heading(heading.get_text(" ")) not in EXCLUDED_SECTION_TITLES:
            continue
        level = levels[heading.name]
        removed.append(heading.get_text(" ", strip=True))
        for sibling in list(heading.next_siblings):
            if isinstance(sibling, Tag) and sibling.name in levels and levels[sibling.name] <= level:
                break
            sibling.extract()
        heading.decompose()
    return removed


def remove_table_of_contents(container: Tag) -> int:
    """目次（サイドバーの aside / nav で、内部リンク（#...）だけでできているもの）を削除する。削除した数を返す。
    Confluence では目次マクロや見出しで代替できるため、アップロードしない"""
    removed = 0
    for el in list(container.find_all(["aside", "nav"])):
        if el.parent is None:
            continue
        links = el.find_all("a")
        if len(links) >= 3 and all(str(a.get("href", "")).startswith("#") for a in links):
            el.decompose()
            removed += 1
    return removed


def convert_captions_to_paragraphs(soup: BeautifulSoup) -> None:
    """<caption>（表の見出し）は Confluence で扱えないため、表の直前の段落にする"""
    for caption in soup.find_all("caption"):
        table = caption.find_parent("table")
        paragraph = soup.new_tag("p")
        paragraph.extend(list(caption.contents))
        caption.decompose()
        if table is not None:
            table.insert_before(paragraph)


def convert_details_to_expand_macro(soup: BeautifulSoup) -> None:
    """<details><summary> は Confluence では破棄されるため、展開マクロへ変換する（summary が見出しになる）"""
    for details in soup.find_all("details"):
        summary = details.find("summary", recursive=False)
        title = summary.get_text(" ", strip=True) if summary else ""
        if summary:
            summary.decompose()

        macro = soup.new_tag("ac:structured-macro")
        macro["ac:name"] = "expand"
        if title:
            param = soup.new_tag("ac:parameter")
            param["ac:name"] = "title"
            param.string = title
            macro.append(param)
        rich_body = soup.new_tag("ac:rich-text-body")
        rich_body.extend(list(details.contents))
        macro.append(rich_body)
        details.replace_with(macro)


def build_attachment_filename(local_img: Path, base_dir: Path, uniquify_by_path: bool = False) -> str:
    """添付ファイル名を決定する"""
    if not uniquify_by_path:
        return local_img.name

    try:
        rel_str = local_img.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        rel_str = local_img.resolve().as_posix()

    short_hash = hashlib.md5(rel_str.encode("utf-8")).hexdigest()[:8]
    return f"{short_hash}_{local_img.name}"


def get_existing_attachment(base_url: str, page_id: str, attachment_name: str) -> dict | None:
    """ページに同名の添付ファイルが存在するか検索し、見つかればその情報を返す"""
    url = f"{base_url}/rest/api/content/{page_id}/child/attachment"
    resp = requests.get(
        url,
        auth=AUTH,
        headers={"Accept": "application/json"},
        params={"filename": attachment_name},
        timeout=30,
    )
    check_response(resp)
    results = resp.json().get("results", [])
    for item in results:
        if item.get("title") == attachment_name:
            return item
    return None


def upsert_attachment(base_url: str, page_id: str, file_path: Path, attachment_name: str) -> str:
    """添付ファイルの重複を回避しつつ作成または更新を行う"""
    existing = get_existing_attachment(base_url, page_id, attachment_name)

    with file_path.open("rb") as f:
        if existing:
            attachment_id = existing["id"]
            update_url = f"{base_url}/rest/api/content/{page_id}/child/attachment/{attachment_id}/data"
            resp = requests.post(
                update_url,
                auth=AUTH,
                headers=UPLOAD_HEADERS,
                files={"file": (attachment_name, f)},
                timeout=30,
            )
            check_response(resp)
            print(f"[添付更新] {attachment_name} (id={attachment_id})")
        else:
            create_url = f"{base_url}/rest/api/content/{page_id}/child/attachment"
            resp = requests.post(
                create_url,
                auth=AUTH,
                headers=UPLOAD_HEADERS,
                files={"file": (attachment_name, f)},
                timeout=30,
            )
            check_response(resp)
            created = resp.json().get("results", [{}])[0]
            print(f"[添付新規] {attachment_name} (id={created.get('id', 'unknown')})")

    return attachment_name


def validate_storage_xml(storage_xhtml: str) -> None:
    """ConfluenceのStorage FormatがXMLとしてパース可能か検証する"""
    wrapped = (
        '<root xmlns:ac="http://atlassian.com/content" '
        'xmlns:ri="http://atlassian.com/resource/identifier">'
        f"{storage_xhtml}"
        "</root>"
    )
    ET.fromstring(wrapped)


# ---------------------------------------------------------------------------
# <style> ブロック（CSSクラス / CSS変数 var() / color-mix()）の展開
#
# Confluence は <style> もクラスも解釈しないため、元HTMLの見た目（文字色・背景色）を
# 保つには、CSSをあらかじめ各要素の style 属性として解決しておく必要がある。
# ライトテーマ（既定）で描画した結果を再現する（prefers-color-scheme: dark は対象外）。
# ---------------------------------------------------------------------------

NAMED_COLORS = {
    "white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0), "green": (0, 128, 0),
    "blue": (0, 0, 255), "yellow": (255, 255, 0), "orange": (255, 165, 0), "purple": (128, 0, 128),
    "gray": (128, 128, 128), "grey": (128, 128, 128), "silver": (192, 192, 192),
    "navy": (0, 0, 128), "teal": (0, 128, 128), "maroon": (128, 0, 0), "lime": (0, 255, 0),
    "aqua": (0, 255, 255), "cyan": (0, 255, 255), "fuchsia": (255, 0, 255), "magenta": (255, 0, 255),
    "olive": (128, 128, 0), "pink": (255, 192, 203), "brown": (165, 42, 42),
}
WHITE = (255.0, 255.0, 255.0, 1.0)
Color = tuple[float, float, float, float]


def parse_color(text: str) -> Color | None:
    s = text.strip().lower()
    if s == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    if s in NAMED_COLORS:
        r, g, b = NAMED_COLORS[s]
        return (float(r), float(g), float(b), 1.0)
    m = re.fullmatch(r"#([0-9a-f]{3,8})", s)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            h += "ff"
        if len(h) == 8:
            return (
                float(int(h[0:2], 16)), float(int(h[2:4], 16)),
                float(int(h[4:6], 16)), int(h[6:8], 16) / 255,
            )
        return None
    m = re.fullmatch(r"rgba?\(\s*([^)]*)\)", s)
    if m:
        parts = [p for p in re.split(r"[\s,/]+", m.group(1).strip()) if p]
        if len(parts) in (3, 4):
            try:
                rgb = [
                    float(p[:-1]) * 2.55 if p.endswith("%") else float(p) for p in parts[:3]
                ]
                alpha = 1.0
                if len(parts) == 4:
                    alpha = float(parts[3][:-1]) / 100 if parts[3].endswith("%") else float(parts[3])
            except ValueError:
                return None
            return (rgb[0], rgb[1], rgb[2], alpha)
    return None


def color_to_hex(color: Color, over: Color = WHITE) -> str:
    """アルファ付きの色は白（紙面）に合成して #rrggbb にする"""
    r, g, b, a = color
    if a < 1:
        r, g, b = (c * a + o * (1 - a) for c, o in zip((r, g, b), over[:3]))
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, round(c))) for c in (r, g, b)))


def _to_linear(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _from_linear(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)


def _rgb_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    r, g, b = _to_linear(r), _to_linear(g), _to_linear(b)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def _oklab_to_rgb(L: float, a: float, b: float) -> tuple[float, float, float]:
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (
        _from_linear(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_),
        _from_linear(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_),
        _from_linear(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_),
    )


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """括弧の外にある sep だけで分割する"""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def mix_colors(space: str, c1: Color, p1: float | None, c2: Color, p2: float | None) -> Color:
    if p1 is None and p2 is None:
        p1, p2 = 50.0, 50.0
    elif p1 is None:
        p1 = 100.0 - p2
    elif p2 is None:
        p2 = 100.0 - p1
    total = p1 + p2
    if total <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    w1, w2 = p1 / total, p2 / total
    alpha = c1[3] * w1 + c2[3] * w2
    # CSS Color 4: 補間は「アルファを掛けた値（premultiplied）」で行い、最後にアルファで割る
    if space == "oklab":
        comps1, comps2 = _rgb_to_oklab(*c1[:3]), _rgb_to_oklab(*c2[:3])
    else:  # srgb ほか（近似）
        comps1, comps2 = c1[:3], c2[:3]
    if alpha <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    mixed = [(x * c1[3] * w1 + y * c2[3] * w2) / alpha for x, y in zip(comps1, comps2)]
    r, g, b = _oklab_to_rgb(*mixed) if space == "oklab" else mixed
    return (r, g, b, alpha)


def evaluate_color_mix(value: str) -> str:
    """値に含まれる color-mix(...) を #rrggbb に置き換える（内側から順に）"""
    while True:
        start = value.find("color-mix(")
        if start < 0:
            return value
        # 最も内側の color-mix から処理する
        inner_start = value.rfind("color-mix(")
        depth, end = 0, None
        for i in range(inner_start, len(value)):
            if value[i] == "(":
                depth += 1
            elif value[i] == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end is None:
            return value
        args = split_top_level(value[inner_start + len("color-mix("):end])
        replacement = "transparent"
        try:
            space = args[0].strip().split()[1]
            parsed = []
            for arg in args[1:3]:
                m = re.fullmatch(r"\s*(.*?)\s*(?:(\d+(?:\.\d+)?)%)?\s*", arg, flags=re.S)
                m2 = re.fullmatch(r"\s*(?:(\d+(?:\.\d+)?)%\s+)?(.*?)\s*", m.group(1), flags=re.S)
                pct = m.group(2) or m2.group(1)
                color = parse_color(m2.group(2))
                if color is None:
                    raise ValueError(arg)
                parsed.append((color, float(pct) if pct is not None else None))
            mixed = mix_colors(space, parsed[0][0], parsed[0][1], parsed[1][0], parsed[1][1])
            r, g, b, a = mixed
            replacement = color_to_hex(mixed) if a >= 1 else f"rgba({r:.0f}, {g:.0f}, {b:.0f}, {a:.3f})"
        except (ValueError, IndexError, AttributeError):
            print(f"[警告] color-mix を解釈できません: {value[inner_start:end + 1]}", file=sys.stderr)
        value = value[:inner_start] + replacement + value[end + 1:]


VAR_RE = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)")


def resolve_css_value(value: str, custom_props: dict[str, str]) -> str | None:
    """var() を展開し、color-mix() を評価する。未定義変数があれば None"""
    for _ in range(20):
        failed = False

        def repl(m: re.Match) -> str:
            nonlocal failed
            if m.group(1) in custom_props:
                return custom_props[m.group(1)]
            if m.group(2) is not None:
                return m.group(2).strip()
            failed = True
            return ""

        new_value = VAR_RE.sub(repl, value)
        if failed:
            return None
        if new_value == value:
            break
        value = new_value
    return evaluate_color_mix(value).strip()


def parse_css_declarations(body: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for item in split_top_level(body, ";"):
        if ":" not in item:
            continue
        name, val = item.split(":", 1)
        val = re.sub(r"\s*!important\s*$", "", val.strip(), flags=re.I)
        name = name.strip()
        # カスタムプロパティ(--x)は大文字小文字を区別する。通常のプロパティだけ小文字にそろえる
        decls[name if name.startswith("--") else name.lower()] = val
    return decls


def parse_css_rules(css: str) -> list[tuple[str, dict[str, str]]]:
    """<style> の通常ルールを (selector, declarations) で返す。@media などの at-rule は対象外"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@(import|charset)[^;]*;", "", css)
    rules, i, n = [], 0, len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        depth, k = 1, j + 1
        while k < n and depth:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        prelude, body = css[i:j].strip(), css[j + 1:k - 1]
        i = k
        if prelude.startswith("@"):
            continue
        rules.append((prelude, parse_css_declarations(body)))
    return rules


def selector_specificity(selector: str) -> tuple[int, int, int]:
    s = re.sub(r'\[[^\]]*\]', " [a] ", selector)
    ids = len(re.findall(r"#[\w-]+", s))
    classes = (
        len(re.findall(r"\.[\w-]+", s))
        + s.count("[a]")
        + len(re.findall(r"(?<!:):(?!not\b|is\b|where\b)[\w-]+", s))
    )
    types = len(re.findall(r"(?:^|[\s>+~(])[a-zA-Z][\w-]*", s))
    return ids, classes, types


UNSUPPORTED_SELECTOR_RE = re.compile(r"::|:hover|:focus|:active|:visited|data-theme=.dark|prefers-")


def is_bold(value: str | None) -> bool:
    if not value:
        return False
    v = value.strip().lower()
    return v in ("bold", "bolder") or (v.isdigit() and int(v) >= 600)


BLOCK_TAGS_WITH_BG_TABLE = {
    "div", "section", "pre", "blockquote", "figure", "aside", "article", "details", "dl",
    "header", "footer", "nav", "main",
}
# 段組みレイアウトを本文の最上位へ取り出すときに、外してよい構造用の祖先タグ
LAYOUT_UNWRAP_TAGS = {"div", "section", "main", "article", "header", "aside"}
TEXT_BLOCK_TAGS = {
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "figcaption", "summary", "caption",
}
BLOCK_LEVEL_TAGS = TEXT_BLOCK_TAGS | BLOCK_TAGS_WITH_BG_TABLE | {
    "table", "thead", "tbody", "tfoot", "tr", "ul", "ol", "hr", "ac:structured-macro",
    "ac:layout-section", "ac:layout-cell",
}


def compute_element_styles(soup: BeautifulSoup, css: str) -> dict[int, dict[str, str]]:
    """全要素について、CSS（クラス・変数含む）＋インラインstyleを解決した最終スタイルを返す"""
    matched: dict[int, list[tuple[tuple[int, int, int], int, dict[str, str]]]] = {}
    elements = {id(el): el for el in soup.find_all(True)}
    order = 0
    for selector_text, decls in parse_css_rules(css):
        for selector in split_top_level(selector_text, ","):
            selector = selector.strip()
            if not selector or UNSUPPORTED_SELECTOR_RE.search(selector):
                continue
            try:
                targets = soup.select(selector)
            except Exception:  # soupsieve が解釈できないセレクタは無視
                continue
            spec = selector_specificity(selector)
            for el in targets:
                matched.setdefault(id(el), []).append((spec, order, decls))
            order += 1

    own: dict[int, dict[str, str]] = {}
    for key, el in elements.items():
        merged: dict[str, str] = {}
        for _spec, _order, decls in sorted(matched.get(key, []), key=lambda x: (x[0], x[1])):
            merged.update(decls)
        merged.update(parse_inline_style(el.get("style", "")))
        own[key] = merged

    # カスタムプロパティは継承される
    custom_cache: dict[int, dict[str, str]] = {}

    def custom_props(el: Tag) -> dict[str, str]:
        key = id(el)
        if key in custom_cache:
            return custom_cache[key]
        parent = el.parent if isinstance(el.parent, Tag) else None
        props = dict(custom_props(parent)) if parent is not None else {}
        props.update({k: v for k, v in own.get(key, {}).items() if k.startswith("--")})
        custom_cache[key] = props
        return props

    resolved: dict[int, dict[str, str]] = {}
    for key, el in elements.items():
        cp = custom_props(el)
        out: dict[str, str] = {}
        for prop, raw in own[key].items():
            if prop.startswith("--"):
                continue
            if prop in ("color", "background", "background-color", "font-weight", "font-style",
                        "text-align", "text-decoration", "border", "display"):
                value = resolve_css_value(raw, cp)
                if value is not None:
                    out[prop] = value
        resolved[key] = out
    return resolved


def parse_background_color(value: str | None) -> Color | None:
    """background(-color) の値から色を取り出す（アルファ付き）。
    グラデーションは色の平均で単色に近似し、画像(url)は対象外"""
    if not value or "url(" in value:
        return None
    tokens = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|[a-zA-Z]+", value)
    colors = [c for c in map(parse_color, tokens) if c is not None]
    if not colors:
        return None
    if "gradient" in value:
        n = len(colors)
        return tuple(sum(c[i] for c in colors) / n for i in range(4))  # type: ignore[return-value]
    return colors[0]


def composite(top: Color, under: Color) -> Color:
    """top（半透明可）を、不透明な under の上に重ねた色"""
    a = top[3]
    return tuple(top[i] * a + under[i] * (1 - a) for i in range(3)) + (1.0,)  # type: ignore[return-value]


def extract_visible_color(value: str | None, is_background: bool = False) -> str | None:
    """文字色の値から #rrggbb を取り出す。透明は None"""
    if not value:
        return None
    color = parse_background_color(value) if is_background else parse_color(value)
    if color is None or color[3] == 0:
        return None
    hex_value = color_to_hex(color)
    if is_background and hex_value == "#ffffff":
        return None
    return hex_value


def inline_stylesheet(soup: BeautifulSoup, container: Tag, css: str) -> None:
    """CSSの色・背景・太字・配置を、Confluence が保持できる形（span / td属性 / 表ラッパ）へ展開する"""
    styles = compute_element_styles(soup, css)

    base_color = None
    body = soup.body
    if body is not None:
        base_color = extract_visible_color(styles.get(id(body), {}).get("color"), False)

    BLOCK_LEVEL = BLOCK_LEVEL_TAGS

    def has_block_child(el: Tag) -> bool:
        return any(isinstance(c, Tag) and c.name in BLOCK_LEVEL for c in el.children)

    def is_carrier(el: Tag) -> bool:
        """文字色を span で直接付けられる要素（ブロック要素を子に持たないもの）"""
        return el.name not in BLOCK_LEVEL - TEXT_BLOCK_TAGS - {"div"} and not has_block_child(el)

    # CSS の color は継承されるため、全要素の「実効の文字色」を上から順に求める
    effective: dict[int, str | None] = {}
    for el in container.find_all(True):
        own_color = extract_visible_color(styles.get(id(el), {}).get("color"), False)
        parent = el.parent
        parent_color = (
            effective.get(id(parent), base_color) if isinstance(parent, Tag) and parent is not soup
            else base_color
        )
        effective[id(el)] = own_color or parent_color

    # 背景色も、半透明のものは祖先の背景の上に重ねた実際の見た目の色にする
    effective_bg: dict[int, Color] = {}
    own_bg_present: dict[int, bool] = {}
    for el in container.find_all(True):
        st_el = styles.get(id(el), {})
        own = parse_background_color(st_el.get("background-color") or st_el.get("background"))
        parent = el.parent
        parent_bg = effective_bg.get(id(parent), WHITE) if isinstance(parent, Tag) else WHITE
        if own is not None and own[3] > 0:
            effective_bg[id(el)] = composite(own, parent_bg)
            own_bg_present[id(el)] = True
        else:
            effective_bg[id(el)] = parent_bg
            own_bg_present[id(el)] = False

    def visible_bg(el: Tag) -> str | None:
        """el 自身が背景を持ち、かつ親の見た目と違う場合だけ #rrggbb を返す"""
        if not own_bg_present.get(id(el)):
            return None
        parent = el.parent
        parent_bg = effective_bg.get(id(parent), WHITE) if isinstance(parent, Tag) else WHITE
        mine = color_to_hex(effective_bg[id(el)])
        return None if mine == color_to_hex(parent_bg) else mine

    def context_bg(el: Tag) -> str:
        """出力上で el の背後に既にある背景色（最寄りの、背景を出力する祖先。なければ白）"""
        for anc in el.parents:
            if (
                isinstance(anc, Tag)
                and anc is not soup
                and id(anc) in effective_bg
                and (anc.name in ("td", "th") or anc.name in BLOCK_TAGS_WITH_BG_TABLE)
                and visible_bg(anc) is not None
            ):
                return color_to_hex(effective_bg[id(anc)])
        return "#ffffff"

    def context_color(el: Tag) -> str | None:
        """出力上で el の文字が既に持つことになる色（最寄りの carrier 祖先の色。なければ基準色）"""
        for anc in el.parents:
            if isinstance(anc, Tag) and anc is not soup and id(anc) in effective and is_carrier(anc):
                return effective[id(anc)]
        return base_color

    def props(el: Tag) -> tuple[str | None, str | None, bool, str, bool]:
        """(背景色, 追加で必要な文字色, 太字か, text-align, 四方を罫線で囲んだボックスか)"""
        st = styles[id(el)]
        bg = visible_bg(el)
        if el.name in ("td", "th"):
            # セルは、親の表・行から継承される背景も含めて、背後の色と違う場合に背景を付ける
            # （table / tr には背景を持たせられないため）
            mine = color_to_hex(effective_bg[id(el)])
            bg = None if mine == context_bg(el) else mine
        fg = effective.get(id(el))
        if fg == context_color(el):
            fg = None
        bold = is_bold(st.get("font-weight")) and el.name not in (
            "b", "strong", "th", "h1", "h2", "h3", "h4", "h5", "h6", "summary"
        )
        align = (st.get("text-align") or "").lower()
        align = align if align in ("left", "right", "center", "justify") else ""
        border = (st.get("border") or "").strip().lower()
        boxed = bool(border) and not border.startswith(("0", "none", "hidden")) and "none" not in border
        return bg, fg, bold, align, boxed

    def make_cell(bg: str | None) -> Tag:
        td = soup.new_tag("td")
        if bg:
            td["data-highlight-colour"] = bg
            td["style"] = build_inline_style({"background-color": bg})
        return td

    targets = [el for el in container.find_all(True) if id(el) in styles]
    # 以降は DOM を書き換えるため、祖先の情報が失われる前に全要素のスタイルを判定しておく
    props_cache = {id(el): props(el) for el in targets}

    def cached_props(el: Tag) -> tuple[str | None, str | None, bool, str, bool]:
        return props_cache[id(el)]

    # 罫線・背景つきのボックスが並ぶ grid/flex（例: 3枚のカード）は、1行の表（1ボックス=1セル）にする
    handled: set[int] = set()
    for el in targets:
        if id(el) in handled or el.name not in BLOCK_TAGS_WITH_BG_TABLE:
            continue
        if (styles[id(el)].get("display") or "").split()[:1] not in (["grid"], ["flex"]):
            continue
        kids = [c for c in el.children if isinstance(c, Tag)]
        if len(kids) < 2 or any(
            c.name not in BLOCK_TAGS_WITH_BG_TABLE
            or not (cached_props(c)[0] or cached_props(c)[4])
            for c in kids
        ):
            continue
        # 2〜3列で、祖先に装飾がなく外側へ取り出せる場合は、Confluence の段組みレイアウト＋情報パネルにする
        # （参考: 3列レイアウトの各列に情報パネルを置く構成）。それ以外は 1行の表で代用する。
        hoistable = len(kids) in (2, 3) and all(
            isinstance(a, Tag)
            and (a is container or (a.name in LAYOUT_UNWRAP_TAGS and not any(cached_props(a)[:3]) and not cached_props(a)[4]))
            for a in el.parents
            if a is not soup and a.name not in ("html", "body", "[document]")
        )
        if hoistable:
            section = soup.new_tag("ac:layout-section")
            section["ac:type"] = "two_equal" if len(kids) == 2 else "three_equal"
            section["ac:breakout-mode"] = "wide"
            section["ac:breakout-width"] = "760"
            for kid in kids:
                kid_bg, kid_fg, kid_bold, _a, _b = cached_props(kid)
                wrap_contents(soup, kid, fg=kid_fg, bold=kid_bold)
                cell = soup.new_tag("ac:layout-cell")
                cell["ac:valign"] = "top"
                macro = soup.new_tag("ac:structured-macro")
                macro["ac:name"] = "info"
                macro["ac:schema-version"] = "1"
                body = soup.new_tag("ac:rich-text-body")
                body.extend(list(kid.contents))
                macro.append(body)
                cell.append(macro)
                section.append(cell)
                handled.add(id(kid))
            handled.add(id(el))
            el.replace_with(section)
            continue
        table, tbody, tr = soup.new_tag("table"), soup.new_tag("tbody"), soup.new_tag("tr")
        table.append(tbody)
        tbody.append(tr)
        for kid in kids:
            kid_bg, kid_fg, kid_bold, _a, _b = cached_props(kid)
            wrap_contents(soup, kid, fg=kid_fg, bold=kid_bold)
            td = make_cell(kid_bg)
            td.extend(list(kid.contents))
            tr.append(td)
            handled.add(id(kid))
        handled.add(id(el))
        el.replace_with(table)

    for el in targets:
        if id(el) in handled:
            continue
        bg, fg, bold, align, boxed = cached_props(el)

        if "style" in el.attrs:
            del el["style"]

        if el.name in ("td", "th"):
            cell_style = {}
            if bg:
                cell_style["background-color"] = bg
                el["data-highlight-colour"] = bg
            if align:
                cell_style["text-align"] = align
            if cell_style:
                el["style"] = build_inline_style(cell_style)
            wrap_contents(soup, el, fg=fg, bold=bold)
            continue

        # ページ全体を包む本文コンテナ（main / article、または大見出しを含む要素）は、枠の表にしない
        if el.name in BLOCK_TAGS_WITH_BG_TABLE and (
            el.name in ("main", "article") or (el.name != "details" and (bg or boxed) and el.find(["h1", "h2"]))
        ):
            wrap_contents(soup, el, fg=fg, bold=bold)
            continue

        # details は後で展開マクロ（それ自体が枠を持つ）になるため、表では包まない
        if el.name in BLOCK_TAGS_WITH_BG_TABLE and el.name != "details" and (bg or boxed):
            # 背景色つき・罫線で囲んだブロックは 1セルの表に載せて再現する
            # （Confluenceで背景色・枠を持てるのは表セルだけ）
            wrap_contents(soup, el, fg=fg, bold=bold)
            table = soup.new_tag("table")
            tbody = soup.new_tag("tbody")
            tr = soup.new_tag("tr")
            td = make_cell(bg)
            table.append(tbody)
            tbody.append(tr)
            tr.append(td)
            if el.name == "pre":
                el.replace_with(table)
                td.append(el)
            else:
                el.replace_with(table)
                td.extend(list(el.contents))
            continue

        if el.name in TEXT_BLOCK_TAGS or el.name == "span":
            if align and el.name in ("p", "h1", "h2", "h3", "h4", "h5", "h6"):
                el["style"] = build_inline_style({"text-align": align})
            wrap_contents(soup, el, fg=fg, bg=bg, bold=bold, as_self=(el.name == "span"))
        elif el.name in ("code", "a", "b", "strong", "em", "i", "u", "small", "mark", "sub", "sup", "kbd"):
            wrap_contents(soup, el, fg=fg, bg=bg, bold=bold)
        elif el.name in BLOCK_TAGS_WITH_BG_TABLE:
            wrap_contents(soup, el, fg=fg, bold=bold)
        # その他（table, thead, tr 等）は何もしない


def make_text_wrapper(
    soup: BeautifulSoup, fg: str | None, bg: str | None, bold: bool
) -> tuple[Tag, Tag]:
    """(外側のタグ, 中身を入れるタグ) を返す。色・背景は span、太字は strong"""
    style = {}
    if fg:
        style["color"] = fg
    if bg:
        style["background-color"] = bg
    inner = soup.new_tag("span") if (style or not bold) else None
    if inner is not None and style:
        inner["style"] = build_inline_style(style)
    if bold:
        strong = soup.new_tag("strong")
        if inner is not None:
            strong.append(inner)
            return strong, inner
        return strong, strong
    return inner, inner


def wrap_inline_runs(
    soup: BeautifulSoup, el: Tag, fg: str | None, bg: str | None, bold: bool
) -> None:
    """ブロック要素を子に持つ要素では、直下の文字・インライン要素の連なりごとに span を付ける
    （ブロック要素を span で包むと Confluence に破棄されるため）"""
    run: list = []

    def flush() -> None:
        nonlocal run
        if run and any(not (isinstance(n, NavigableString) and not str(n).strip()) for n in run):
            outer, inner = make_text_wrapper(soup, fg, bg, bold)
            run[0].insert_before(outer)
            for n in run:
                inner.append(n.extract())
        run = []

    for child in list(el.children):
        if isinstance(child, Tag) and child.name in BLOCK_LEVEL_TAGS:
            flush()
        else:
            run.append(child)
    flush()


def wrap_contents(
    soup: BeautifulSoup,
    el: Tag,
    fg: str | None = None,
    bg: str | None = None,
    bold: bool = False,
    as_self: bool = False,
) -> None:
    """文字色・背景色・太字を、要素の中身へ span / strong として付与する"""
    if not (fg or bg or bold):
        return
    if (fg or bg) and as_self:
        # span 自身に色を持たせられる
        style = {}
        if fg:
            style["color"] = fg
        if bg:
            style["background-color"] = bg
        el["style"] = build_inline_style(style)
        fg = bg = None
    if not (fg or bg or bold):
        return
    children = list(el.contents)
    if not children:
        return
    if any(isinstance(c, Tag) and c.name in BLOCK_LEVEL_TAGS for c in children):
        wrap_inline_runs(soup, el, fg, bg, bold)
        return
    outer, inner = make_text_wrapper(soup, fg, bg, bold)
    for child in children:
        inner.append(child.extract())
    el.append(outer)


def wrap_in_layout_sections(soup: BeautifulSoup, container: Tag) -> None:
    """段組み(ac:layout-section)がある場合、本文全体をレイアウトで包む。
    Confluence は、レイアウトを使うページでは本文を全てセクション内に置く必要がある。"""
    sections = container.find_all("ac:layout-section")
    if not sections:
        return
    for section in sections:
        while section.parent is not None and section.parent is not container:
            section.parent.unwrap()  # 構造用の祖先 div/section を外し、最上位へ出す

    def fixed_section(nodes: list) -> Tag:
        sec = soup.new_tag("ac:layout-section")
        sec["ac:type"] = "fixed-width"
        sec["ac:breakout-mode"] = "default"
        cell = soup.new_tag("ac:layout-cell")
        for n in nodes:
            cell.append(n)
        sec.append(cell)
        return sec

    result, run = [], []
    for child in list(container.children):
        child.extract()
        if isinstance(child, Tag) and child.name == "ac:layout-section":
            if run:
                result.append(fixed_section(run))
                run = []
            result.append(child)
        elif isinstance(child, NavigableString) and not str(child).strip():
            continue
        else:
            run.append(child)
    if run:
        result.append(fixed_section(run))
    for node in result:
        container.append(node)


TABLE_TOTAL_WIDTH_PX = 760  # Confluence の標準本文幅（固定幅レイアウト）
TABLE_PX_PER_UNIT = 7.5  # 表示幅1単位（半角1文字）あたりの px（14px フォントの目安）
TABLE_CELL_PADDING_PX = 20  # セルの左右余白と罫線の目安
TABLE_WRAPPER_PADDING_PX = 30  # ボックス用ラッパ表の内側に置く表から差し引く、1段あたりの幅（セル余白・罫線の目安）
TABLE_MIN_COL_PX = 56
TABLE_MAX_MIN_COL_PX = 110  # 列ごとの最小幅の上限（長文列でも最小幅は広げすぎない）  # これより狭いと数字や見出しが読みにくい


def text_display_width(text: str) -> int:
    """全角文字を2、半角文字を1として表示幅を数える"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def cell_max_line_width(cell: Tag) -> int:
    """セル内の最長の1行（<br>・段落の区切りごと）の表示幅"""
    lines = cell.get_text("\n").splitlines()
    return max((text_display_width(line.strip()) for line in lines), default=0)


def allocate_column_widths(weights: list[float], total: int, mins: list[int]) -> list[int]:
    """重みに比例して total px を配分する。ただし各列は mins[i] 以上にする"""
    n = len(weights)
    if sum(mins) >= total:
        # 最小幅の合計が収まらない場合は、最小幅の比率で縮める
        widths = [max(1, round(total * m / sum(mins))) for m in mins]
        widths[-1] += total - sum(widths)
        return widths
    fixed: set[int] = set()
    while True:
        free = [i for i in range(n) if i not in fixed]
        remaining = total - sum(mins[i] for i in fixed)
        weight_sum = sum(weights[i] for i in free) or 1
        widths = {i: remaining * weights[i] / weight_sum for i in free}
        too_narrow = [i for i in free if widths[i] < mins[i]]
        if not too_narrow:
            break
        fixed.update(too_narrow)
    result = [mins[i] if i in fixed else round(widths[i]) for i in range(n)]
    result[-1] += total - sum(result)  # 丸め誤差は最終列で吸収
    return result


def is_single_cell_table(table: Tag) -> bool:
    """背景色・枠を再現するための1セルだけの表（ボックス用ラッパ）かどうか"""
    rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
    return len(rows) == 1 and len(rows[0].find_all(["td", "th"], recursive=False)) == 1


def adjust_table_column_widths(soup: BeautifulSoup, container: Tag) -> None:
    """各列の最長テキスト（表示幅）の比率に応じて、表の列幅を colgroup で指定する"""
    for table in container.find_all("table"):
        if table.find("colgroup"):
            continue  # 既に列幅指定のある表は対象外
        # 祖先が1セルのボックス用ラッパ表だけなら、通常の表として扱う（その分、使える幅は狭くなる）
        ancestors = [a for a in table.find_parents("table")]
        if any(not is_single_cell_table(a) for a in ancestors):
            continue  # 複数セルの表の中に入れ子になった表は対象外
        available = TABLE_TOTAL_WIDTH_PX - TABLE_WRAPPER_PADDING_PX * len(ancestors)
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        if not rows:
            continue

        # rowspan / colspan を考慮して、各セルが占める列番号を求める
        occupied: set[tuple[int, int]] = set()
        placed: list[tuple[Tag, int, int]] = []  # (cell, 開始列, 列数)
        n_cols = 0
        for r, tr in enumerate(rows):
            c = 0
            for cell in tr.find_all(["td", "th"], recursive=False):
                while (r, c) in occupied:
                    c += 1
                try:
                    colspan = max(1, int(cell.get("colspan", 1)))
                    rowspan = max(1, int(cell.get("rowspan", 1)))
                except ValueError:
                    colspan = rowspan = 1
                for dr in range(rowspan):
                    for dc in range(colspan):
                        occupied.add((r + dr, c + dc))
                placed.append((cell, c, colspan))
                c += colspan
                n_cols = max(n_cols, c)
        if n_cols < 2:
            continue  # 1列の表（ボックス用ラッパ等）は幅を触らない

        weights = [0.0] * n_cols
        for cell, start, span in placed:
            if span == 1:
                weights[start] = max(weights[start], cell_max_line_width(cell))
        # 結合セルしかない列や、ほぼ空の列にも最低限の重みを与える
        weights = [max(w, 3.0) for w in weights]

        # 各列の自然な幅（文字量から見積もり）。最小幅は、その列の文字量（上限あり）に合わせる
        natural_cols = [w * TABLE_PX_PER_UNIT + TABLE_CELL_PADDING_PX for w in weights]
        mins = [max(TABLE_MIN_COL_PX, min(round(nc), TABLE_MAX_MIN_COL_PX)) for nc in natural_cols]
        # 表全体の幅: 自然な幅。ただし本文幅(760px)を超えず、最小幅の合計は下回らない
        total = max(sum(mins), min(available, round(sum(natural_cols))))
        total = min(total, available)
        widths = allocate_column_widths(weights, total, mins)
        colgroup = soup.new_tag("colgroup")
        for w in widths:
            col = soup.new_tag("col")
            col["style"] = f"width: {w}px;"
            colgroup.append(col)
        table.insert(0, colgroup)
        table["data-table-width"] = str(total)
        table["data-layout"] = "default"


def render_html_with_chrome(path: Path) -> str:
    """ヘッドレスChromeでHTMLを開き（JavaScript実行後の）DOMを返す。元ファイルは読み取りのみ"""
    chrome = find_chrome()
    if chrome is None:
        raise RuntimeError("--run-scripts には Google Chrome / Chromium が必要です")
    result = subprocess.run(
        [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=5000",
         "--dump-dom", path.as_uri()],
        check=True, capture_output=True, timeout=120,
    )
    return result.stdout.decode("utf-8")


def png_width_px(path: Path) -> int:
    """PNGの幅（px）をヘッダから読む"""
    with path.open("rb") as f:
        header = f.read(24)
    return int.from_bytes(header[16:20], "big") if header[:8] == b"\x89PNG\r\n\x1a\n" else 760


MARKDOWN_SUFFIXES = {".md", ".markdown"}


WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")

# Obsidian 形式のコールアウト種別 → Confluence の情報パネル種別
CALLOUT_TYPES = {
    "note": "info", "info": "info", "abstract": "info", "summary": "info", "tldr": "info",
    "todo": "info", "quote": "info", "cite": "info", "example": "info",
    "tip": "tip", "hint": "tip", "important": "tip", "success": "tip", "check": "tip", "done": "tip",
    "warning": "note", "caution": "note", "attention": "note", "question": "note",
    "help": "note", "faq": "note",
    "danger": "warning", "error": "warning", "bug": "warning", "failure": "warning",
    "fail": "warning", "missing": "warning",
}


IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp")
EMBED_RE = re.compile(r"!\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
# Obsidian の画像サイズ指定つき標準リンク: ![代替テキスト|640](パス)  /  ![|640x480](パス)
SIZED_IMAGE_RE = re.compile(r"!\[([^\]|]*)\|(\d+)(?:x(\d+))?\]\(([^)\s]+)\)")


def _img_tag(src: str, alt: str = "", width: str | None = None, height: str | None = None) -> str:
    attrs = f'src="{html_escape(src.strip(), quote=True)}"'
    if alt:
        attrs += f' alt="{html_escape(alt, quote=True)}"'
    if width:
        attrs += f' width="{width}"'
    if height:
        attrs += f' height="{height}"'
    return f"<img {attrs} />"


def _convert_embed(m: re.Match) -> str:
    """![[画像パス|幅]] / ![[画像パス|代替テキスト]] を <img> に。画像以外（ノート埋め込み）は名前の文字列にする"""
    target, alias = m.group(1).strip(), (m.group(2) or "").strip()
    if not target.lower().split("#")[0].endswith(IMAGE_SUFFIXES):
        return (alias or target.rsplit("/", 1)[-1]).strip()
    size = re.fullmatch(r"(\d+)(?:x(\d+))?", alias)
    if size:
        return _img_tag(target, "", size.group(1), size.group(2))
    return _img_tag(target, alias)


def convert_wikilinks(text: str) -> str:
    """Obsidian 記法を標準的な表記に変換する。コードブロックの中は変更しない。
      ![[画像|幅]]            → 画像（幅指定つき）
      ![代替|幅](パス)        → 画像（幅指定つき）
      [[パス/ページ名|表示名]] → 表示名の文字列（Confluence側に対応するリンク先が無いため）"""
    out, fence = [], None
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
        if fence is None and not m:
            line = EMBED_RE.sub(_convert_embed, line)
            line = SIZED_IMAGE_RE.sub(lambda w: _img_tag(w.group(4), w.group(1), w.group(2), w.group(3)), line)
            line = WIKILINK_RE.sub(
                lambda w: (w.group(2) or w.group(1).rsplit("/", 1)[-1]).strip(), line
            )
        out.append(line)
    return "\n".join(out)


def convert_markdown_callouts(body_html: str) -> str:
    """> [!type] タイトル で始まる引用を、情報パネル用の div（class=info 等）に変換する"""
    soup = BeautifulSoup(body_html, "html.parser")
    for quote in soup.find_all("blockquote"):
        first = quote.find("p")
        if first is None:
            continue
        m = re.match(r"\s*\[!(\w+)\][+-]?[ \t]*(.*)", first.get_text("\n"))
        if not m or m.group(1).lower() not in CALLOUT_TYPES:
            continue
        kind = CALLOUT_TYPES[m.group(1).lower()]
        title = m.group(2).split("\n")[0].strip()
        # 先頭行（[!type] タイトル）を取り除く。タイトルの後ろに続く行は本文として残す
        first_html = first.decode_contents()
        rest = first_html.split("\n", 1)[1] if "\n" in first_html else ""
        rest = re.sub(r"^\s*<br\s*/?>\s*", "", rest)
        div = soup.new_tag("div")
        div["class"] = [kind]
        if title:
            head = soup.new_tag("p")
            strong = soup.new_tag("strong")
            strong.string = title
            head.append(strong)
            div.append(head)
        if rest.strip():
            first.clear()
            first.append(BeautifulSoup(rest, "html.parser"))
        else:
            first.decompose()
        div.extend(list(quote.contents))
        quote.replace_with(div)
    return str(soup)


def markdown_to_html(text: str) -> str:
    """MarkdownをHTMLに変換する（表・コードブロック・入れ子リスト・Obsidian記法に対応）。
    以降は通常のHTMLと同じ処理（画像添付・表の列幅・中央揃えなど）に渡す"""
    try:
        import markdown
    except ImportError as e:
        raise RuntimeError("Markdown の変換には markdown パッケージが必要です（uv add markdown）") from e
    body = markdown.markdown(
        convert_wikilinks(text),
        extensions=["tables", "fenced_code", "sane_lists", "nl2br"],
        output_format="html",
    )
    body = convert_markdown_callouts(body)
    return f'<!doctype html><html><head><meta charset="utf-8"></head><body>{body}</body></html>'


def read_source_as_html(path: Path, run_scripts: bool = False) -> str:
    """アップロード元（HTML / Markdown）を、変換処理に渡すHTML文字列として読み込む。元ファイルは読み取りのみ"""
    if path.suffix.lower() in MARKDOWN_SUFFIXES:
        return markdown_to_html(path.read_text(encoding="utf-8"))
    if run_scripts:
        return render_html_with_chrome(path)
    return path.read_text(encoding="utf-8")


# Mermaid の描画には mermaid.js が必要。実行時にネットワークから取得はせず、ローカルのファイルだけを使う。
# 探す順: 環境変数 MERMAID_JS → このスクリプトと同じフォルダの mermaid.min.js / mermaid.js → vendor/mermaid/mermaid.min.js
#         → node_modules/mermaid/dist/mermaid.min.js / mermaid.js
def find_mermaid_js() -> Path:
    here = Path(__file__).resolve().parent
    candidates = [
        Path(os.environ["MERMAID_JS"]) if os.environ.get("MERMAID_JS") else None,
        here / "mermaid.min.js",
        here / "mermaid.js",
        here / "vendor" / "mermaid" / "mermaid.min.js",
        here / "node_modules" / "mermaid" / "dist" / "mermaid.min.js",  # npm install mermaid した場合
        here / "node_modules" / "mermaid" / "dist" / "mermaid.js",
    ]
    for c in candidates:
        if c is not None and c.is_file():
            return c
    return here / "vendor" / "mermaid" / "mermaid.min.js"  # 見つからない場合の案内用


MERMAID_JS_PATH = find_mermaid_js()

# 図をきれいに配置するための設定（日本語ラベルの折り返し幅・間隔・フォント）。useMaxWidth=false で実寸のまま描画する
MERMAID_INIT_SCRIPT = """
mermaid.initialize({
  startOnLoad: true, theme: "default", securityLevel: "loose",
  fontFamily: '"Noto Sans CJK JP","Noto Sans JP","Hiragino Sans","Yu Gothic",Meiryo,sans-serif',
  flowchart: { useMaxWidth: false, htmlLabels: true, curve: "basis", nodeSpacing: 50, rankSpacing: 60, padding: 15, wrappingWidth: 600 },
  sequence: { useMaxWidth: false, wrap: true, width: 180 },
  state: { useMaxWidth: false }, er: { useMaxWidth: false }, class: { useMaxWidth: false },
  gantt: { useMaxWidth: false }, journey: { useMaxWidth: false }, pie: { useMaxWidth: false },
});
"""
_mermaid_missing_warned = False


def render_mermaid_to_png(code: str, out_png: Path) -> bool:
    """Mermaid の記述をヘッドレスChromeで描画してPNGにする（ローカルの mermaid.js を使用）"""
    global _mermaid_missing_warned
    if not MERMAID_JS_PATH.is_file():
        if not _mermaid_missing_warned:
            print(
                f"[警告] mermaid.js が見つからないため、Mermaid の図はコードのまま反映します: {MERMAID_JS_PATH}\n"
                "       図にするには mermaid.min.js を上記の場所に置くか、環境変数 MERMAID_JS で指定してください。",
                file=sys.stderr,
            )
            _mermaid_missing_warned = True
        return False
    chrome = find_chrome()
    if chrome is None:
        return False
    page = (
        '<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#fff">'
        f'<pre class="mermaid">{html_escape(code)}</pre>'
        f'<script src="{MERMAID_JS_PATH.resolve().as_uri()}"></script>'
        f"<script>{MERMAID_INIT_SCRIPT}</script></body></html>"
    )
    with tempfile.TemporaryDirectory() as tmp:
        page_path = Path(tmp) / "mermaid.html"
        page_path.write_text(page, encoding="utf-8")
        try:
            dom = subprocess.run(
                [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--allow-file-access-from-files",
                 "--virtual-time-budget=15000", "--dump-dom", page_path.as_uri()],
                check=True, capture_output=True, timeout=90
            ).stdout.decode("utf-8")
        except (subprocess.SubprocessError, OSError) as e:
            print(f"[警告] Mermaid の描画に失敗しました: {e}", file=sys.stderr)
            return False
    svg = BeautifulSoup(dom, "html.parser").find("svg")
    if svg is None or not (svg.get("viewbox") or svg.get("viewBox")):
        print("[警告] Mermaid の図を生成できませんでした（記述の構文エラーの可能性）。コードのまま反映します", file=sys.stderr)
        return False
    svg.extract()  # 描画済みSVG（スタイル入り）を、通常のSVGと同じ方法でPNG化する
    return render_svg_to_png(svg, "", out_png)


def find_chrome() -> str | None:
    """ヘッドレス実行に使う Chrome / Chromium 系ブラウザを探す。
    環境変数 CHROME_PATH → PATH 上の名前 → Windows の標準のインストール先（Chrome、Edge）の順"""
    env_path = os.environ.get("CHROME_PATH")
    if env_path and Path(env_path).is_file():
        return env_path
    for name in (
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "chrome.exe", "msedge",
    ):
        path = shutil.which(name)
        if path:
            return path
    if os.name == "nt":
        roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        relatives = (
            Path("Google") / "Chrome" / "Application" / "chrome.exe",
            Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
        )
        for relative in relatives:  # Chrome を優先し、無ければ Windows 11 に標準で入っている Edge
            for root in roots:
                if root and (Path(root) / relative).is_file():
                    return str(Path(root) / relative)
    return None


def render_svg_to_png(svg: Tag, css: str, out_png: Path) -> bool:
    """インラインSVGを、元のCSSを適用したままヘッドレスChromeでPNGに描画する"""
    chrome = find_chrome()
    if chrome is None:
        return False

    view_box = svg.get("viewbox") or svg.get("viewBox") or ""
    nums = [float(x) for x in re.split(r"[\s,]+", view_box.strip()) if x]
    if len(nums) != 4 or nums[2] <= 0 or nums[3] <= 0:
        return False
    width, height = math.ceil(nums[2]), math.ceil(nums[3])

    # SVG の祖先（figure > div.canvas.viz など）のクラスを再現し、祖先依存のCSS・変数を効かせる
    svg_markup = str(svg).replace("viewbox=", "viewBox=")
    if "xmlns=" not in svg_markup[:200]:
        svg_markup = svg_markup.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
    markup = svg_markup
    for ancestor in svg.parents:
        if not isinstance(ancestor, Tag) or ancestor.name in ("body", "html", "[document]"):
            continue
        attrs = ""
        if ancestor.get("class"):
            attrs += f' class="{" ".join(ancestor["class"])} __wrap"'
        else:
            attrs += ' class="__wrap"'
        markup = f"<{ancestor.name}{attrs}>{markup}</{ancestor.name}>"

    html = (
        '<!doctype html><html lang="ja"><head><meta charset="utf-8"><style>'
        + css
        + "</style><style>html,body{margin:0;padding:0;background:#fff!important}"
        ".__wrap{margin:0!important;padding:0!important;border:0!important;background:transparent!important;"
        "max-width:none!important;width:auto!important;display:block!important;overflow:visible!important}"
        f"svg{{display:block!important;width:{width}px!important;height:{height}px!important;"
        "min-width:0!important}</style></head><body>"
        + markup
        + "</body></html>"
    )
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "svg.html"
        html_path.write_text(html, encoding="utf-8")
        cmd = [
            chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
            "--force-device-scale-factor=2", f"--window-size={width},{height}",
            "--default-background-color=FFFFFFFF",
            f"--screenshot={out_png}", html_path.as_uri(),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        except (subprocess.SubprocessError, OSError) as e:
            print(f"[警告] SVGの画像化に失敗しました: {e}", file=sys.stderr)
            return False
    return out_png.exists()


def html_to_storage_format(
    html_text: str,
    html_dir: Path,
    base_url: str,
    page_id: str,
    uniquify_by_path: bool = False,
    dry_run: bool = False,
) -> str:
    soup = BeautifulSoup(html_text, "html.parser")

    # <style> は削除する前にCSS本文を保存しておく（色・背景色はここに書かれている）
    css = "\n".join(style.get_text() for style in soup.find_all("style"))

    for tag in soup(["script", "style", "meta", "link", "title"]):
        tag.decompose()

    container = soup.body if soup.body else soup

    for removed_title in remove_excluded_sections(container):
        print(f"[除外] 章 '{removed_title}' はアップロードしません")
    if remove_table_of_contents(container):
        print("[除外] 目次はアップロードしません")

    def upload(path: Path, name: str) -> None:
        if dry_run:
            print(f"[添付(dry-run)] {name} <- {path}")
        else:
            upsert_attachment(base_url, page_id, path, name)

    uploaded_cache: dict[str, str] = {}

    # Mermaid のコードブロックは、図として描画してPNGで添付する（描画できなければコードのまま残す）
    with tempfile.TemporaryDirectory() as mermaid_tmp:
        # Markdown由来の <pre><code class="language-mermaid"> と、HTML由来の <pre class="mermaid">（mermaid.js 実行前）の両方を対象にする
        def is_mermaid_source(el: Tag) -> bool:
            classes = [str(c).lower() for c in (el.get("class") or [])]
            if el.name == "code":
                return "language-mermaid" in classes or "mermaid" in classes
            return el.name in ("pre", "div") and "mermaid" in classes and el.find("svg") is None

        for code in [el for el in container.find_all(["code", "pre", "div"]) if is_mermaid_source(el)]:
            source = code.get_text()
            digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:10]
            name = f"mermaid_{digest}.png"
            png = Path(mermaid_tmp) / name
            if not render_mermaid_to_png(source, png):
                continue
            if name not in uploaded_cache:
                upload(png, name)
                uploaded_cache[name] = name
            ac_image = soup.new_tag("ac:image")
            ac_image["ac:alt"] = "Mermaid図"
            ac_image["ac:width"] = str(min(760, png_width_px(png) // 2))  # 2倍解像度で描画しているため
            ri = soup.new_tag("ri:attachment")
            ri["ri:filename"] = name
            ac_image.append(ri)
            (code.find_parent("pre") or code).replace_with(ac_image)

    # インラインSVG（図）は Confluence に貼れないため、見た目どおりPNGにして添付する
    with tempfile.TemporaryDirectory() as svg_tmp:
        for svg in container.find_all("svg"):
            digest = hashlib.sha1(str(svg).encode("utf-8")).hexdigest()[:10]
            name = f"svg_{digest}.png"
            png = Path(svg_tmp) / name
            if not render_svg_to_png(svg, css, png):
                print("[警告] SVGを画像化できなかったため、注記に置き換えます（Chromeが必要です）", file=sys.stderr)
                note = soup.new_tag("p")
                note.string = f"[図を変換できませんでした: {svg.get('aria-label', '')}]"
                svg.replace_with(note)
                continue
            if name not in uploaded_cache:
                upload(png, name)
                uploaded_cache[name] = name
            ac_image = soup.new_tag("ac:image")
            if svg.get("aria-label"):
                ac_image["ac:alt"] = svg["aria-label"]
            view_box = svg.get("viewbox") or svg.get("viewBox")
            ac_image["ac:width"] = str(min(760, math.ceil(float(re.split(r"[\s,]+", view_box.strip())[2]))))
            ri = soup.new_tag("ri:attachment")
            ri["ri:filename"] = name
            ac_image.append(ri)
            svg.replace_with(ac_image)

    inline_stylesheet(soup, container, css)
    normalize_color_and_table_styles(container)
    center_column_headers(container)
    center_numeric_columns(container)
    convert_callouts_to_confluence_macro(container)
    convert_captions_to_paragraphs(container)
    convert_details_to_expand_macro(container)
    wrap_in_layout_sections(soup, container)
    adjust_table_column_widths(soup, container)
    for el in container.find_all(True):
        if "class" in el.attrs:
            del el["class"]

    for img in container.find_all("img"):
        src = img.get("src")
        if not src or src.startswith(("http://", "https://", "data:")):
            continue
        clean_src = unquote(src.split("#")[0].split("?")[0])
        local_img = (html_dir / clean_src).resolve()
        if not local_img.exists():
            raise FileNotFoundError(f"画像が見つかりません: {local_img}")

        attachment_name = build_attachment_filename(
            local_img,
            base_dir=html_dir,
            uniquify_by_path=uniquify_by_path,
        )

        if attachment_name not in uploaded_cache:
            upload(local_img, attachment_name)
            uploaded_cache[attachment_name] = attachment_name

        ac_image = soup.new_tag("ac:image")
        if img.get("alt"):
            ac_image["ac:alt"] = img["alt"]
        if img.get("width"):
            ac_image["ac:width"] = str(img["width"]).replace("px", "")

        ri_attachment = soup.new_tag("ri:attachment")
        ri_attachment["ri:filename"] = uploaded_cache[attachment_name]
        ac_image.append(ri_attachment)
        img.replace_with(ac_image)

    inner_html = "".join(
        str(child) for child in (container.contents if isinstance(container, Tag) else soup.contents)
    )
    xml_soup = BeautifulSoup(inner_html, "html.parser")
    storage_xhtml = xml_soup.decode(formatter="minimal")
    storage_xhtml = re.sub(r"<(br|hr)(\s[^>]*)?>", r"<\1\2 />", storage_xhtml, flags=re.IGNORECASE)

    validate_storage_xml(storage_xhtml)
    return storage_xhtml


def get_space_key_from_content(base_url: str, content_id: str) -> str:
    """コンテンツID（ページ／フォルダ等）からスペースキーを取得する"""
    url = f"{base_url}/rest/api/content/{content_id}?expand=space"
    resp = requests.get(url, auth=AUTH, headers={"Accept": "application/json"}, timeout=30)
    check_response(resp)
    return resp.json()["space"]["key"]


def find_pages_by_title(base_url: str, space_key: str, title: str) -> list[dict]:
    """同じスペース内の同名ページ（Confluence ではスペース内でタイトルは一意）を、祖先つきで返す"""
    resp = requests.get(
        f"{base_url}/rest/api/content",
        auth=AUTH,
        headers={"Accept": "application/json"},
        params={"title": title, "spaceKey": space_key, "type": "page", "expand": "ancestors"},
        timeout=30,
    )
    check_response(resp)
    return resp.json().get("results", [])


def resolve_target_page(
    base_url: str, space_key: str, title: str, parent_id: str
) -> tuple[str | None, str]:
    """反映先を決める。戻り値は (更新するページID または None, 使うタイトル)。
      - 同名ページが親ページの直下にある  → そのページを更新する（再実行しても重複しない）
      - 同名ページが別の場所にある        → 触らず、タイトル末尾に (2)(3)… を付けて親ページの直下に新規作成する
                                           （Confluence はスペース内でタイトルの重複を許さないため）
      - 同名ページが無い                  → そのタイトルで親ページの直下に新規作成する"""
    candidate = title
    for n in range(2, 100):
        pages = find_pages_by_title(base_url, space_key, candidate)
        for page in pages:
            ancestors = page.get("ancestors", [])
            if ancestors and str(ancestors[-1].get("id")) == str(parent_id):
                return str(page["id"]), candidate
        if not pages:
            return None, candidate
        candidate = f"{title} ({n})"
    raise RuntimeError(f"タイトルの重複を避けられませんでした: {title}")


def create_child_page(
    base_url: str, parent_id: str, space_key: str, title: str, storage_value: str
) -> str:
    """指定した親ページまたは親フォルダ配下に子ページを新規作成し、作成されたページIDを返す"""
    payload = {
        "type": "page",
        "title": title,
        "space": {"key": space_key},
        "ancestors": [{"id": str(parent_id)}],
        "body": {
            "storage": {
                "value": storage_value,
                "representation": "storage",
            }
        },
    }

    url = f"{base_url}/rest/api/content"
    resp = requests.post(url, auth=AUTH, headers=JSON_HEADERS, json=payload, timeout=30)
    check_response(resp)

    created = resp.json()
    new_page_id = created["id"]
    print(f"[新規ページ作成] title='{title}', id={new_page_id} (parent={parent_id})")
    return new_page_id


def update_page_storage(
    base_url: str, page_id: str, title: str, space_key: str, storage_value: str
) -> None:
    """既存ページの本文をStorage Formatで更新する"""
    get_url = f"{base_url}/rest/api/content/{page_id}?expand=version"
    current = requests.get(get_url, auth=AUTH, headers={"Accept": "application/json"}, timeout=30)
    check_response(current)
    data = current.json()

    next_version = data["version"]["number"] + 1
    payload = {
        "id": page_id,
        "type": "page",
        "title": title,
        "space": {"key": space_key},
        "version": {"number": next_version},
        "body": {
            "storage": {
                "value": storage_value,
                "representation": "storage",
            }
        },
    }

    put_url = f"{base_url}/rest/api/content/{page_id}"
    res = requests.put(put_url, auth=AUTH, headers=JSON_HEADERS, json=payload, timeout=30)
    check_response(res)


def validate_env() -> None:
    missing = [
        name
        for name, val in [
            ("CONFLUENCE_USER_EMAIL", EMAIL),
            ("CONFLUENCE_API_TOKEN", TOKEN),
        ]
        if not val
    ]
    if missing:
        raise EnvironmentError(f"必要な環境変数が未設定です: {', '.join(missing)}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="HTMLファイルをConfluenceの親ページ／親フォルダURL配下に子ページとして新規作成・反映します。"
    )
    parser.add_argument(
        "parent_url",
        help="親ページまたは親フォルダのURL（.../spaces/.../pages/<ID>/... または .../spaces/.../folder/<ID>）",
    )
    parser.add_argument("file_path", type=Path, help="アップロードするHTML（.html）またはMarkdown（.md）ファイルのパス")
    parser.add_argument(
        "--title",
        dest="new_title",
        default=None,
        help="新規作成する子ページのタイトル（NEW_TITLE）。省略時はファイル名（拡張子なし）を使用",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Confluenceへは接続せず、変換結果（Storage Format）をファイルに保存するだけにする",
    )
    parser.add_argument(
        "--save-storage",
        type=Path,
        default=None,
        help="変換後のStorage Formatをこのパスに保存する（確認用）",
    )
    parser.add_argument(
        "--run-scripts",
        action="store_true",
        help="HTML内のJavaScriptで生成される内容（表・図など）も反映するため、Chromeで描画した後のDOMを変換する",
    )
    parser.add_argument(
        "--uniquify-by-path",
        action="store_true",
        help="別フォルダの同名画像ファイルとの衝突を避けるため、相対パスハッシュを付与する",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    target_html = args.file_path.resolve()
    if not target_html.exists() or not target_html.is_file():
        raise FileNotFoundError(f"アップロード対象ファイルが見つかりません: {target_html}")

    if args.dry_run:
        # Confluence へは接続せず、変換結果だけを確認する（元HTMLは読み取りのみ）
        storage_xml = html_to_storage_format(
            html_text=read_source_as_html(target_html, args.run_scripts),
            html_dir=target_html.parent,
            base_url="",
            page_id="",
            uniquify_by_path=args.uniquify_by_path,
            dry_run=True,
        )
        out = args.save_storage or Path("storage_preview.xml")
        out.write_text(storage_xml, encoding="utf-8")
        print(f"完了(dry-run): Storage Format を {out} に保存しました。")
        return

    validate_env()

    loc = extract_parent_info_from_url(args.parent_url)
    space_key = loc.space_key or get_space_key_from_content(loc.base_url, loc.parent_id)
    new_title = args.new_title if args.new_title else title_from_filename(target_html)

    print(
        f"[接続先] base_url={loc.base_url}, parent_type={loc.parent_type}, "
        f"parent_id={loc.parent_id}, space_key={space_key}"
    )

    # 1. 子ページを新規作成してページIDを取得。親ページの直下に同名ページがあれば、それを更新する
    #    （前回の途中で失敗して残ったページや、再実行時の重複エラーを避ける）
    new_page_id, page_title = resolve_target_page(loc.base_url, space_key, new_title, loc.parent_id)
    if page_title != new_title:
        print(f"[タイトル変更] 別の場所に同名ページがあるため、'{page_title}' で作成します（既存ページには触れません）")
    new_title = page_title
    if new_page_id:
        print(f"[既存ページを更新] title='{new_title}', id={new_page_id}（親ページの直下に同名ページがあるため、新規作成せず更新します）")
    else:
        new_page_id = create_child_page(
            base_url=loc.base_url,
            parent_id=loc.parent_id,
            space_key=space_key,
            title=new_title,
            storage_value="<p>アップロード処理中...</p>",
        )

    # 2. 新規作成した子ページ宛てに画像を添付し、Storage Formatへ変換
    storage_xml = html_to_storage_format(
        html_text=read_source_as_html(target_html, args.run_scripts),
        html_dir=target_html.parent,
        base_url=loc.base_url,
        page_id=new_page_id,
        uniquify_by_path=args.uniquify_by_path,
    )
    if args.save_storage:
        args.save_storage.write_text(storage_xml, encoding="utf-8")

    # 3. 変換済み本文で子ページを更新
    update_page_storage(
        base_url=loc.base_url,
        page_id=new_page_id,
        title=new_title,
        space_key=space_key,
        storage_value=storage_xml,
    )
    print(f"完了: 子ページ '{new_title}' (ID: {new_page_id}) を反映しました。")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[エラー] {e}", file=sys.stderr)
        sys.exit(1)
        
