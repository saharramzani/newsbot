"""Download a source video from a link with yt-dlp."""
import logging
import re
import shutil
import threading
import time
import subprocess
import sys
from pathlib import Path

import config
from services.video import duration

log = logging.getLogger(__name__)

SKIP_SUFFIXES = {".part", ".ytdl", ".temp", ".json"}


def fresh_dir(out_dir: Path) -> Path:
    """Empty the per-chat download folder so an old video is never reused."""
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def check_video(path: Path) -> float:
    """Raise if the file is not a playable video; return its duration in seconds."""
    if not path.exists() or path.stat().st_size < 10_000:
        raise RuntimeError("فایل ویدئو خالی یا ناقص است.")
    try:
        secs = duration(path)
    except Exception as e:
        raise RuntimeError(f"فایل ویدئو قابل خواندن نیست: {e}")
    if secs <= 0:
        raise RuntimeError("طول ویدئو صفر است؛ فایل ناقص دانلود شده.")
    return secs


_insta_lock = threading.Lock()
_insta_last = [0.0]
INSTA_GAP = 8          # seconds between two Instagram downloads (bursts trigger HTTP 429)
RETRY_WAITS = (30, 90)  # waits before retrying after a 429


# When Instagram refuses the account in cookies.txt (locked, logged out, under review), the cookies only make things
# worse: every Instagram download then goes without them, as before cookies existed, for a while.
INSTA_REFUSED_FOR = 6 * 3600
_insta_refused_until = [0.0]
_REFUSED = re.compile(r"\b40[01]\b|bad request|unauthorized|checkpoint|challenge|login required|accounts/login", re.I)


def cookie_args(url: str) -> list[str]:
    """yt-dlp / gallery-dl arguments for the cookies file (none for Instagram while it refuses the account)."""
    cookies = Path(config.YTDLP_COOKIES)
    if not cookies.is_file():
        return []
    if "instagram.com" in url and time.time() < _insta_refused_until[0]:
        return []
    return ["--cookies", str(cookies)]


def insta_refused(url: str, err: str) -> bool:
    """True (and cookies are skipped from now on) if Instagram refused the account in the cookies."""
    if "instagram.com" in url and _REFUSED.search(err) and "429" not in err:
        if time.time() >= _insta_refused_until[0]:
            log.warning("Instagram refuses the cookies' account; downloading without cookies for %d h",
                        INSTA_REFUSED_FOR // 3600)
        _insta_refused_until[0] = time.time() + INSTA_REFUSED_FOR
        return True
    return False


def clean_url(url: str) -> str:
    """Instagram share links carry tracking parameters (?igsh=, ?xtok=...) that are not needed."""
    if "instagram.com" in url:
        return url.split("?", 1)[0].split("#", 1)[0]
    return url


def download_video(url: str, out_dir: Path) -> Path:
    url = clean_url(url)
    if "instagram.com" not in url:
        return _download(url, out_dir)
    # one Instagram download at a time, spaced out; on 429 wait and try again
    last = None
    for attempt in range(len(RETRY_WAITS) + 1):
        with _insta_lock:
            wait = _insta_last[0] + INSTA_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                return _download(url, out_dir)
            except RuntimeError as e:
                last = e
                if "429" not in str(e) and "too many requests" not in str(e).lower():
                    raise
            finally:
                _insta_last[0] = time.monotonic()
        if attempt < len(RETRY_WAITS):
            time.sleep(RETRY_WAITS[attempt])
    raise last


def _download(url: str, out_dir: Path, use_cookies: bool = True) -> Path:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg پیدا نشد؛ yt-dlp بدون آن نمی‌تواند صدا و تصویر را یکی کند.")
    fresh_dir(out_dir)
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "--no-playlist", "--no-part", "--force-overwrites", "--extractor-retries", "2",
        "-o", str(out_dir / "source.%(ext)s"), url,
    ]
    cookies = cookie_args(url) if use_cookies else []
    if cookies:  # logged-in browser cookies: Instagram (and YouTube on servers) need them
        cmd[3:3] = cookies
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 and cookies and insta_refused(url, r.stderr):
        return _download(url, out_dir, use_cookies=False)  # the way it worked before cookies: public posts
    if r.returncode != 0:
        raise RuntimeError(_hint(url, r.stderr) + "yt-dlp failed:\n" + r.stderr[-600:])
    # the merged file is named source.<ext>; per-format pieces (source.f137.mp4) are leftovers
    files = [f for f in out_dir.glob("source.*")
             if f.suffix not in SKIP_SUFFIXES and f.name.count(".") == 1]
    if not files:
        raise RuntimeError("yt-dlp produced no file:\n" + (r.stderr or r.stdout)[-800:])
    path = max(files, key=lambda f: f.stat().st_size)
    check_video(path)
    return path


