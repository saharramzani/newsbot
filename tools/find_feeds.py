r"""Find RSS feeds of Iranian news sites that work from this server, and how many housing headlines each has.

Tries the usual feed addresses of many sites (whole site and each section), and prints the ones that answer:
the feed's own title (the section name), how many items, and how many headlines match an outlet's keywords.

Run from the newsbot folder:  .venv/bin/python tools/find_feeds.py ofogh_maskan
"""
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import httpx  # noqa: E402

import brands  # noqa: E402
from agents.scout import _norm, _parse, load_keywords  # noqa: E402

# sites on the common Iranian news CMS: whole site + one feed per section (rss/tp/<n>)
TP_SITES = ["https://www.mehrnews.com", "https://www.isna.ir", "https://www.irna.ir", "https://www.khabaronline.ir",
            "https://www.hamshahrionline.ir", "https://www.ilna.ir", "https://www.tasnimnews.com/fa",
            "https://www.eghtesadonline.com", "https://www.ibena.ir", "https://www.iribnews.ir"]
# sites with /fa/rss/allnews and /fa/rss/<n> sections
ALLNEWS_SITES = ["https://www.yjc.ir", "https://www.entekhab.ir", "https://www.asriran.com", "https://fararu.com",
                 "https://www.tabnak.ir", "https://www.eghtesadnews.com", "https://www.alef.ir", "https://www.jamejamonline.ir",
                 "https://www.bartarinha.ir", "https://www.eghtesad100.ir", "https://www.sena.ir"]
OTHER = ["https://tejaratnews.com/feed", "https://www.farsnews.ir/rss", "https://www.tasnimnews.com/fa/rss/feed/0/7/0",
         "https://www.tasnimnews.com/fa/rss/feed/0/0/0", "https://donya-e-eqtesad.com/feeds/", "https://ecoiran.com/feeds/",
         "https://www.sharghdaily.com/feeds/", "https://snn.ir/fa/rss/allnews", "https://www.ecoiran.com/feeds/",
         "https://www.eghtesadonline.com/fa/updates/allnews", "https://www.khabarfoori.com/fa/rss/allnews",
         "https://www.ana.press/rss", "https://www.boursenews.ir/fa/rss/allnews", "https://www.econews.ir/fa/rss/allnews"]


def candidates() -> list[str]:
    urls = list(OTHER)
    for s in TP_SITES:
        urls += [f"{s}/rss"] + [f"{s}/rss/tp/{n}" for n in range(1, 41)]
    for s in ALLNEWS_SITES:
        urls += [f"{s}/fa/rss/allnews"] + [f"{s}/fa/rss/{n}" for n in range(1, 31)]
    return urls


async def check(c, sem, url, words):
    async with sem:
        try:
            r = await c.get(url)
        except Exception:
            return None
    if r.status_code != 200 or not (b"<rss" in r.content[:800] or b"<feed" in r.content[:800]):
        return None
    try:
        items = _parse(url, r.content)
    except Exception:
        return None
    if not items:
        return None
    m = re.search(rb"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", r.content, re.S)
    title = m.group(1).decode("utf-8", "ignore").strip()[:50] if m else "?"
    hits = [i["title"] for i in items if any(" " + w in _norm(i["title"]) for w in words)]
    return url, title, len(items), hits


async def main():
    brand = brands.get(sys.argv[1] if len(sys.argv) > 1 else None)
    words = load_keywords(brand)
    urls = candidates()
    print(f"{len(urls)} addresses to try for {brand.name} (a few minutes)…\n")
    sem = asyncio.Semaphore(12)
    async with httpx.AsyncClient(timeout=15, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}) as c:
        results = [r for r in await asyncio.gather(*(check(c, sem, u, words) for u in urls)) if r]
    results.sort(key=lambda r: (-len(r[3]), -r[2]))
    for url, title, n, hits in results:
        print(f"{len(hits):3d} matching / {n:3d} items | {title} | {url}")
        for h in hits[:2]:
            print(f"        e.g. {h[:80]}")
    print(f"\n{len(results)} working feeds found.")


if __name__ == "__main__":
    asyncio.run(main())
