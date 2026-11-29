"""A news item the user gives the bot (a link to a story, or its text), shaped like a scouted item for the writer."""
import asyncio
import html as html_mod
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import config
from services import llm

URL_RE = re.compile(r"https?://\S+")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36"}
SOCIAL = ("instagram.com", "youtube.com", "youtu.be", "x.com", "twitter.com", "t.me", "tiktok.com", "facebook.com")
MAX_TEXT = 8000  # characters of the story given to the writer

TITLE = """You are a news editor. Below is a news story (Persian or another language). Reply with ONLY a JSON object:
{"title_fa": "<a short, faithful Persian headline, using only facts in the text>",
 "source": "<the outlet that published it, if the text or page says so, else empty>"}"""


def _meta(page: str, *names: str) -> str:
    for n in names:
        m = (re.search(rf'<meta[^>]+(?:property|name|itemprop)=["\']{n}["\'][^>]+content=["\']([^"\']*)', page, re.I)
             or re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name|itemprop)=["\']{n}["\']',
                          page, re.I))
        if m and m.group(1).strip():
            return html_mod.unescape(m.group(1)).strip()
    return ""


def _article(url: str) -> dict:
    """Title, outlet, time and body text of a news page."""
    import httpx
    from bs4 import BeautifulSoup
    r = httpx.get(url, headers=UA, follow_redirects=True, timeout=30)
    r.raise_for_status()
    page = r.text
    soup = BeautifulSoup(page, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "figure"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    paras = [p.get_text(" ", strip=True) for p in root.find_all(["p", "h2", "li"] if root.find("p") else ["div"])]
    body = "\n".join(p for p in paras if len(p) > 40)
    title = _meta(page, "og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else "")
    desc = _meta(page, "og:description", "description", "twitter:description")
    return {"title": title, "text": body or desc, "lead": desc,
            "source": _meta(page, "og:site_name", "application-name"),
            "published": _meta(page, "article:published_time", "datePublished", "pubdate", "date")}


def _social(url: str) -> dict:
    """A post on Instagram/YouTube/X/Telegram: its caption or description is the story."""
    cmd = [sys.executable, "-m", "yt_dlp", "-J", "--no-playlist", "--skip-download", url]
    cookies = Path(config.YTDLP_COOKIES)
    if cookies.is_file():
        cmd[3:3] = ["--cookies", str(cookies)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-300:])
    info = json.loads(r.stdout)
    ts = info.get("timestamp")
    return {"title": info.get("title") or "", "text": info.get("description") or "", "lead": "",
            "source": info.get("uploader") or info.get("channel") or "",
            "published": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else ""}


def _fetch(url: str) -> dict:
    social = any(d in urlparse(url).netloc for d in SOCIAL)
    tries = (_social, _article) if social else (_article, _social)
    errors = []
    for f in tries:
        try:
            got = f(url)
            if len(got["text"]) >= 120:
                return got
            errors.append(f"{f.__name__}: متن کافی پیدا نشد")
        except Exception as e:
            errors.append(f"{f.__name__}: {e}")
    raise RuntimeError("متن خبر از این لینک خوانده نشد (" + "؛ ".join(errors)[:400] + ").\n"
                       "متن خبر را کپی کنید و بفرستید (اگر بخواهید لینک را هم کنارش بگذارید).")


async def from_user(message: str) -> dict:
    """The user's link and/or text as a news item. Text next to a link is kept as the user's own note/extra facts."""
    urls = URL_RE.findall(message)
    rest = URL_RE.sub(" ", message).strip()
    url = urls[0].rstrip(").,،") if urls else ""
    page = {}
    if url and len(rest) < 300:  # a link (maybe with a short note): read the story from the page
        page = await asyncio.to_thread(_fetch, url)
    body = page.get("text") or rest
    if len(body) < 40:
        raise RuntimeError("متن خبر خیلی کوتاه است؛ متن کامل خبر یا لینک آن را بفرستید.")
    body = body[:MAX_TEXT]
    head = (page.get("title", "") + "\n" + page.get("lead", "") + "\n" + body)[:4000]
    title_fa, source = page.get("title", ""), page.get("source", "")
    try:
        text, _ = await asyncio.to_thread(llm.generate, TITLE, head, False, 800)
        m = re.search(r"\{.*\}", text, re.S)
        got = json.loads(m.group(0)) if m else {}
        title_fa = got.get("title_fa") or title_fa
        source = source or got.get("source", "")
    except Exception:
        pass
    if not source and url:
        source = urlparse(url).netloc.removeprefix("www.")
    item = {
        "title_fa": title_fa or body[:80], "title_en": page.get("title", ""), "source": source or "متن ارسالی کاربر",
        "url": url, "published_iso": page.get("published", ""), "hours_ago_estimate": "?",
        "time_confidence": "low", "summary_fa": "", "snippet": body, "importance": 5, "user_given": True,
    }
    if page and rest:
        item["user_note"] = rest  # extra facts or instructions the user wrote next to the link
    return item
