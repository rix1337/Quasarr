"""Every text the Sites page can show has a catalog entry in each language."""

import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "quasarr"
STATIC = ROOT / "web" / "static"
SITES_JS = ("sites", "sites-common", "site-page", "site-requirements")
LANGUAGES = ("de", "fr", "es")

# Literals that are code, not texts: HTTP verbs, keys, events, requirement names the
# server sends, states, ARIA values and HTML tags. Everything else must be in the catalogs.
CODE = {
    "GET", "POST", "PUT", "DELETE", "HEAD", "Content-Type", "application/json",
    "Enter", "Escape", "Tab", "use strict", "T12:00:00", "px", "no-store",
    "FlareSolverr", "Radarr", "Sonarr", "Radarr or Sonarr", "Login", "JUNKIES",
    "Cache-Control", "Error: ",
    "Last ", " failed: ",  # the compatible English status sentence of the API
    "Hostnames", "Settings", "Docs",
}  # fmt: skip
TAGS = {
    "a", "b", "p", "li", "ul", "h1", "h3", "h4", "div", "span", "strong", "pre",
    "form", "input", "button", "article", "section", "header", "details", "summary",
    "img", "textarea", "select", "label",
}  # fmt: skip
WORDS = {
    "alert", "polite", "dialog", "group", "tab", "tablist", "status", "question",
    "none", "auto", "nearest", "narrow", "true", "false", "string", "busy", "pending",
    "running", "verify", "error", "warn", "ok", "quiet", "need", "service", "login",
    "off", "on", "no", "all", "needs", "working", "check", "done", "failed", "fixed",
    "list", "link", "reader", "address", "setup", "activity", "hour", "minute", "day",
    "text", "role", "page", "board", "custom", "builtin", "kind", "lang",
    "empty", "timeout", "focus", "blur", "click", "resize", "username", "password",
    "focusin", "focusout", "keydown", "mousedown", "mouseenter", "mouseleave",
    "hashchange", "href", "className", "address-form",
    "login-form", "global-modal-buttons",
    "global-modal-content", "plan-host",
    "problem-text", "inline-form address-form", "inline-form login-form",
    "link-button switch-site", "current-password", "new-password", "submit", "summary", "apply", "add", "box", "plan", "hint",
    "object", "nav", "next", "prev", "number", "sites-hash", "title", "quasarr-import-text", "tabpanel", "catalog", "btn-primary submit", "primary", "TEMPLATE", "key-link", "plan-single", "sites-import-left", "null", "pointercancel", "pointerdown", "pointermove", "pointerup", "sites-refocus-remove", "sites-removed",
    "sites-live", ":test:", ":row:",
}  # fmt: skip


def literals(source):
    """Every string literal of a script, skipping comments and regular expressions."""
    found, i, n, prev, word = [], 0, len(source), "", ""
    while i < n:
        c = source[i]
        if source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j < 0 else j
        elif source.startswith("/*", i):
            j = source.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "'\"`":
            j, buf, dynamic = i + 1, [], False
            while j < n and source[j] != c:
                if source[j] == "\\":
                    buf.append(source[j : j + 2])
                    j += 2
                    continue
                dynamic = dynamic or source.startswith("${", j)
                buf.append(source[j])
                j += 1
            if not dynamic:
                found.append("".join(buf).replace("\\'", "'").replace('\\"', '"'))
            i, prev = j + 1, "s"
        elif c == "/" and (prev in "(,=:[!&|?{};" or word in ("return", "typeof")):
            j, cls = i + 1, False
            while j < n:
                if source[j] == "\\":
                    j += 2
                    continue
                cls = (source[j] == "[") or (cls and source[j] != "]")
                if source[j] == "/" and not cls:
                    break
                j += 1
            i, prev = j + 1, "r"
            while i < n and source[i].isalpha():
                i += 1
        elif c.isalnum() or c in "_$":
            j = i
            while j < n and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            word, prev, i = source[i:j], "w", j
        else:
            if not c.isspace():
                prev, word = c, ""
            i += 1
    return found


def known_ids():
    ids = set()
    for path in (ROOT / "web").glob("*.py"):
        ids.update(re.findall(r'id="([\w-]+)"', path.read_text(encoding="utf-8")))
    css = "".join(p.read_text(encoding="utf-8") for p in STATIC.glob("*.css"))
    return ids | set(re.findall(r"\.([A-Za-z][\w-]*)", css))