LOGIN_SIGNS = ("login required", "rate-limit reached", "empty media response", "sign in to confirm",
               "not a bot", "cookies", "private", "401", "403", "redirect to login", "accounts/login", "challenge")


def _hint(url: str, stderr: str) -> str:
    """A Persian explanation for the common 'needs login' failures, shown above yt-dlp's own message."""
    err = stderr.lower()
    if "429" in err or "too many requests" in err:
        return ("👉 اینستاگرام موقتاً جلوی درخواست‌های سرور را گرفته (درخواست زیاد در زمان کوتاه). ربات چند بار با فاصله "
                "دوباره امتحان کرد. چند دقیقه بعد دوباره بفرستید، یا ویدئو را خودتان دانلود و در تلگرام آپلود کنید.\n\n")
    if "instagram" in url and ("400" in err or "bad request" in err):
        return ("👉 اینستاگرام درخواست را رد کرد (خطای 400). معمولاً یعنی حسابی که کوکی‌اش روی سرور است از نظر "
                "اینستاگرام مشکوک شده یا از سیستم خارج شده. راه حل: همان حساب را در مرورگر باز کنید؛ اگر پیامی مثل "
                "«این شما بودید؟» یا تأیید امنیتی آمد تأیید کنید؛ بعد کوکی‌ها را دوباره بگیرید و روی سرور بگذارید. "
                "اگر پست خصوصی یا حذف‌شده باشد هم همین خطا می‌آید. فعلاً می‌توانید عکس یا ویدئو را خودتان دانلود و "
                "در تلگرام بفرستید.\n\n")
    if not any(s in err for s in LOGIN_SIGNS):
        return ""
    site = "اینستاگرام" if "instagram" in url else "یوتیوب" if ("youtu" in url) else "این سایت"
    have = Path(config.YTDLP_COOKIES).is_file()
    if have:
        return (f"👉 {site} دانلود را رد کرد، با اینکه فایل کوکی هست؛ احتمالاً کوکی‌ها منقضی شده‌اند یا حساب محدود شده. "
                "کوکی‌ها را دوباره از مرورگر بگیرید (راهنما در README).\n\n")
    return (f"👉 {site} برای دانلود لاگین می‌خواهد. باید فایل کوکی یک حساب را به ربات بدهید (راهنما در README، بخش "
            "«دانلود از اینستاگرام»). تا آن موقع می‌توانید خود ویدئو را دانلود و در تلگرام آپلود کنید.\n\n")


