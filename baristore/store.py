"""The catalog: SERFIX's own AltSource (OWN: AltStore, SideStore,
LiveContainer and its copies, and the apps that have no source of their
own, stable and nightly) first, then every app from the user's AltSources.
An app offered by several sources keeps one entry with one version per
source, so the user picks where it comes from. What SERFIX's source
recommends (its `featuredApps`) leads Featured.

Shapes (as the page reads them): a source {url, name, error, identifier,
also, own (SERFIX's: listed first)}; a version {source,
source_url, channel, version, date, url, size, sha256, min_os, notes,
warning, copy, app_name (when its source names the app otherwise)}; an app
{key, bundle_id, name, developer, subtitle, description, icon, tint,
category, recommended, screenshots, versions}; a news item as parse_news
gives it."""

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import REPOSITORY, VERSION, http, state
from .log import line as log

# SERFIX's own AltSource (owner, 1.4.3: GitHub's API refused the store at
# times, HTTP 403 past its rate limit): the altsource branch's apps.json,
# made every hour by .github/workflows/altsource.yml from each project's
# GitHub releases, so no store asks GitHub's API. A default source, listed
# first, removed as any other (owner, 1.4.3).
OWN = "https://raw.githubusercontent.com/xXLABZXx/serfix-installer/main/docs/apps.json"


def is_own(url):
    """Whether a version or an installed app came from SERFIX's source: its
    address, or one of 1.4.2's picks, whose versions named their project's
    GitHub releases."""
    return url == OWN or url.startswith("https://github.com/") and url.endswith("/releases")


# Open-source, widely used AltSources, each the project's own: preloaded on
# first run, and offered again under Sources › Suggested once removed.
DEFAULT_SOURCES = [
    (OWN, "SERFIX"),
]

# Defaults that were no project's own source (owner, 1.4.3), taken out of the
# lists they joined: SERFIX's source has their apps. Stremio's own source
# is for AltStore PAL (Apple's encrypted packages); SERFIX's points at
# Stremio's own IPA on dl.strem.io, as this one did.
RETIRED = ["https://gorlev.github.io/stremio-altstore/stremio-ios.json"]


def source(url, name, identifier="", also=()):
    s = {"url": url, "name": name, "error": "", "identifier": identifier, "also": list(also)}
    if address(url) == address(OWN):
        s["own"] = True
    return s


def address(url):
    """A source's address as compared: the same file under another spelling
    (http or https, www., a trailing slash, the letters of a host or of a
    GitHub owner and repository, GitHub's raw, blob and refs/heads forms of
    one file) is the same source."""
    u = url.strip()
    scheme, sep, rest = u.partition("://")
    if not sep:
        rest = u
    host, _, path = rest.partition("/")
    host = host.lower().removeprefix("www.")
    path, _, query = path.partition("?")
    parts = [p for p in path.split("/") if p]
    if host == "github.com" and len(parts) > 3 and parts[2] in ("raw", "blob"):
        host, parts = "raw.githubusercontent.com", parts[:2] + parts[3:]
        query = "" if query == "raw=true" else query
    if host == "raw.githubusercontent.com" and len(parts) > 2:
        parts[:2] = [parts[0].lower(), parts[1].lower()]
        if parts[2:4] == ["refs", "heads"]:
            del parts[2:4]
    return host + "/" + "/".join(parts) + ("?" + query if query else "")


def listed_as(listed, url):
    """The source of `listed` that `url` is (its address, or one found to be
    the same source: `also`), or None."""
    a = address(url)
    return next((s for s in listed if a == address(s["url"]) or any(a == address(u) for u in s["also"])), None)