def is_code(text, names):
    if text in CODE or text in TAGS or text in WORDS:
        return True
    if (
        re.match(r"^[\s.#/:\[(]|[/:=]$|^(data|aria)-", text.lstrip())
        or text[:1] in " .#/:[("
    ):
        return True
    if (
        re.fullmatch(r"[a-z]+(, [a-z]+)+", text)
        or re.search(r"[\[\]()]", text)
        or text.endswith(":")
    ):
        return True
    if "\\" in text or text.endswith(("-", " ")) and " " not in text.strip():
        return True
    tokens = text.split()
    return bool(tokens) and all(token.rstrip(":") in names for token in tokens)


def script_texts():
    names = known_ids()
    texts = set()
    for name in SITES_JS:
        for text in literals((STATIC / f"{name}.js").read_text(encoding="utf-8")):
            if re.search("[A-Za-z]", text) and not is_code(text, names):
                texts.add(text)
    return texts


def page_texts():
    source = (ROOT / "web" / "sites.py").read_text(encoding="utf-8")
    return {m.strip() for m in re.findall(r"data-ui[^>]*>([^<{]+)<", source)}


def server_texts():
    """Texts the Sites API returns: errors, messages, statuses and fetch reasons."""
    found = set()
    for name in ("storage/setup/sites.py", "storage/setup/site_editor.py"):
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            pairs = []
            if isinstance(node, ast.Dict):
                pairs = [
                    (k.value, v)
                    for k, v in zip(node.keys, node.values, strict=True)
                    if isinstance(k, ast.Constant)
                ]
            elif isinstance(node, ast.keyword):
                pairs = [(node.arg, node.value)]
            elif isinstance(node, ast.Subscript) and isinstance(
                node.slice, ast.Constant
            ):
                continue
            for key, value in pairs:
                if key in ("error", "message", "named_error"):
                    # direct values only: not the keys of a lookup inside a call
                    branches = (
                        [value.body, value.orelse]
                        if isinstance(value, ast.IfExp)
                        else [value]
                    )
                    found.update(
                        b.value
                        for b in branches
                        if isinstance(b, ast.Constant)
                        and isinstance(b.value, str)
                        and b.value
                    )
    source = (ROOT / "storage/setup/sites.py").read_text(encoding="utf-8")
    found.update(re.findall(r'return "((?:it|its|the)[^"]+)"', source))
    found.update(re.findall(r'return "(it [^"]+)", ', source))
    found.update(re.findall(r'result\["named_error"\] = "([^"]+)"', source))
    found.update(re.findall(r'return "ok", "([^"]+)"', source))
    found.update(re.findall(r'return "warn", "([^"]+)"', source))
    found.update(re.findall(r'state, text = "warn", "([^"]+)"', source))
    # the reasons a hostname is refused before any request, shown capitalised
    for reason in re.findall(
        r'DefinitionError\(\s*"hostname: ([^"]+)"',
        (ROOT / "search/sources/helpers/custom_source.py").read_text(encoding="utf-8"),
    ):
        found.add(reason[:1].upper() + reason[1:])
    # the hostname errors travel as ``error = (catalog key, values)``
    shared = ast.parse((ROOT / "providers/shared_state.py").read_text(encoding="utf-8"))
    for node in ast.walk(shared):
        if (
            isinstance(node, ast.Assign)
            and [t.id for t in node.targets if isinstance(t, ast.Name)] == ["error"]
            and isinstance(node.value, ast.Tuple)
        ):
            found.add(node.value.elts[0].value)
    return found


def catalogs():
    return {
        language: json.loads(
            (STATIC / "i18n" / f"{language}.json").read_text(encoding="utf-8")
        )
        for language in LANGUAGES
    }


class SitesCatalogTests(unittest.TestCase):
    def test_the_scanner_reads_quotes_comments_and_regular_expressions(self):
        source = (
            "const a = 'One'; // 'Two'\n/* 'Three' */ const r = /[\"']x/g;\n"
            'const b = "Four"; const c = `Five`; const d = `Six ${a}`;\n'
        )
        self.assertEqual(["One", "Four", "Five"], literals(source))

    def test_every_text_of_the_sites_page_is_in_each_language(self):
        texts = script_texts() | page_texts() | server_texts()
        texts = {t for t in texts if re.search("[A-Za-z]{2}", t) and t not in CODE}
        self.assertGreater(len(texts), 150)
        for language, catalog in catalogs().items():
            missing = sorted(text for text in texts if text not in catalog)
            self.maxDiff = None
            self.assertEqual([], missing, f"missing in {language}.json")

    def test_one_term_names_one_state_in_every_place(self):
        for language, catalog in catalogs().items():
            for state in ("Working", "Needs you", "Switched off"):
                self.assertEqual(
                    catalog[state] + " {count}", catalog[f"{state} {{count}}"], language
                )
            self.assertEqual(catalog["Off"], catalog["Switched off"], language)
            self.assertNotEqual(catalog["Account login"], catalog["Log in"], language)


if __name__ == "__main__":
    unittest.main()
