"""Safe rendering helpers for user-authored dashboard content."""

from urllib.parse import urlsplit

from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt


class _DashboardMarkdownIt(MarkdownIt):
    """Render Markdown while allowing only safe navigation targets."""

    def validateLink(self, url):
        if not super().validateLink(url):
            return False
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        if parsed.scheme:
            return parsed.scheme.lower() in {"http", "https", "mailto"}
        return not url.lstrip().startswith("//")


_MARKDOWN = _DashboardMarkdownIt(
    "default",
    {
        "breaks": False,
        "html": False,
        "linkify": False,
        "typographer": False,
    },
)
_MARKDOWN.disable("image")


def render_dashboard_markdown(value):
    """Return HTML generated from Markdown with raw HTML and remote images disabled."""
    if not value:
        return ""
    return mark_safe(_MARKDOWN.render(str(value)))