def sources():
    """The user's sources. A default source added in a later version joins
    an existing list once (`defaults-seen` records which were offered), so
    one the user removed stays removed (SERFIX's too); one the list has
    under another address does not join. A retired default leaves a list it
    joined, once."""
    try:
        with open(state.path("sources.json"), "rb") as f:
            raw = json.load(f)
        listed = [source(s["url"], _text(s, "name") or s["url"], _text(s, "identifier"),
                          [u for u in _list(s, "also") if isinstance(u, str)])
                  for s in raw if isinstance(s, dict) and isinstance(s.get("url"), str)]
    except (OSError, ValueError, TypeError):
        return [source(u, n) for u, n in DEFAULT_SOURCES]
    seen = state.read_text("defaults-seen").splitlines()
    new = [(u, n) for u, n in DEFAULT_SOURCES if u not in seen]
    retired = [address(u) for u in RETIRED if u in seen]
    if new or retired:
        listed = [s for s in listed if address(s["url"]) not in retired]
        for u, n in new:
            if listed_as(listed, u) is None:
                listed.append(source(u, n))
        save_sources(listed)
    return listed


def listed():
    """The sources as the page lists them: SERFIX's first."""
    every = sources()
    return [s for s in every if s.get("own")] + [s for s in every if not s.get("own")]


def suggested(listed):
    """Default sources the user's list does not have."""
    return [source(u, n) for u, n in DEFAULT_SOURCES if listed_as(listed, u) is None]


def default_name(url):
    return next((n for u, n in DEFAULT_SOURCES if address(u) == address(url)), None)


def save_sources(listed):
    """The user's sources. Errors are not kept: an
    error saved by an earlier run showed as soon as the page opened, before
    the new fetch had even started (owner, 1.1.0)."""
    def saved(s):
        d = {"url": s["url"], "name": s["name"]}
        d.update({k: s[k] for k in ("identifier", "also") if s.get(k)})
        return d

    try:
        state.write_private(state.path("sources.json"),
                            json.dumps([saved(s) for s in listed], indent=2))
        # A list saved by the user has seen every current default.
        state.write_private(state.path("defaults-seen"), "\n".join(u for u, _ in DEFAULT_SOURCES))
    except OSError:
        pass


_client = None
_client_lock = threading.Lock()


def client():
    """One client for the whole store: it keeps connections for the next
    request to the same host."""
    global _client
    with _client_lock:
        if _client is None:
            _client = http.Client(timeout=30, user_agent="SERFIX/" + VERSION)
        return _client


def get(c, url, accept):
    """A GET tried again (after 1 s, 3 s, then 7 s) when it got no answer at all or
    a server error: a connection can get lost (back from the background
    especially), and a source that failed at once answered a moment later
    (owner, 1.1.0). A request that timed out is not tried again. Raises
    HttpError naming the cause."""
    for wait in (1, 3, 7, None):
        try:
            r = c.get(url, headers={"Accept": accept})
            if r.status < 500 or wait is None:
                return r
            r.read()
            why = "HTTP %d" % r.status
        except http.HttpError as e:
            if e.timeout or wait is None:
                raise
            why = str(e)
        log("store: %s: %s; trying again in %d s" % (url, why, wait))
        time.sleep(wait)


def _text(v, k):
    x = v.get(k) if isinstance(v, dict) else None
    if isinstance(x, str):
        return x
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return str(x)
    return ""


def _size(v, k="size"):
    x = v.get(k) if isinstance(v, dict) else None
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else 0


def _list(v, k):
    x = v.get(k) if isinstance(v, dict) else None
    return x if isinstance(x, list) else []


def screenshots(a):
    """Screenshots as AltSources give them: `screenshots` as URLs, as
    {imageURL, width, height} objects, or as {iphone: […], ipad: […]}; or
    the legacy `screenshotURLs`."""
    def url(v):
        if isinstance(v, str):
            return v
        if isinstance(v, dict) and isinstance(v.get("imageURL"), str):
            return v["imageURL"]
        return None

    def urls(v):
        return [u for u in (url(x) for x in (v if isinstance(v, list) else [])) if u]

    s = a.get("screenshots")
    out = urls(s.get("iphone")) + urls(s.get("ipad")) if isinstance(s, dict) else urls(s)
    if not out:
        out = urls(a.get("screenshotURLs"))
    return [u for u in out if u.startswith(("https://", "http://"))][:6]