# ---------- links that are not (only) a video: image links, photo posts, news pages ----------
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _is_image(data: bytes) -> bool:
    return (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"))


def _ext_of(data: bytes) -> str:
    return ".png" if data[:4] == b"\x89PNG" else ".webp" if data[:4] == b"RIFF" else ".jpg"


def download_image(url: str, out_dir: Path) -> Path:
    import httpx
    r = httpx.get(url, headers=UA, follow_redirects=True, timeout=60)
    if r.status_code != 200 or not _is_image(r.content):
        raise RuntimeError(f"این لینک عکس قابل‌دانلود نبود ({r.status_code}, {r.headers.get('content-type', '?')})")
    path = out_dir / ("photo" + _ext_of(r.content))
    path.write_bytes(r.content)
    return path


def _gallery(url: str, out_dir: Path) -> list[Path]:
    """gallery-dl: photo posts and carousels (Instagram, X, ...) -> files in post order.

    """
    cmd = [sys.executable, "-m", "gallery_dl", "-D", str(out_dir), "--no-mtime"]
    cookies = cookie_args(url)
    if "instagram.com" in url and not cookies:
        raise RuntimeError("برای پست اینستاگرام بدون کوکیِ سالم کار نمی‌کند (رفتیم سراغ راه‌های بدون لاگین).")
    r = subprocess.run(cmd + cookies + [url], capture_output=True, text=True, timeout=300)
    files = sorted((f for f in out_dir.iterdir() if f.suffix.lower() in IMAGE_EXT + VIDEO_EXT),
                   key=lambda f: _natural(f.name))
    if not files:
        err = (r.stderr or r.stdout or f"exit code {r.returncode}, no files").strip()
        insta_refused(url, err)
        raise RuntimeError(err[-300:])
    return files


def _ytdlp_post(url: str, out_dir: Path) -> list[tuple[Path, str]]:
    """Every page of a post (photos too) through yt-dlp's metadata, which Instagram also gives without login:
    video pages are downloaded with yt-dlp, photo pages from their full-size picture."""
    import json
    pages = fresh_dir(out_dir / "pages")
    cmd = [sys.executable, "-m", "yt_dlp", "-J", "--yes-playlist", "--ignore-no-formats-error", "--write-pages",
           *cookie_args(url), url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=pages)
    if r.returncode != 0 or not r.stdout.strip():
        # e.g. "There is no video in this post" (a single photo): Instagram did send the post's data, and
        # --write-pages kept it; its pictures are taken from there
        media = _media_in_pages(pages)
        if not media:
            raise RuntimeError((r.stderr or "no metadata").strip()[-300:])
        return _save_media(media, out_dir)
    info = json.loads(r.stdout)
    entries = [e for e in (info.get("entries") or [info]) if e]
    found = []
    for i, e in enumerate(entries, 1):
        sub = fresh_dir(out_dir / f"{i:02d}")
        has_video = any((f.get("vcodec") or "none") != "none" for f in e.get("formats") or [])
        try:
            if has_video:
                one = [sys.executable, "-m", "yt_dlp", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
                       "--merge-output-format", "mp4", "--no-part", "--force-overwrites", *cookie_args(url),
                       "-o", str(sub / "source.%(ext)s"), "--yes-playlist", "--playlist-items", str(i), url]
                subprocess.run(one, capture_output=True, text=True, timeout=600)
                vids = [f for f in sub.glob("source.*") if f.suffix in VIDEO_EXT and f.name.count(".") == 1]
                if vids:
                    v = max(vids, key=lambda f: f.stat().st_size)
                    check_video(v)
                    found.append((v.rename(out_dir / f"post_{i:02d}{v.suffix}"), "video"))
                    continue
            thumbs = [t for t in e.get("thumbnails") or [] if t.get("url")]
            best = (max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0) or t.get("preference") or 0)
                    ["url"] if thumbs else e.get("thumbnail"))
            if best:
                p = download_image(best, sub)
                found.append((p.rename(out_dir / f"post_{i:02d}{p.suffix}"), "photo"))
        except Exception as ex:
            log.warning("post page %d: %s", i, ex)
    if not found:
        raise RuntimeError("yt-dlp اطلاعات پست را خواند ولی هیچ عکس یا ویدئویی از آن دانلود نشد.")
    return found


def _media_in_pages(folder: Path) -> list[tuple[str, str]]:
    """[(kind, url)] of a post's pages, in order, from Instagram API answers saved by yt-dlp (--write-pages)."""
    import json
    found: list[tuple[str, str]] = []

    def best_candidate(node):
        cands = (node.get("image_versions2") or {}).get("candidates") or []
        cands = [c for c in cands if isinstance(c, dict) and c.get("url")]
        return max(cands, key=lambda c: (c.get("width") or 0) * (c.get("height") or 0))["url"] if cands else None

    def one(node):
        if node.get("video_url") and (node.get("is_video") or node.get("__typename") == "GraphVideo"):
            return "video", node["video_url"]
        vids = node.get("video_versions") or []
        if vids and isinstance(vids[0], dict) and vids[0].get("url"):
            return "video", vids[0]["url"]
        url = node.get("display_url") or best_candidate(node)
        return ("photo", url) if url else None

    def walk(x):
        if isinstance(x, dict):
            kids = ((x.get("edge_sidecar_to_children") or {}).get("edges")
                    or [{"node": c} for c in (x.get("carousel_media") or [])])
            if kids:  # a carousel: its pages, not its cover
                for k in kids:
                    got = one(k.get("node") or {})
                    if got and got not in found:
                        found.append(got)
                return
            if ("display_url" in x or "image_versions2" in x) and ("shortcode" in x or "code" in x or "pk" in x):
                got = one(x)
                if got and got not in found:
                    found.append(got)
                return
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for f in sorted(folder.glob("*.dump")):
        try:
            walk(json.loads(f.read_text(encoding="utf-8", errors="ignore")))
        except ValueError:
            continue
    return found


