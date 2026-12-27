"""Obtain fonts from local files, URLs, and the Google Fonts catalog.

The standalone font tool and the ESPHome component both use this module to
turn a font specification into a local font file:

- a local path is returned unchanged;
- an http:// or https:// URL is downloaded;
- a Google Fonts family name is resolved through the Google Fonts CSS
  service and downloaded.

Downloaded fonts are cached on disk, so repeated runs and offline rebuilds
do not re-fetch them. This module intentionally uses only the Python
standard library so the ESPHome component gains no extra dependencies.
"""

import contextlib
import hashlib
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_GOOGLE_CSS_URL = "https://fonts.googleapis.com/css2"
# The Google Fonts CSS service returns plain TrueType downloads when the
# user agent does not advertise WOFF2 support, which the default Python
# urllib user agent does not.
_CSS_URL_PATTERN = re.compile(r"url\(([^)]+)\)")
_CACHE_ENV_VAR = "PTE_FONT_CACHE"
_DOWNLOAD_TIMEOUT_SECONDS = 60


class FontSourceError(RuntimeError):
    """Raised when a font cannot be obtained from its source."""


def is_url(value):
    """Return True when value is an http:// or https:// URL."""
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def default_cache_dir():
    """Return the directory used to cache downloaded fonts."""
    override = os.environ.get(_CACHE_ENV_VAR)
    if override:
        return Path(override)
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "pte-fonts"
        return Path.home() / "AppData" / "Local" / "pte-fonts"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "pte-fonts"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        return Path(xdg_cache) / "pte-fonts"
    return Path.home() / ".cache" / "pte-fonts"


def resolve_font(value, cache_dir=None):
    """Resolve a local font path or font URL to a local font file."""
    value = str(value)
    if is_url(value):
        return download_font(value, cache_dir)
    path = Path(value).expanduser()
    if path.is_file():
        return path
    raise FontSourceError(
        f"font file not found: {value}; "
        "pass an http(s):// URL to download a font")


def resolve_google_font(family, cache_dir=None):
    """Resolve a Google Fonts family name to a cached local font file.

    The name may include the Google Fonts axis syntax, for example
    'Roboto:wght@700' to select a weight from a variable font.
    """
    family = family.strip()
    if not family:
        raise FontSourceError("Google Fonts family name is empty")
    try:
        css = _request_css(family)
    except FontSourceError as error:
        raise FontSourceError(
            f"could not fetch Google Fonts data for '{family}'; "
            f"check the family name and network access ({error})") from error
    urls = []
    for match in _CSS_URL_PATTERN.findall(css):
        candidate = match.strip("'\"")
        if candidate and candidate not in urls:
            urls.append(candidate)
    truetype = [url for url in urls
                if url.lower().endswith((".ttf", ".otf"))]
    candidates = truetype or urls
    if not candidates:
        raise FontSourceError(
            f"Google Fonts returned no downloadable font for '{family}'")
    # Subsets are listed in ascending coverage, so the last entry is the
    # most complete (usually latin) subset.
    return download_font(candidates[-1], cache_dir)


def download_font(url, cache_dir=None):
    """Download a font URL into the cache and return the local path."""
    url = str(url)
    if not is_url(url):
        raise FontSourceError(f"not a downloadable URL: {url}")
    cache = Path(cache_dir) if cache_dir else default_cache_dir()
    target = _cache_path(url, cache)
    if target.is_file() and target.stat().st_size > 0:
        return target
    data = _fetch(url)
    _validate_font_data(data, url)
    cache.mkdir(parents=True, exist_ok=True)
    _write_atomically(target, data)
    return target


def _cache_path(url, cache_dir):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    name = os.path.basename(urllib.parse.urlparse(url).path) or "downloaded_font"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return Path(cache_dir) / f"{digest}-{name}"


def _fetch(url, user_agent=None):
    request = urllib.request.Request(url)
    if user_agent:
        request.add_header("User-Agent", user_agent)
    try:
        with urllib.request.urlopen(
                request, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise FontSourceError(
            f"server returned {error.code} for {url}") from error
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", error)
        raise FontSourceError(
            f"could not download {url}: {reason}") from error


def _request_css(family):
    query = urllib.parse.quote(family, safe=":@,;")
    url = f"{_GOOGLE_CSS_URL}?family={query}"
    return _fetch(url).decode("utf-8", "replace")


def _validate_font_data(data, url):
    if not data:
        raise FontSourceError(f"downloaded font is empty: {url}")
    head = data[:1024].lstrip().lower()
    if head.startswith(b"<!doctype") or head.startswith(b"<html"):
        raise FontSourceError(
            f"URL returned an HTML page instead of a font: {url}")


def _write_atomically(target, data):
    handle, temporary = tempfile.mkstemp(dir=target.parent,
                                         suffix=".part")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