def parse_source(doc, source):
    """Parses an AltSource document (versions[] or the legacy flat fields),
    with the beta tracks of SideStore's format (`releaseChannels`: a track
    name and its releases, newest first); a track's release that is the
    app's version too (no stable one offered) is that track's. SERFIX's
    own source names, beside an app (`baristore`), the key it keeps in the
    catalog, its identifier where the source's must differ (one source has
    one app per identifier: LiveContainer + SideStore is LiveContainer's),
    and the LiveContainer copy it is made into (install.Options.copy); beside
    a version, a warning. (name, apps)."""
    name = _text(doc, "name") or source["name"]
    own = source.get("own") is True
    recommended = {x for x in _list(doc, "featuredApps") if isinstance(x, str)} if own else set()

    def ours(v):
        x = v.get("baristore") if own and isinstance(v, dict) else None
        return x if isinstance(x, dict) else {}

    def version(v, channel):
        return {"source": name, "source_url": source["url"], "channel": channel, "version": _text(v, "version"),
                "date": _text(v, "date"), "url": _text(v, "downloadURL"), "size": _size(v),
                "sha256": _text(v, "sha256"), "min_os": _text(v, "minOSVersion"),
                "notes": _text(v, "localizedDescription"),
                "warning": _text(ours(v), "warning") or
                ("A beta track (%s): pre-release builds may be unstable." % channel if channel else "")}

    apps = []
    for a in _list(doc, "apps"):
        listed_id = _text(a, "bundleIdentifier")
        bundle_id = _text(ours(a), "bundleIdentifier") or listed_id
        if not bundle_id:
            continue
        tracks = []
        for t in _list(a, "releaseChannels"):
            track = _text(t, "track").strip().lower()
            releases = _list(t, "releases")
            if track and releases:
                tracks.append((track, releases[0]))
        versions = [version(v, "") for v in _list(a, "versions")[:1]]
        if not versions:
            versions = [version(v, "") for t, v in tracks if t == "stable"]
        if not versions and _text(a, "downloadURL"):
            versions.append({"source": name, "source_url": source["url"], "channel": "", "version": _text(a, "version"),
                             "date": _text(a, "versionDate"), "url": _text(a, "downloadURL"), "size": _size(a),
                             "sha256": "", "min_os": _text(a, "minOSVersion"),
                             "notes": _text(a, "versionDescription"), "warning": ""})
        for track, v in tracks:
            if track == "stable" or any(x["channel"] == track for x in versions):
                continue
            same = next((x for x in versions if not x["channel"] and x["url"] and x["url"] == _text(v, "downloadURL")),
                        None)
            if same is not None:
                versions.remove(same)
            versions.append(version(v, track))
        versions = [v for v in versions if v["url"]]
        if not versions:
            continue
        copy = _text(ours(a), "copy")
        for v in versions:
            v["copy"] = copy
        apps.append({"key": _text(ours(a), "key") or bundle_id, "bundle_id": bundle_id, "name": _text(a, "name"),
                     "developer": _text(a, "developerName"), "subtitle": _text(a, "subtitle"),
                     "description": _text(a, "localizedDescription"), "icon": _text(a, "iconURL"),
                     "tint": _text(a, "tintColor"), "category": _text(a, "category").lower(),
                     "recommended": listed_id in recommended, "screenshots": screenshots(a), "versions": versions})
    return name, apps


NEWS_PER_SOURCE = 10


