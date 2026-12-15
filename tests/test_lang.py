"""The page's languages (baristore/lang/<code>.json): every text the page
puts through t() or plural() is in every catalog, the catalogs hold the same
texts, each translation keeps its English's {0}… and <b>, and a count has
the plural forms of its language. The website's (docs/lang/<code>.json):
every text it marks is in every catalog, with the same tags.

    python3 -I tests/test_lang.py"""

import html.parser
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LANG = os.path.join(ROOT, "baristore", "lang")
# Intl.PluralRules' categories (CLDR) of each language.
FORMS = {"es": {"one", "many", "other"}, "pt": {"one", "many", "other"}, "fr": {"one", "many", "other"},
         "tr": {"one", "other"}, "ru": {"one", "few", "many", "other"},
         "ar": {"zero", "one", "two", "few", "many", "other"}, "zh": {"other"}, "zh-Hant": {"other"}, "ja": {"other"}}
# Whose nouns change with the count: a count is a set of forms there, never one text.
INFLECTED = {"es", "pt", "fr", "ru", "ar"}


def page():
    with open(os.path.join(ROOT, "baristore", "page.html"), encoding="utf-8") as f:
        return f.read()


def page_keys(html):
    """The literal texts of t("…"), of what ask() and toast() put through tr() (a toast's own text when
    BariStore's answer has none too)
    (a sheet's title, message and button), and the counts of plural(n, "…")."""
    keys = set()
    for m in re.finditer(r'(?:(?<![\w.$])t\(|toast\((?:r\.message \|\| )?|\b(?:title|message|ok): )"((?:\\.|[^"\\])*)"', html):
        keys.add(json.loads('"%s"' % m.group(1)))
    keys.discard("")
    counts = {"{0} " + m.group(1) for m in re.finditer(r'plural\([^,()]+,\s*"([^"]+)"', html)}
    # timeLeft's: plural(n, unit + " left", …).
    counts |= {"{0} day left", "{0} hour left"}
    return keys, counts


def holes(text):
    return sorted(set(re.findall(r"\{\d\}", text)))


def bold(text):
    return re.findall(r"</?b>", text)


class Catalogs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogs = {}
        for name in sorted(os.listdir(LANG)):
            with open(os.path.join(LANG, name), encoding="utf-8") as f:
                cls.catalogs[name[:-5]] = json.load(f)

    def test_the_page_offers_them(self):
        listed = re.search(r"const LANGUAGES = (\[.*?\]);", page(), re.S).group(1)
        codes = [c for c, _ in json.loads(listed)]
        self.assertEqual(codes[0], "en")
        self.assertEqual(sorted(codes[1:]), sorted(self.catalogs))
        self.assertEqual(set(self.catalogs), set(FORMS))

    def test_every_text_of_the_page(self):
        keys, counts = page_keys(page())
        self.assertGreater(len(keys), 300)
        for code, catalog in self.catalogs.items():
            self.assertEqual(sorted((keys | counts) - set(catalog)), [], code)
            for k in counts:
                self.assertNotIn(k, keys, "a count goes through plural(): %s" % k)

    def test_app_id_notes(self):
        """The tags My Apps and the Reuse list put by App IDs (app.label_app_ids), through tr()."""
        with open(os.path.join(ROOT, "baristore", "app.py"), encoding="utf-8") as f:
            src = f.read()
        body = src[src.index("def label_app_ids"):src.index("def save_team")]
        notes = {n.replace("%s", "{0}") for n in re.findall(r'"((?:used by|created under|under) [^"]*%s[^"]*|extension)"', body)}
        self.assertEqual(len(notes), 4, notes)
        for code, catalog in self.catalogs.items():
            self.assertEqual(sorted(notes - set(catalog)), [], code)

    def test_task_titles(self):
        """A task's title as it runs and as it ended (app.ENDS), through tr()."""
        with open(os.path.join(ROOT, "baristore", "app.py"), encoding="utf-8") as f:
            src = f.read()
        body = src[src.index("ENDS = ("):src.index("def ended")]
        titles = {t.replace("%s", "{0}") for t in re.findall(r'"([^"]+)"', body)}
        self.assertEqual(len(titles), 51, titles)
        for code, catalog in self.catalogs.items():
            self.assertEqual(sorted(titles - set(catalog)), [], code)

    def test_alike(self):
        first = set(self.catalogs["tr"])
        for code, catalog in self.catalogs.items():
            self.assertEqual(sorted(set(catalog) ^ first), [], code)

    def test_translations(self):
        for code, catalog in self.catalogs.items():
            for key, value in catalog.items():
                where = "%s: %r" % (code, key)
                if isinstance(value, str):
                    self.assertTrue(value, where)
                    self.assertEqual(holes(value), holes(key), where)
                    self.assertEqual(bold(value), bold(key), where)
                    continue
                self.assertIsInstance(value, dict, where)
                self.assertIn("other", value, where)
                self.assertLessEqual(set(value), FORMS[code], where)
                for form, text in value.items():
                    self.assertTrue(text, where)
                    # Arabic says one and two in words ("تطبيق واحد", "تطبيقان").
                    left_out = code == "ar" and form in ("one", "two")
                    want = [h for h in holes(key) if h != "{0}"] if left_out and "{0}" not in text else holes(key)
                    self.assertEqual(holes(text), want, "%s %s" % (where, form))
                    self.assertEqual(bold(text), bold(key), where)

    def test_counts(self):
        counted = {k for catalog in self.catalogs.values() for k, v in catalog.items() if isinstance(v, dict)}
        _, counts = page_keys(page())
        self.assertLessEqual(counts, counted)
        for code in INFLECTED:
            for k in counted:
                self.assertIsInstance(self.catalogs[code][k], dict, "%s: %r" % (code, k))
        for k in counted:
            self.assertIn("{0}", k)


