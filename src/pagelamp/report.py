"""`pagelamp report`: turn a page PageLamp read badly into a GitHub issue the user can check
and send. Nothing is sent from here: the issue opens in the browser, filled in, and goes
to GitHub only when the user presses Submit. The page's text is never included."""
from __future__ import annotations

import os
import platform
import shlex
import sys
from urllib.parse import urlencode, urlsplit, urlunsplit

from . import __version__

ISSUES = "https://github.com/smalllampstudio/pagelamp/issues/new"
MAX_URL = 7000  # GitHub refuses much longer addresses


# Failures on the user's side: a report would not help.
_LOCAL_CAUSES = ("robots.txt", "human check", "setup` once", "no such", "it opens again", "npm has no", "no public video", "not shared with everyone", "Google has no", "signed in to Bluesky", "pagelamp setup", "private network", "could not find the host", "could not find the site", "no such file",
                 "could not open the file")


def public_url(url: str) -> str:
    """The address without a user name, password, query or #fragment: those can hold
    tokens (signed links, reset links) and the issue is public."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        clean = urlunsplit((parts.scheme, host, parts.path, "", ""))
        return clean + (" (query left out)" if parts.query else "")
    except ValueError:
        return url.split("?", 1)[0].split("#", 1)[0]


def is_local_address(url: str) -> bool:
    """True for localhost and private or loopback IP literals (no DNS lookup)."""
    import ipaddress
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal", ".lan",
                                                  ".home.arpa", ".home", ".corp")):
        return True
    if host and "." not in host and ":" not in host and not host.isdigit():
        return True  # a single-label intranet name
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified
            or ip in ipaddress.ip_network("100.64.0.0/10"))


def hint(url: str, error: str) -> str:
    """What to say after a failed read, or "" when a report would not help."""
    if not url.lower().startswith(("http://", "https://")) or is_local_address(url) or any(c in (error or "") for c in _LOCAL_CAUSES):
        return ""
    return f"if this page should be readable, tell us: pagelamp report {shlex.quote(url)}"


def _versions() -> str:
    try:
        from .browser import find_browser
        browser = os.path.basename(find_browser() or "none")
    except Exception:
        browser = "?"
    return (f"PageLamp {__version__}, Python {platform.python_version()}, "
            f"{platform.system()} {platform.release()}, browser {browser}")


def issue_url(url: str, *, mode: str = "auto", ok: bool | None = None, used_mode: str = "",
              chars: int | None = None, error: str = "", note: str = "") -> str:
    """The address of a new GitHub issue, filled in with what went wrong."""
    shown = public_url(url)
    host = (urlsplit(url).hostname or "")[:60] if "://" in url else ""
    title = f"Page not read well: {host}" if host else "Page not read well"
    footer = ["", "**What did you expect instead?**", "", "", "---", _versions()]
    for limit in (500, 200, 80, 20):  # shorten the long fields until the address fits
        lines = [f"**Page:** {shown[:limit * 4]}", f"**Mode asked:** {mode}"]
        if ok is not None:
            lines.append(f"**Result:** {'read' if ok else 'could not read'}"
                         + (f" ({used_mode}, {chars} characters)" if ok and chars is not None else ""))
        if error:
            lines.append(f"**Error:** {error[:limit]}")
        if note:
            lines.append(f"**Note from PageLamp:** {note[:limit]}")
        address = f"{ISSUES}?{urlencode({'title': title, 'body': chr(10).join(lines + footer)})}"
        if len(address) <= MAX_URL:
            return address
    return f"{ISSUES}?{urlencode({'title': title, 'body': chr(10).join(footer)})}"


def open_in_browser(address: str) -> bool:
    try:
        import webbrowser
        return bool(webbrowser.open(address))
    except Exception:
        return False


if __name__ == "__main__":  # pragma: no cover
    print(issue_url(sys.argv[1] if len(sys.argv) > 1 else "https://example.com"))
