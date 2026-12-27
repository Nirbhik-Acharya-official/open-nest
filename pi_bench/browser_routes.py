"""Decide where to open browser destinations, independently of voice or touch."""

from ipaddress import ip_address
from urllib.parse import quote, urlencode, urlsplit

HOMES = {
    "web": "https://www.google.com/",
    "youtube": "https://www.youtube.com/",
    "spotify": "https://open.spotify.com/",
}
MEDIA_DOMAINS = {
    "youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "spotify": ("spotify.com", "spotify.link", "spotify.app.link"),
}


def app_for(url):
    host = (urlsplit(url).hostname or "").rstrip(".")
    for app, domains in MEDIA_DOMAINS.items():
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return app
    return "web"


def requires_chromium(url):
    address = urlsplit(url)
    host = (address.hostname or "").rstrip(".")
    if (app_for(url) != "web" or host == "localhost" or host.endswith((".localhost", ".local"))
            or address.path.lower().endswith((".mp4", ".m4v", ".webm", ".mp3", ".wav", ".ogg", ".m3u8"))):
        return True
    try:
        return not ip_address(host).is_global
    except ValueError:
        return False


def allowed(url, control_ports, *, websocket=False):
    if not isinstance(url, str) or "\\" in url or any(ord(c) < 32 for c in url):
        return False
    try:
        address = urlsplit(url)
        schemes = ("ws", "wss") if websocket else ("http", "https")
        port = address.port if address.port is not None else (80 if address.scheme == schemes[0] else 443)
        return (address.scheme in schemes and bool(address.hostname)
                and address.username is None and address.password is None
                and port not in control_ports)
    except ValueError:
        return False


def search_url(app, query):
    if not isinstance(query, str) or not query.strip() or len(query) > (200 if app == "spotify" else 500):
        raise ValueError("Enter a shorter, non-empty search query.")
    query = query.strip()
    if app == "youtube":
        return HOMES[app] + "results?" + urlencode({"search_query": query})
    if app == "spotify":
        return HOMES[app] + "search/" + quote(query, safe="")
    if app == "web":
        return HOMES[app] + "search?" + urlencode({"q": query})
    if app == "wikipedia":
        return "https://en.wikipedia.org/w/index.php?" + urlencode({"search": query})
    raise ValueError("Choose web, YouTube or Spotify.")
