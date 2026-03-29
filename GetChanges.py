import hashlib
import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse, urldefrag

import requests
from bs4 import BeautifulSoup

TARGET_PAGES = [
    "https://www.city.hamamatsu.shizuoka.jp/kurashi-tetsuzuki/index.html",
    "https://www.city.hamamatsu.shizuoka.jp/kyoiku/index.html",
    "https://www.city.hamamatsu.shizuoka.jp/kenko/index.html",
]
SAVE_FILE = "hamamatsu_state.json"
TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (compatible; HamamatsuChangeChecker/1.0)"

session = requests.Session()
session.trust_env = False
session.headers.update({"User-Agent": USER_AGENT})

EXCLUDE_PATH_KEYWORDS = [
    "/sitepolicy/",
    "/access/",
    "/toiawase/",
]
SKIP_SCHEMES = ("javascript:", "mailto:", "tel:")
SKIP_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp",
    ".mp4", ".mp3", ".zip", ".exe",
)


TARGET_NETLOCS = {urlparse(url).netloc for url in TARGET_PAGES}


def fetch_html(url):
    res = session.get(url, timeout=TIMEOUT)
    res.raise_for_status()
    return res.text



def normalize_url(base_url, href):
    href = href.strip()

    if not href or href.startswith("#"):
        return None
    if href.startswith(SKIP_SCHEMES):
        return None

    full_url = urljoin(base_url, href)
    full_url, _ = urldefrag(full_url)
    parsed = urlparse(full_url)

    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.netloc not in TARGET_NETLOCS:
        return None

    lower_path = parsed.path.lower()
    if lower_path.endswith(SKIP_EXTENSIONS):
        return None
    if any(keyword in lower_path for keyword in EXCLUDE_PATH_KEYWORDS):
        return None

    return full_url



def find_main_content(soup):
    selectors = [
        "main",
        "article",
        "#main",
        "#contents",
        "#content",
        ".main",
        ".contents",
        ".content",
        ".article",
        ".honbun",
    ]

    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            return node

    return soup.body or soup



def clean_text(text):
    text = re.sub(r"\s+", " ", text)
    return text.strip()



def extract_target_links(page_url):
    html = fetch_html(page_url)
    soup = BeautifulSoup(html, "html.parser")
    container = find_main_content(soup)

    result = {}
    for a in container.find_all("a", href=True):
        url = normalize_url(page_url, a["href"])
        if not url:
            continue

        label = clean_text(a.get_text(" ", strip=True))
        if not label:
            continue

        result.setdefault(url, {"label": label, "source_page": page_url})

    return result



def extract_page_text(url):
    html = fetch_html(url)
    soup = BeautifulSoup(html, "html.parser")
    container = find_main_content(soup)

    for tag in container(["script", "style", "noscript"]):
        tag.decompose()

    text = container.get_text("\n", strip=True)
    return clean_text(text)



def make_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()



def load_old_state():
    if not os.path.exists(SAVE_FILE):
        return {}
    with open(SAVE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)



def save_state(state):
    with open(SAVE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)



def build_link_map():
    merged = {}
    page_errors = []

    for page_url in TARGET_PAGES:
        try:
            page_links = extract_target_links(page_url)
            for url, info in page_links.items():
                merged.setdefault(url, info)
        except requests.RequestException as e:
            page_errors.append((page_url, str(e)))

    return merged, page_errors



def build_new_state(link_map):
    state = {}
    content_errors = []

    for url, info in link_map.items():
        try:
            text = extract_page_text(url)
            page_hash = make_hash(text)
            state[url] = {
                "label": info["label"],
                "source_page": info["source_page"],
                "hash": page_hash,
            }
        except requests.RequestException as e:
            content_errors.append((url, str(e)))

    return state, content_errors



def compare_states(old_state, new_state):
    old_urls = set(old_state.keys())
    new_urls = set(new_state.keys())

    added = sorted(new_urls - old_urls)
    removed = sorted(old_urls - new_urls)

    changed = []
    for url in sorted(old_urls & new_urls):
        if old_state[url].get("hash") != new_state[url].get("hash"):
            changed.append(url)

    return added, removed, changed



def print_urls(title, urls, state):
    if not urls:
        return

    print(f"\n{title}")
    for url in urls:
        info = state.get(url, {})
        label = info.get("label", "")
        source_page = info.get("source_page", "")

        if label:
            print(f"- {label}")
        else:
            print("- (タイトルなし)")

        print(f"  {url}")
        if source_page:
            print(f"  元ページ: {source_page}")



def main():
    try:
        link_map, page_errors = build_link_map()
        new_state, content_errors = build_new_state(link_map)
    except requests.exceptions.ProxyError as e:
        print("プロキシ接続に失敗しました。")
        print(f"詳細: {e}")
        sys.exit(1)
    except requests.exceptions.SSLError as e:
        print("SSL/TLS 接続に失敗しました。")
        print(f"詳細: {e}")
        sys.exit(1)
    except requests.exceptions.RequestException as e:
        print("Webページの取得に失敗しました。")
        print(f"詳細: {e}")
        sys.exit(1)

    old_state = load_old_state()
    added, removed, changed = compare_states(old_state, new_state)

    if not old_state:
        print("初回実行なので、現在の状態を保存しました。")
    elif not added and not removed and not changed:
        print("変更はありません。")
    else:
        print("変更がありました。")
        print_urls("追加されたURL", added, new_state)
        print_urls("削除されたURL", removed, old_state)
        print_urls("内容が変更されたURL", changed, new_state)

    all_errors = []
    all_errors.extend(("監視ページ", url, message) for url, message in page_errors)
    all_errors.extend(("リンク先ページ", url, message) for url, message in content_errors)

    if all_errors:
        print("\n取得に失敗したURL")
        for kind, url, message in all_errors:
            print(f"- {kind}: {url}")
            print(f"  {message}")

    save_state(new_state)


if __name__ == "__main__":
    main()