def parse_news(doc, name, url):
    """A source's news as AltStore and SideStore show it in their News tab
    (`news`: title, caption, date, tintColor, imageURL, url, appID), its
    newest first; with its title and caption in other languages where the
    source gives them (`localized`: a language's code and its {title,
    caption}; SERFIX's source does). A story of SERFIX's source can be
    about more apps than its appID (`baristore`: {"apps": [identifiers]})."""
    out = []
    for n in _list(doc, "news"):
        title = _text(n, "title").strip()
        if not title:
            continue
        link = _text(n, "url").strip()
        given = n.get("localized") if isinstance(n.get("localized"), dict) else {}
        localized = {k: {"title": _text(v, "title").strip(), "caption": _text(v, "caption").strip()}
                     for k, v in given.items() if isinstance(k, str) and isinstance(v, dict) and _text(v, "title").strip()}
        ours = n.get("baristore") if is_own(url) and isinstance(n.get("baristore"), dict) else {}
        more = [a for a in _list(ours, "apps") if isinstance(a, str)]
        apps = list(dict.fromkeys(a.strip() for a in [_text(n, "appID")] + more if a.strip()))
        out.append({"id": _text(n, "identifier") or title, "source": name, "source_url": url, "title": title,
                    "caption": _text(n, "caption").strip(), "date": _text(n, "date")[:25],
                    "tint": _text(n, "tintColor").lstrip("#")[:8], "image": _text(n, "imageURL"),
                    "url": link if link.startswith(("https://", "http://")) else "", "apps": apps,
                    "localized": localized})
    out.sort(key=lambda n: n["date"], reverse=True)
    return out[:NEWS_PER_SOURCE]


def cached_news():
    try:
        with open(state.path("news.json"), "rb") as f:
            n = json.load(f)
        return [x for x in n if isinstance(x, dict) and "title" in x] if isinstance(n, list) else []
    except (OSError, ValueError):
        return []


def refresh():
    """Fetches every source, SERFIX's first (concurrently); falls back to
    the cached catalog (and news) for sources that do not answer. (catalog,
    sources); the news of every source is kept beside the catalog
    (cached_news)."""
    c = client()
    everyone = listed()

    def fetch(s):
        try:
            r = get(c, s["url"], "application/json")
            if not r.ok:
                r.read()
                return "the source answered HTTP %d" % r.status
            doc = r.json()
            return doc if isinstance(doc, dict) else "not an AltSource"
        except http.HttpError as e:
            if "not JSON" in str(e):
                return "not an AltSource: %s" % e
            return "could not reach the source (%s)" % e

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(fetch, everyone))
    cached, old_news = cached_catalog(), cached_news()
    news, merged, kept = [], {}, []
    for s, doc in zip(everyone, results):
        if isinstance(doc, dict):
            s["name"], apps = parse_source(doc, s)
            s["identifier"], s["error"] = _text(doc, "identifier"), ""
            found = parse_news(doc, s["name"], s["url"])
        else:
            log("store: %s: %s" % (s["url"], doc))
            s["error"] = doc
            # Its own versions only, in copies: another source's cached ones
            # would keep that source's newer ones out, and two sources that
            # did not answer can share an app. SERFIX's are 1.4.2's picks
            # too, until its source has answered once ("stable" theirs).
            mine = is_own if s.get("own") else (lambda u, s=s: u == s["url"])

            def kept_version(v, s=s):
                return dict(v, source_url=s["url"], channel="" if v.get("channel") == "stable" else v.get("channel", ""))
            apps = [dict(a, versions=[kept_version(v) for v in a["versions"] if mine(v.get("source_url", ""))])
                    for a in cached if any(mine(v.get("source_url", "")) for v in a.get("versions", []))]
            if apps:
                s["error"] = doc + " — " + "showing the last saved list"
            found = [n for n in old_news if n.get("source_url") == s["url"]]
        # One identifier is one source (AltStore adds a source once by it): a
        # second address of it is kept as the first's (`also`), not listed.
        same = next((k for k in kept if s["identifier"] and k["identifier"] == s["identifier"]), None)
        if same is not None:
            log("store: %s is %s (%s): left out" % (s["url"], same["url"], s["identifier"]))
            same["also"] += [s["url"]] + s["also"]
            continue
        kept.append(s)
        news += found
        for app in apps:
            existing = merged.get(app["key"])
            if existing is None:
                merged[app["key"]] = app
                continue
            for v in app["versions"]:
                if not any(x["source_url"] == v["source_url"] and x["channel"] == v["channel"]
                           for x in existing["versions"]):
                    # The name this source gives it, when it is another
                    # (Nuvio Enhanced has Nuvio's bundle identifier).
                    name = v.pop("app_name", None) or app["name"]
                    if name and name != existing["name"]:
                        v["app_name"] = name
                    existing["versions"].append(v)
            for k in ("icon", "screenshots", "category"):
                if not existing.get(k):
                    existing[k] = app.get(k)
    catalog = [merged[k] for k in sorted(merged)]
    news.sort(key=lambda n: n["date"], reverse=True)
    for name, value in (("catalog.json", catalog), ("news.json", news)):
        try:
            state.write_private(state.path(name), json.dumps(value))
        except OSError:
            pass
    save_sources(kept)
    return catalog, kept