class Answers(unittest.TestCase):
    """A command's one line in the page's language (texts.py), as a Shortcut shows it."""
    def test_in_the_page_language(self):
        import sys
        sys.path.insert(0, ROOT)
        from baristore import app, texts
        failing = app.ended("Refreshing all apps", False)
        # A task's title as it ended, by its title as it ran (owner, 1.4.0-alpha.1).
        self.assertEqual([app.ended(t, True) for t in ("Installing LiveContainer", "Pairing file", "Updating SERFIX",
                                                       "Updating UTM", "Something else")],
                         ["LiveContainer installed", "Pairing file sent", "SERFIX updated", "UTM updated", "Something else"])
        self.assertEqual(app.ended("LiveContainer to LiveContainer", False), "Couldn't send LiveContainer to LiveContainer")
        self.assertEqual(texts.sentences(failing, "Not on Wi-Fi. Join Wi-Fi and try again.", code="en"),
                         "Couldn't refresh the apps. Not on Wi-Fi. Join Wi-Fi and try again.")
        self.assertEqual(texts.sentences(failing, "Not on Wi-Fi. Join Wi-Fi and try again.", code="tr"),
                         "Uygulamalar yenilenemedi. Wi-Fi'da değilsiniz. Wi-Fi'a katılın ve yeniden deneyin.")
        self.assertEqual(texts.tr("All apps are refreshed for 6 more days.", "ru"), "Все приложения продлены еще на 6 дней.")
        self.assertEqual(texts.tr("JIT enabled for Dolphin", "tr"), "Dolphin için JIT açıldı")
        self.assertTrue(texts.sentences("Couldn't pair", "Cancelled.", code="ja").endswith("。"))
        self.assertEqual(texts.language_of(["zh-TW", "en"]), "zh-Hant")
        self.assertEqual(texts.language_of(["de-DE", "tr-TR"]), "tr")
        self.assertEqual([texts.plural_form("ru", n) for n in (1, 3, 5, 11, 21)], ["one", "few", "many", "many", "one"])

    def test_every_answer(self):
        with open(os.path.join(ROOT, "baristore", "main.py"), encoding="utf-8") as f:
            src = f.read()
        said = {t.replace("%s", "{0}") for t in re.findall(r'texts\.sentences\([^"]*"([^"]+\.)"', src)}
        self.assertEqual(len(said), 5, said)
        for name in os.listdir(LANG):
            with open(os.path.join(LANG, name), encoding="utf-8") as f:
                self.assertEqual(sorted(said - set(json.load(f))), [], name)


def site_keys(src):
    """What docs/index.html looks up: each [data-t] element's inner HTML
    (spaces made single), each [data-ta] attribute, the title, its script's
    t("…") and the screens' captions."""
    starts = [0]
    for line in src.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    keys, stack = set(), []

    class Marked(html.parser.HTMLParser):
        def at(self):
            line, column = self.getpos()
            return starts[line - 1] + column

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if "data-ta" in a:
                keys.add(a[a["data-ta"]])
            if tag not in ("img", "br", "input", "meta", "link", "source"):
                stack.append((tag, self.at() + len(self.get_starttag_text()) if "data-t" in a else None))

        def handle_endtag(self, tag):
            while stack:
                name, start = stack.pop()
                if name == tag:
                    if start is not None:
                        keys.add(re.sub(r"\s+", " ", src[start:self.at()]).strip())
                    return

    Marked(convert_charrefs=False).feed(src)
    keys.add(re.search(r"<title>(.*?)</title>", src).group(1))
    script = src[src.index("<script>"):]
    keys |= set(re.findall(r'(?<![\w.])t\("([^"]+)"\)', script))
    keys |= set(json.loads(re.search(r"const captions = (\[.*?\]);", script).group(1)))
    return keys


class Website(unittest.TestCase):
    def test_catalogs(self):
        with open(os.path.join(ROOT, "docs", "index.html"), encoding="utf-8") as f:
            src = f.read()
        keys = site_keys(src)
        self.assertGreater(len(keys), 100)
        listed = json.loads(re.search(r"const LANGUAGES = (\[.*?\]);", src, re.S).group(1))
        self.assertEqual(listed, json.loads(re.search(r"const LANGUAGES = (\[.*?\]);", page(), re.S).group(1)))
        folder = os.path.join(ROOT, "docs", "lang")
        self.assertEqual(sorted(os.listdir(folder)), sorted(c + ".json" for c, _ in listed[1:]))
        for code, _ in listed[1:]:
            with open(os.path.join(folder, code + ".json"), encoding="utf-8") as f:
                catalog = json.load(f)
            self.assertEqual(sorted(set(catalog) ^ keys), [], code)
            for key, value in catalog.items():
                self.assertTrue(value.strip(), "%s: %r" % (code, key))
                self.assertEqual(sorted(re.findall(r"<[^>]+>", value)), sorted(re.findall(r"<[^>]+>", key)), "%s: %r" % (code, key))


if __name__ == "__main__":
    unittest.main(verbosity=1)
