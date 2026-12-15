"""What the store says outside its page in the page's language: a
command's one line, which a Shortcut gets as its result and can show as a
notification (owner, 1.4.0-alpha.1: "yenilenemedi, Wi-Fi bağlı değil").
The page's catalogs (lang/), read as the page reads them: the whole text,
else a key with {0}…, else sentence by sentence; what has no key stays
English."""
import functools
import json
import os
import re

from . import ashell, state

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")


def codes():
    try:
        return sorted(n[:-5] for n in os.listdir(FOLDER) if n.endswith(".json"))
    except OSError:
        return []


def language_of(tags):
    """The first of `tags` (best first) SERFIX speaks, as the page's
    languageOf: Chinese of Taiwan, Hong Kong and Macau, or marked Hant, is
    Traditional; "en" when none."""
    have = codes()
    for tag in tags:
        low = str(tag).lower().replace("_", "-")
        if re.match(r"zh-(hant|tw|hk|mo)(-|$)", low):
            return "zh-Hant"
        if low.split("-")[0] in have:
            return low.split("-")[0]
    return "en"


def language():
    """The one chosen in Options, else the device's."""
    chosen = state.settings().get("language")
    return chosen if chosen in codes() else language_of(ashell.languages())


@functools.lru_cache(maxsize=None)
def _catalog(code):
    if code == "en":
        return {}, []
    try:
        with open(os.path.join(FOLDER, code + ".json"), encoding="utf-8") as f:
            catalog = json.load(f)
    except (OSError, ValueError):
        return {}, []
    patterns = []
    for key in catalog:
        if not re.search(r"\{\d\}", key):
            continue
        order, parts = [], []
        for part in re.split(r"(\{\d\})", key):
            if re.fullmatch(r"\{\d\}", part):
                order.append(int(part[1]))
                parts.append(r"([\s\S]+?)")
            else:
                parts.append(re.escape(part))
        patterns.append((re.compile("".join(parts) + r"\Z"), order, key, len(re.sub(r"\{\d\}", "", key))))
    patterns.sort(key=lambda p: -p[3])      # the most particular first
    return catalog, patterns


def plural_form(code, n):
    """The CLDR plural form of the integer `n` in `code` (the forms the
    catalogs give)."""
    if code in ("ja", "zh", "zh-Hant"):
        return "other"
    if code in ("fr", "pt"):
        return "one" if n in (0, 1) else "other"
    if code == "ru":
        if n % 10 == 1 and n % 100 != 11:
            return "one"
        return "few" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "many"
    if code == "ar":
        return {0: "zero", 1: "one", 2: "two"}.get(n) or ("few" if 3 <= n % 100 <= 10 else
                                                          "many" if 11 <= n % 100 <= 99 else "other")
    return "one" if n == 1 else "other"


def _one(text, code):
    catalog, patterns = _catalog(code)
    v = catalog.get(text)
    if isinstance(v, str) and v:
        return v
    for regex, order, key, _ in patterns:
        m = regex.match(text)
        # What stands for {0}… is a name or a number, never a sentence.
        if not m or any(re.search(r'[.!?]\s+[A-Z"(]', a) for a in m.groups()):
            continue
        args = {n: m.group(i + 1) for i, n in enumerate(order)}
        to = catalog[key]
        if isinstance(to, dict):
            try:
                to = to.get(plural_form(code, int(args.get(0, ""))), to.get("other"))
            except ValueError:
                to = to.get("other")
        if isinstance(to, str) and to:
            return re.sub(r"\{(\d)\}", lambda h: args.get(int(h.group(1)), h.group(0)), to)
    return None


def tr(text, code=None):
    """`text` in `code` (the store's language when None)."""
    code = code or language()
    text = str(text or "")
    if code == "en" or not text:
        return text
    whole = _one(text, code)
    if whole is not None:
        return whole
    parts = re.split(r'(?<=[.!?])(\s+)(?=[A-Z"(])', text)
    out = [p if i % 2 else (_one(p, code) or p) for i, p in enumerate(parts)]
    # Chinese and Japanese put no space after their 。
    return "".join("" if i % 2 and p == " " and re.search(r"[。！？]$", out[i - 1]) else p for i, p in enumerate(out))


def sentences(*texts, code=None):
    """Sentences in one line, each ended as its language ends one."""
    code = code or language()
    cjk = code in ("ja", "zh", "zh-Hant")
    out = []
    for text in texts:
        text = tr(text, code).strip()
        if text and text[-1] not in ".!?。！？":
            text += "。" if cjk else "."
        out.append(text)
    return ("" if cjk else " ").join(out)
