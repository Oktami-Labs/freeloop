"""Turn provider URL annotations into portable source links, not executable/local targets."""
from __future__ import annotations

from urllib.parse import urlsplit


class Citations:
    def __init__(self) -> None:
        self.urls: dict[str, None] = {}

    def add(self, annotations: list) -> None:
        for entry in annotations:
            if not isinstance(entry, dict) or entry.get('type') != 'url_citation':
                continue
            # Nested on Chat Completions, flat on Responses. Do not copy page excerpts.
            citation = entry.get('url_citation', entry)
            url = citation.get('url') if isinstance(citation, dict) else None
            if (not isinstance(url, str) or len(url) > 2048 or len(self.urls) >= 20
                    or any(not c.isprintable() or c.isspace() or c in '<>\\' for c in url)):
                continue
            try:
                parts = urlsplit(url)
                if parts.scheme in ('http', 'https') and parts.hostname and parts.username is None:
                    self.urls[url] = None
            except ValueError:
                continue

    def footer(self, text: str) -> str:
        links = [f'- <{url}>' for url in self.urls if url not in text]
        return '\n\nSources:\n' + '\n'.join(links) if links and text.strip() else ''