def cached_catalog():
    try:
        with open(state.path("catalog.json"), "rb") as f:
            c = json.load(f)
        return [a for a in c if isinstance(a, dict) and "key" in a] if isinstance(c, list) else []
    except (OSError, ValueError):
        return []


def cache_path(v):
    """Where `download` keeps `v`."""
    name = hashlib.sha256(("%s|%s|%s" % (v["url"], v["version"], v["date"])).encode()).hexdigest()[:24]
    return os.path.join(state.path("ipas"), name + ".ipa")


def _le(b, at, n):
    return int.from_bytes(b[at:at + n], "little") if len(b) >= at + n else None


def zip_directory(tail):
    """("found", at, size) or ("zip64", record offset) from the end of a zip
    file, or None."""
    # The record is 22 bytes and a comment: its signature starts 22 or more
    # bytes before the end.
    end = tail.rfind(b"PK\x05\x06", 0, max(len(tail) - 18, 0))
    if end < 0:
        return None
    entries, size, at = _le(tail, end + 10, 2), _le(tail, end + 12, 4), _le(tail, end + 16, 4)
    if None in (entries, size, at):
        return None
    if entries == 0xFFFF or size == 0xFFFFFFFF or at == 0xFFFFFFFF:
        locator = end - 20
        if locator < 0 or tail[locator:locator + 4] != b"PK\x06\x07":
            return None
        return ("zip64", _le(tail, locator + 8, 8))
    return ("found", at, size)


def zip64_directory(record):
    if record[:4] != b"PK\x06\x06":
        return None
    at, size = _le(record, 48, 8), _le(record, 40, 8)
    return None if at is None or size is None else (at, size)


def directory_names(d):
    """The names of a central directory's entries."""
    names, i = [], 0
    while d[i:i + 4] == b"PK\x01\x02":
        n, extra, comment = _le(d, i + 28, 2), _le(d, i + 30, 2), _le(d, i + 32, 2)
        if None in (n, extra, comment) or len(d) < i + 46 + n:
            break
        names.append(d[i + 46:i + 46 + n].decode("utf-8", "replace"))
        i += 46 + n + extra + comment
    return names