def _save_media(media: list[tuple[str, str]], out_dir: Path) -> list[tuple[Path, str]]:
    import httpx
    files = []
    for i, (kind, u) in enumerate(media, 1):
        sub = fresh_dir(out_dir / f"{i:02d}")
        try:
            if kind == "photo":
                p = download_image(u, sub)
            else:
                p = sub / "video.mp4"
                with httpx.stream("GET", u, headers=UA, follow_redirects=True, timeout=120) as resp:
                    resp.raise_for_status()
                    with p.open("wb") as fh:
                        for chunk in resp.iter_bytes():
                            fh.write(chunk)
                check_video(p)
            files.append((p.rename(out_dir / f"post_{i:02d}{p.suffix}"), kind))
        except Exception as ex:
            log.warning("post page %d: %s", i, ex)
    if not files:
        raise RuntimeError("آدرس عکس‌های پست پیدا شد ولی دانلود نشد.")
    return files


def _insta_embed(url: str, out_dir: Path) -> list[Path]:
    """Last resort for a public Instagram post: its embed page works without login (photos only, maybe not all
    pages of a carousel)."""
    import html as html_mod
    import json
    import re

    import httpx
    m = re.search(r"instagram\.com/(?:[^/]+/)?(p|reel|tv)/([\w-]+)", url)
    if not m:
        return []
    r = httpx.get(f"https://www.instagram.com/{m.group(1)}/{m.group(2)}/embed/captioned/", headers=UA,
                  follow_redirects=True, timeout=30)
    page = r.text
    for raw in re.findall(r'\\?"video_url\\?"\s*:\s*\\?"(.+?)\\?"', page):  # a video post
        u = raw.replace("\\\\", "\\").replace("\\/", "/").replace("\\u0026", "&").replace("\\", "")
        if u.startswith("http"):
            try:
                path = out_dir / "embed_video.mp4"
                with httpx.stream("GET", u, headers=UA, follow_redirects=True, timeout=120) as resp:
                    resp.raise_for_status()
                    with path.open("wb") as f:
                        for chunk in resp.iter_bytes():
                            f.write(chunk)
                check_video(path)
                return [path]
            except Exception:
                pass
    urls = []
    for raw in re.findall(r'\\?"display_url\\?"\s*:\s*\\?"(.+?)\\?"', page):  # JSON in the page (often escaped)
        try:
            u = json.loads('"' + raw.replace('\\"', '"').replace("\\\\", "\\") + '"')
        except ValueError:
            u = raw
        u = u.replace("\\/", "/")
        if u.startswith("http") and u not in urls:
            urls.append(u)
    if not urls:
        for tag in re.findall(r"<img[^>]*EmbeddedMediaImage[^>]*>", page):
            src = re.search(r'\ssrc="([^"]+)"', tag)
            if src:
                urls.append(html_mod.unescape(src.group(1)))
                break
    if not urls:  # the post page itself: its preview picture (first photo) is public
        post = httpx.get(f"https://www.instagram.com/{m.group(1)}/{m.group(2)}/", headers=UA,
                         follow_redirects=True, timeout=30).text
        og = (re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', post)
              or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', post))
        if og:
            urls.append(html_mod.unescape(og.group(1)))
    files = []
    for i, u in enumerate(urls, 1):
        sub = out_dir / f"{i:02d}"
        sub.mkdir(exist_ok=True)
        try:
            p = download_image(u, sub)
            files.append(p.rename(out_dir / f"embed_{i:02d}{p.suffix}"))
        except Exception:
            continue
    return files


def _page_image(url: str, out_dir: Path) -> Path:
    """A news page without a video: its main picture (og:image / twitter:image)."""
    import html as html_mod
    import re

    import httpx
    r = httpx.get(url, headers=UA, follow_redirects=True, timeout=30)
    if _is_image(r.content):  # the link itself is an image (no file extension in the URL)
        path = out_dir / ("photo" + _ext_of(r.content))
        path.write_bytes(r.content)
        return path
    page = r.text
    for prop in ("og:image", "twitter:image", "og:image:url"):
        m = (re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)', page, re.I)
             or re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{prop}["\']', page, re.I))
        if m:
            img = html_mod.unescape(m.group(1))
            if img.startswith("//"):
                img = "https:" + img
            return download_image(img, out_dir)
    raise RuntimeError("این صفحه نه ویدئو داشت نه عکس اصلی.")


def _is_post(url: str) -> bool:
    """Instagram post links (/p/...) can be a single photo, a video, or a carousel of several pages."""
    return "instagram.com/" in url and "/p/" in url


def _video_step(url, out_dir):
    return [(download_video(url, out_dir), "video")]


def fetch_link(url: str, out_dir: Path) -> list[tuple[Path, str]]:
    """Any link -> [(file, 'video' | 'photo'), ...] in order.

    Direct image link -> that image. Instagram post (/p/): every page of the post (photos and videos, in order)
    via gallery-dl first, the video downloader as fallback. Other links: the video first; if there is none, the
    post's photos (gallery-dl), else the main picture of a news page. If everything fails, the error says why
    for each tool.
    """
    url = clean_url(url)
    fresh_dir(out_dir)
    if url.lower().split("?", 1)[0].endswith(IMAGE_EXT):
        return [(download_image(url, out_dir), "photo")]
    steps = ([("دانلود پست (gallery-dl)", _gallery_step), ("دانلود ویدئو (yt-dlp)", _video_step)] if _is_post(url)
             else [("دانلود ویدئو (yt-dlp)", _video_step), ("دانلود پست (gallery-dl)", _gallery_step)])
    if "instagram.com" in url and not cookie_args(url):  # no (working) cookies: the no-login ways first
        steps = [("دانلود ویدئو (yt-dlp، بدون کوکی)", _video_step)]
    if "instagram.com" in url:  # photo pages too, from yt-dlp's metadata (works without login)
        steps.append(("عکس و ویدئوی پست (yt-dlp)", _ytdlp_post))
    steps.append(("عکس صفحه", _page_step))
    errors = []
    for label, step in steps:
        try:
            found = step(url, fresh_dir(out_dir))
            if found:
                return found
        except Exception as e:
            if "ffmpeg پیدا نشد" in str(e):
                raise
            msg = str(e)
            if msg.startswith("👉"):  # the explanation is shown once, above all tools
                msg = msg.split("\n\n", 1)[-1]
            errors.append(f"• {label}: {msg.strip()[-350:]}")
    hint = _hint(url, "\n".join(errors))
    raise RuntimeError(hint + "\n".join(errors))


def _natural(name: str):
    """'post_2.jpg' before 'post_10.jpg' (carousel pages in order)."""
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def _gallery_step(url, out_dir):
    if "instagram.com" in url:
        with _insta_lock:  # same spacing as video downloads; Instagram rate-limits bursts
            wait = _insta_last[0] + INSTA_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                files = _gallery(url, out_dir)
            finally:
                _insta_last[0] = time.monotonic()
    else:
        files = _gallery(url, out_dir)
    return [(f, "video" if f.suffix.lower() in VIDEO_EXT else "photo") for f in files]


def _page_step(url, out_dir):
    if "instagram.com" in url:
        files = _insta_embed(url, out_dir)
        if not files:
            raise RuntimeError("صفحه‌ی عمومی پست هم عکسی نداد (شاید پست خصوصی یا حذف‌شده است).")
        return [(f, "video" if f.suffix.lower() in VIDEO_EXT else "photo") for f in files]
    if any(s in url for s in ("x.com", "twitter.com", "t.me")):
        return []  # social posts: gallery-dl is the right tool; their pages carry only a logo
    return [(_page_image(url, out_dir), "photo")]
