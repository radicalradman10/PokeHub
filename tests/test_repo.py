import ast
import json
import os
import re
import unittest

from _load import ROOT

SKILLS = ["card-scout", "card-stock", "card-snipe", "card-resale", "card-price", "card-grade",
          "card-rarity", "card-collect", "card-fake", "card-ship", "card-budget", "pokehub"]
ABOUT = ("12 Claude skills that find the rarest Pokémon card drops, track where they're in stock, line up "
         "your order the second they release, resell at the peak, and show it all on one dashboard. Nothing "
         "is bought or sold without your yes.")
# skills that can lead to money moving carry the safety rule
MONEY_PATH = ["card-snipe", "card-resale", "card-budget", "card-stock", "card-ship"]
REPO = "https://github.com/radicalradman10/PokeHub"


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def flat(text):
    return " ".join(text.lower().split())


def every_text_file(skip_self=False):
    me = os.path.abspath(__file__)
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            path = os.path.join(base, f)
            if skip_self and os.path.abspath(path) == me:
                continue
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".html", ".svg")) or f == "LICENSE":
                yield path


def tools():
    for s in SKILLS:
        for f in sorted(os.listdir(os.path.join(ROOT, s))):
            if f.endswith(".py"):
                yield s, os.path.join(ROOT, s, f)


class Repo(unittest.TestCase):
    def test_twelve_skill_folders_at_the_root(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_nothing_else_at_the_root(self):
        root = sorted(d for d in os.listdir(ROOT)
                      if not d.startswith(".git") and d not in (".DS_Store",))
        self.assertEqual(root, sorted([".claude-plugin", "LICENSE", "README.md", "tests"] + SKILLS))

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, "%s description is too thin" % s)
            self.assertGreater(len(text.splitlines()), 60, s)

    def test_every_skill_has_one_tool_it_names(self):
        for s in SKILLS:
            py = [f for f in os.listdir(os.path.join(ROOT, s)) if f.endswith(".py")]
            self.assertEqual(len(py), 1, s)
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn('${CLAUDE_SKILL_DIR}/%s' % py[0], text, s)

    def test_money_path_skills_carry_the_safety_rule(self):
        for s in MONEY_PATH:
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            low = flat(text)
            self.assertIn("yes", low, s)
            self.assertIn("not financial advice", low, s)

    def test_the_sniper_never_acts_like_a_bot(self):
        _, text = frontmatter(os.path.join(ROOT, "card-snipe", "SKILL.md"))
        low = flat(text)
        for word in ("captcha", "queue", "password", "limit"):
            self.assertIn(word, low, word)

    def test_tools_are_standard_library_only(self):
        stdlib = {"__future__", "argparse", "csv", "datetime", "hashlib", "html", "importlib", "io", "json",
                  "math", "os", "re", "shutil", "statistics", "string", "sys", "tempfile", "textwrap", "time",
                  "unicodedata", "urllib", "zoneinfo", "collections", "functools", "itertools", "typing",
                  "pathlib", "random", "decimal", "fractions", "copy", "html.parser", "email", "gzip", "zlib",
                  "calendar", "dataclasses", "enum", "glob", "uuid", "socket", "ssl", "http", "locale",
                  "operator", "bisect", "contextlib", "traceback", "warnings", "xml", "base64", "struct",
                  "difflib", "fnmatch", "numbers",
                  "subprocess", "webbrowser", "ctypes",   # pokehub opens a window and adds an app
                  "hmac", "secrets", "threading"}         # and runs a helper so Settings can save
        for s, path in tools():
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), path)
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                for n in names:
                    self.assertIn(n.split(".")[0], stdlib, "%s imports %s" % (path, n))

    def test_tools_parse_as_python_3_8(self):
        for s, path in tools():
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            ast.parse(src, path, feature_version=(3, 8))
            self.assertNotIn(".removeprefix(", src, path)
            self.assertNotIn(".removesuffix(", src, path)

    def test_network_goes_through_one_door(self):
        for s, path in tools():
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            if "urlopen" in src:
                self.assertIn("def http_get(", src, path)
                self.assertEqual(src.count("urlopen("), 1, "%s: one urlopen, inside http_get" % path)
                self.assertIn("card-skill/1.0", src, path)

    def test_plugin_manifest_points_at_the_root_skills(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            plugin = json.load(fh)
        self.assertEqual(plugin["name"], "pokehub")
        self.assertEqual(plugin["skills"], "./")
        self.assertEqual(plugin["description"], ABOUT)
        self.assertEqual(plugin["repository"], REPO)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as fh:
            market = json.load(fh)
        self.assertEqual(market["name"], "pokehub")
        self.assertEqual(market["plugins"][0]["name"], "pokehub")
        self.assertEqual(market["plugins"][0]["source"], "./")

    def test_example_json_files_parse(self):
        for path in every_text_file():
            if path.endswith(".json"):
                with open(path, encoding="utf-8") as fh:
                    json.load(fh)

    def test_readme_carries_the_reel_copy(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        self.assertTrue(readme.startswith("# PokeHub"))
        for line in (ABOUT,
                     REPO + " install skill",
                     "/plugin marketplace add radicalradman10/PokeHub",
                     "/plugin install pokehub@pokehub",
                     "## Fine print",
                     "Not financial advice",
                     "not affiliated"):
            self.assertIn(line, readme)
        for s in SKILLS:
            self.assertIn("/" + s, readme, s)
            self.assertIn(s + "/", readme, s)

    def test_no_secrets_or_local_paths(self):
        bad = [re.compile(r"/Users/[a-z]"), re.compile(r"sk-ant-"), re.compile(r"gh[po]_[A-Za-z0-9]{20,}"),
               re.compile(r"jakeschincariol@"), re.compile(r"claude-501"),
               re.compile(r"[A-Za-z]:\\Users\\(?!you\\)"), re.compile(r"/home/[a-z]")]   # Windows and Linux home folders
        for path in every_text_file(skip_self=True):
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for rx in bad:
                self.assertIsNone(rx.search(text), "%s matches %s" % (path, rx.pattern))

    def test_the_invented_reel_set_is_not_in_the_repo(self):
        # the reel used an invented set as a stand-in; the repo only uses real data
        for path in every_text_file(skip_self=True):
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for word in ("Neon Tides", "Emberwing", "Voltail", "Tidefin"):
                self.assertNotIn(word, text, path)


if __name__ == "__main__":
    unittest.main()
