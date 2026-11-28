"""Free web search adapter using DuckDuckGo via the ddgs package.
No API key is required. Search availability/rate limits depend on provider.
"""
from ddgs import DDGS

LIVE_CUES = (
    "latest", "today", "right now", "current", "this week", "this month",
    "2026", "2025", "news", "recent", "price", "deadline", "cutoff",
    "ranking", "rankings", "placement statistics", "search the web",
    "search online", "research", "find sources", "verify online"
)

def should_search_web(question: str) -> bool:
    q = (question or "").casefold()
    return any(cue in q for cue in LIVE_CUES)

def search_web(query: str, max_results: int = 5):
    """Return compact search records; these are leads, not verified facts."""
    output = []
    with DDGS() as ddgs:
        results = ddgs.text(query, max_results=max_results)
        for item in results or []:
            href = item.get("href") or item.get("url")
            if not href:
                continue
            output.append({
                "title": str(item.get("title") or "")[:300],
                "body": str(item.get("body") or item.get("snippet") or "")[:1200],
                "href": str(href)[:1500]
            })
    return output