def ipa_names(v):
    """The file names inside the IPA of `v`: from the downloaded copy when
    there is one, else from its zip directory, read with range requests (two
    or three small ones instead of the whole download)."""
    from .sign import bundle
    path = cache_path(v)
    if os.path.isfile(path):
        return bundle.names(path)
    c = client()

    def ranged(rng):
        r = c.get(v["url"], headers={"Range": rng})
        # A host that ignores ranges would send the whole IPA: stop.
        if r.status != 206:
            r.close()
            raise RuntimeError("the host does not answer range requests (HTTP %d)" % r.status)
        total = (r.headers.get("Content-Range") or "").rsplit("/", 1)[-1]
        return r.read(), int(total) if total.isdigit() else 0

    # The size first: GitHub's release storage refuses suffix ranges
    # ("bytes=-N", HTTP 501). The end record is within the last 22 bytes and
    # a comment of up to 64 KiB.
    _, total = ranged("bytes=0-0")
    if total < 22:
        raise RuntimeError("the host did not say how large the IPA is")
    tail_start = max(total - 65558, 0)
    tail, _ = ranged("bytes=%d-%d" % (tail_start, total - 1))
    found = zip_directory(tail)
    if found is None:
        raise RuntimeError("the IPA's zip directory cannot be read")
    if found[0] == "zip64":
        record = found[1]
        data = tail[record - tail_start:] if record >= tail_start else ranged("bytes=%d-%d" % (record, record + 55))[0]
        found = zip64_directory(data)
        if found is None:
            raise RuntimeError("the IPA's ZIP64 directory cannot be read")
        at, size = found
    else:
        at, size = found[1], found[2]
    if size > 64 << 20:
        raise RuntimeError("the IPA's zip directory is too large")
    if at >= tail_start:
        d = tail[at - tail_start:at - tail_start + size]
    else:
        d = ranged("bytes=%d-%d" % (at, at + size - 1))[0]
    return directory_names(d)


def file_sha256(path):
    """SHA-256 of a file in hex, read 1 MiB at a time."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def whole_zip(path):
    """Whether the file ends as a whole zip does: its end record there, and
    its directory inside the file (a download cut short has neither)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if f.read(2) != b"PK":
                return False
            f.seek(max(size - 65558, 0))
            found = zip_directory(f.read())
    except OSError:
        return False
    if found is None:
        return False
    return found[1] < size if found[0] == "zip64" else found[1] + found[2] <= size


def download(v, progress):
    """Downloads `v` into ~/.serfix/ipas/, reusing a complete earlier
    copy; streamed to disk a mebibyte at a time, never whole in memory.
    Whole when it has the length the server said (Content-Length), its
    published SHA-256 if any, and the end of a zip. A source's `size` only
    shows progress: some sources' are wrong (issue #23: 160000000 for an IPA
    of 143420947 bytes, refused as "download incomplete" by 1.3.3)."""
    d = state.path("ipas")
    os.makedirs(d, exist_ok=True)
    path = cache_path(v)
    # Only a checked download is ever put there.
    if os.path.exists(path) and (not v["sha256"] or file_sha256(path) == v["sha256"].lower()) and whole_zip(path):
        return path
    r = None
    for wait in (2, 6, None):
        try:
            r = client().get(v["url"], timeout=1800)
            break
        except http.HttpError as e:
            if e.timeout or wait is None:
                raise RuntimeError("download failed: %s" % e) from e
            log("store: download %s: %s; trying again in %d s" % (v["url"], e, wait))
            time.sleep(wait)
    if not r.ok:
        r.read()
        raise RuntimeError("download failed: HTTP %d" % r.status)
    length = r.content_length()
    total = length or v["size"]
    partial = path[:-len(".ipa")] + ".part"
    h, done = hashlib.sha256(), 0
    try:
        with open(partial, "wb", buffering=1 << 20) as f:
            while True:
                try:
                    piece = r.chunk()
                except http.HttpError as e:
                    raise RuntimeError("download broke: %s" % e) from e
                if not piece:
                    break
                h.update(piece)
                f.write(piece)
                done += len(piece)
                progress(done, total)
        if length is not None and done != length:
            raise RuntimeError("download incomplete (%d of %d bytes)" % (done, length))
        if v["sha256"] and h.hexdigest() != v["sha256"].lower():
            raise RuntimeError("the download does not match its published SHA-256")
        if not whole_zip(partial):
            raise RuntimeError("the download is not a whole IPA")
        if v["size"] and done != v["size"]:
            log("store: %s is %d bytes; its source says %d" % (v["url"], done, v["size"]))
    except BaseException:
        r.close()
        try:
            os.remove(partial)
        except OSError:
            pass
        raise
    os.replace(partial, path)
    return path
