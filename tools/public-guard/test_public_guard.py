"""Run with python3 -B tools/public-guard/test_public_guard.py. IDs are generated, so this file holds none."""
import base64
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().with_name("public_guard.py")
ALPHABET = string.ascii_letters + string.digits + "-_"


def made_up(length=33, head="1", seed=7):
    return head + "aB3" + "".join(random.Random(seed).choices(ALPHABET, k=length - len(head) - 3))


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", LANG="en_US.UTF-8",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        self.git("init", "-q", "--bare", str(self.root / "remote"), cwd=self.root)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        self.git("remote", "add", "origin", str(self.root / "remote"))
        self.base = self.commit({"README.md": "start\n"})
        self.git("push", "-q", "origin", "main")

    def git(self, *args, cwd=None, ok=True):
        proc = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()
        return proc

    def commit(self, files, message="change"):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def guard(self, *args, stdin=""):
        return subprocess.run([sys.executable, "-I", "-B", str(GUARD), *args], cwd=self.repo, env=self.env,
                              input=stdin, capture_output=True, text=True)

    def check(self, blocked, *places):
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, int(blocked), proc.stdout + proc.stderr)
        for place in places:
            self.assertIn(place, proc.stderr)
        return proc.stderr

    def test_ids_and_links_are_blocked_without_printing_them(self):
        value, doc, old, shared = made_up(), made_up(44), made_up(28, "0B"), made_up(19, "0A")
        self.commit({"docs/a b.md": f"x\n資料夾 `{value}`\n", "文件.md": f"https://docs.google.com/document/d/{doc}/edit\n",
                     "c.json": f'{{"id": "{old}"}}\n', "d.md": f"https://drive.google.com/drive/u/0/folders/{shared}?usp=x\n",
                     "e.md": f"https://drive.usercontent.google.com/download?id={value}&export=download\n"})
        text = self.check(True, "docs/a b.md:2", "文件.md:1", "c.json:1", "d.md:1", "e.md:1", "5 finding(s)")
        for secret in (value, doc, old, shared):
            self.assertNotIn(secret, text)

    def test_ids_that_touch_other_text(self):
        value = made_up()
        lines = [f'"a\\n{value}"', f"next=%2Ffolders%2F{value}", f"{value}_old.txt", f"folder-{value}", f"({value})",
                 "https:\\/\\/drive.google.com\\/drive\\/folders\\/" + value, f"https://drive.google.com/open?x=1&amp;id={value}",
                 "https://drive.google.com/file/d/1" + "qWeRtYuIoPaSdFgHjKlZ-cVbNmQwErTy" + "/view"]
        lines += [f"\\x3d{value}", str(f"夾{value}".encode()), json.dumps(f"資料夾：{value}"), json.dumps(f"「{value}」"), f"next%253D{value}", f"\x1b[31m{value}\x1b[0m",
                  "https://docs.google.com/document/d/e/" + value + "/pub", f"id\\u003d{value}"]
        for line in lines:
            with self.subTest(line=line.replace(value, "<id>")):
                self.commit({"a.md": line + "\n"})
                self.check(True, "a.md:1", "1 finding(s)")
                self.git("reset", "-q", "--hard", self.base)

    def test_paths_are_checked_and_masked(self):
        value = made_up()
        self.commit({f"receipts/{value}.json": f"see {value}\n"})
        self.assertNotIn(value, self.check(True, "receipts/<id>.json", "1 finding(s)"))

    def test_files_that_git_calls_binary(self):
        value = made_up()
        self.commit({"a.csv": f"x資料夾{value}\n".encode("utf-16"), "b.bin": b"\0\1\nname\0" + value.encode() + b"\0", "c.txt": value + "\n",
                     "d/owner-rulings.jsonl": '{"id":"R900"}\n', ".gitattributes": "*.txt -diff\n*.jsonl binary\n"})
        self.check(True, "a.csv:1", "b.bin:2", "c.txt:1", "d/owner-rulings.jsonl:1", "4 finding(s)")

    def test_embedded_pictures_pass(self):
        data = base64.b64encode(random.Random(1).randbytes(600_000)).decode()
        self.commit({"page.html": f'<img src="data:image/png;base64,{data}">\n'})
        self.check(False)

    def test_ordinary_text_passes(self):
        self.commit({"a.md": "\n".join([
            "a" * 40, hashlib.sha256(b"x").hexdigest(), "1" + "0" * 32, "1-a-long-kebab-case-name-in-lowercase",
            "rollout-2026-12-22T10-30-05-019b7c1e-2f3a-7d44-9c10-aa55bb66cc77.jsonl", made_up()[:32], made_up() + "Z9", made_up(33, "1TEST"), "https://drive.google.com/drive/my-drive",
            "https://drive.google.com/drive/folders/<資料夾 ID>"]) + "\n",
            "package-lock.json": f'"integrity": "sha512-{made_up()}/x=="\n'})
        self.check(False)

    def test_text_removed_later_is_still_blocked(self):
        self.commit({"a.md": made_up() + "\n"})
        self.commit({"a.md": "gone\n"})
        self.check(True, "a.md:1")

    def test_moving_a_published_line_passes(self):
        value = made_up()
        self.base = self.commit({"a.md": f"{value}\nother\n"})
        self.commit({"a.md": f"other\n- {value}\n"})
        self.check(False)
        self.commit({"b.md": f"{value}\n"})
        self.check(True, "b.md:1")

    def test_commit_message_and_merge_resolution(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit({"README.md": "side\n"})
        self.git("checkout", "-q", "main")
        self.commit({"README.md": "main\n"})
        self.git("merge", "-q", "side", ok=False)
        self.commit({"README.md": f"both {made_up()}\n"}, "merge")
        self.assertEqual(len(self.git("rev-list", "--parents", "-1", "HEAD").split()), 3)
        self.commit({}, f"see {made_up(33, '1', 9)}")
        self.check(True, "README.md:1", "commit message", "2 finding(s)")

    def test_commit_messages_that_look_like_a_diff(self):
        for seed, line in enumerate(("copy {} to inbox", "+++ b/x\n@@ -1 +1 @@\n+{}", "new {}", "index {}", '{{"owner_words": "原話 {}"}}')):
            with self.subTest(line=line):
                self.commit({}, "subject\n\n" + line.format(made_up(33, "1", seed)))
                self.assertIn("commit message", self.check(True))
                self.git("reset", "-q", "--hard", self.base)

    def test_a_merge_that_takes_one_side_passes(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit({"README.md": made_up() + "\n"})
        side = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        self.commit({"README.md": "main\n"})
        self.git("merge", "-q", "-s", "ours", "side")
        proc = self.guard("range", f"{side}", "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_owner_rulings(self):
        self.commit({"decisions/owner-rulings.jsonl": '{"id":"R900"}\n', "docs/x.json": '{"owner_words": "原話"}\n',
                     "docs/ok.json": '{"owner_words": "（無）", "owner_words_verbatim": true}\n{"owner_words": ""}\n',
                     "tests/x.json": '{"owner_words": "fixture"}\n', "tools/a.test.mjs": "x = '{\"owner_words\":\"f\"}'\n"})
        text = self.check(True, "decisions/owner-rulings.jsonl:1", "docs/x.json:1", "2 finding(s)")
        self.assertNotIn("原話", text)

    def test_owner_rulings_in_other_shapes(self):
        shapes = {"r/2026-owner-rulings.json": '{"verbatim": ["原話"]}', "a.jsonl": '{"user_quote": "原話"}',
                  "b.json": '{"owner_words": ["原話"]}', "c.json": '{\n"owner_words": [\n"原話"]}', "d.yml": "owner_words: '原話'",
                  "e.yaml": "owner_words: |\n  原話", "f.json": '{"ownerWords": "原話"}', "g.json": '{"owner_words_verbatim": "原話"}',
                  "h/OWNER-RULINGS.md": "原話", "h/rulings-20261222.md": "原話", "h/owner_rulings.jsonl": "{}", "i.json": '{"ownerRuling": "照原話做"}',
                  "j.json": json.dumps({"owner_ruling": "照原話做"}), "k.yml": "owner_words: 原話", "l.yml": "- owner_words:\n  - 原話",
                  "m.py": "owner_words = '照原話去做'", "n.json": '{"owner_words": {"text": "原話"}}', "o.json": '{"owner_words":\n "原話"}',
                  "p.json": json.dumps({"owner_ruling": {"at": "2026-12-22", "by": "x", "ruling": "照原話做"}}, ensure_ascii=False),
                  "q.json": json.dumps({"a": {"owner_ruling": {"at": "2026-12-22", "ruling": "照原話做"}}}, indent=2),
                  "r.json": json.dumps({"owner_words": ["a", "原話"]}, ensure_ascii=False, indent=2), "s.yml": "owner_ruling: 照原話做",
                  "t.json": '{\n  "owner_ruling":\n  "照原話做"\n}', "u.md": "---\nowner_words: |\n  原話\n---", "v.md": "owner_words: 原話",
                  "w.yml": "x:\n  owner_words:\n  - id: 1\n    text: 原話", "x.py": 'OWNER_WORDS = """\n照原話去做\n"""', "y.json": '{\\"owner_words\\": \\"原話\\"}',
                  "z.mjs": "const c = { ownerWords: `照原話去做` }", "A.md": "owner_ruling: PR #128 原話", "B.md": "owner_ruling: [PD-5] 原話",
                  "C.md": '- `owner_ruling`: "A" 原話', "D.md": "**owner_words**: (12/22) 原話", "E.md": "owner_ruling：原話", "F.md": "1. owner_words: `A` 原話",
                  "G.json": json.dumps({"owner_words": ["x" * 99] * 99 + ["原話"]}, ensure_ascii=False),
                  "H.json": json.dumps({"owner_rulings": [{"type": None, "ruling_type": "string", "text": "原話"}]}, ensure_ascii=False),
                  "I.py": 'row["owner_words"] = "照原話去做"', "J.py": 'OWNER_RULINGS: list[str] = [\n    "照原話去做",\n]',
                  "K.py": 'OWNER_WORDS: str = dedent("""\n照原話去做\n""")', "L.ts": 'const ownerWords: string = "照原話去做"',
                  "M.mjs": 'const ownerWords =\n  "OK, " +\n  "照原話去做"', "N.yml": "owner_words: 'Don''t wait: 原話'",
                  "O.yml": "owner_words: go on\n  原話", "P.yml": "owner_words: |2-\n  原話", "Q.yml": "owner_words: !!str |\n  原話",
                  "R.yml": "owner_words: OK, 原話", "S.md": "- [x] PD-5 owner_ruling: 原話", "T.md": "owner_ruling (12/22): 原話", "U.md": "owner_words:\n> 原話",
                  "V.md": "owner_words:\n```\n原話\n```", "W.sh": 'echo "{\\"id\\":1,\\"owner_words\\":\\"原話\\"}" >> x', "X.md": "Owner ruling: 原話", "e1.sh": "OWNER_WORDS=\"$(cat <<'EOF'\n原話\nEOF\n)\"", "e0.sh": "OWNER_WORDS=$(cat << 'EOF'\n原話\nEOF\n)", "e2.py": 'OWNER_RULINGS = ("R1", "照原話去做")', "e3.py": 'OWNER_RULINGS = frozenset(\n    {\n        "照原話去做",\n    }\n)',
                  "e4.js": "const OWNER_RULINGS = Object.freeze(\n  [\n    ['R1', '照原話去做'],\n  ],\n)", "e5.py": 'x = {"owner_words": "照原話去做，設 a=b", "at": "x"}', "e6.md": "Owner ruling 2026-10-15 Q1 = 原話",
                  "c0.yml": "owner_rulings:\n- id: 1\n  text: x\n- id: 2\n  text: 原話", "c1.md": "**Owner ruling:**\n\n原話", "c2.md": "Owner rulings:\n1. 原話", "c3.sh": "OWNER_WORDS=$(cat <<'EOT'\n原話\nEOT\n)", "c4.toml": 'owner_words = """\n原話\n"""',
                  "c5.py": 'OWNER_RULINGS = [\n  # R075\n  "照原話去做",\n]', "c6.js": "const x = { ownerRuling: { at: '12/22', text: '照原話去做' } }", "c7.ts": 'const ownerWords: readonly string[] = ["照原話去做"]',
                  "c8.py": 'OWNER_RULINGS = [dict(id="R1", text="照原話去做")]', "c9.md": "User quote: 原話", "d1.json": '{"user-quote": "原話"}', "d2.md": "owner_ruling 本人 12/22：原話",
                  "d3.yml": "owner_ruling:  # R075\n  text: 原話", "d4.md": '```json\n"owner_ruling": {"at": "12/22",\n  "text": "原話"}\n```', "d5.json": '{"$schema": "x", "owner_ruling": {"type": "decision", "text": "原話"}}',
                  "d6.json": '{"owner_statement": "原話"}', "d7.json": '{"owner_verbatim": "原話"}', "d8.json": '{"owner_quote": "原話"}', "d9.js": "const ownerWords = '原話四字'",
                  "b1.md": "`owner_ruling`（本人 12/22）：原話", "b2.md": "見 owner-rulings.jsonl:3，owner_words: 原話",
                  "Y.mjs": 'const OWNER_RULINGS = Object.freeze([\n  "R1",\n  "照原話去做",\n])', "Z.json": json.dumps({"body": json.dumps({"owner_words": "原話"})}),
                  "a1.mjs": "const c = {\n  ownerWords:\n    '照原話去做',\n}", "a2.json": '{"t": "x",\n "owner_words": "原話",\n}', "a3.jsonl": '{"a": 1}\n{"owner_words": "原話"}\n',
                  "decisions/owner-rulings/R075.md": "x", "decisions/rulings.jsonl": "{}"}
        for name, text in shapes.items():
            with self.subTest(name=name):
                self.commit({name: text + "\n"})
                self.assertIn(name, self.check(True))
                self.git("reset", "-q", "--hard", self.base)

    def test_ruling_fields_without_text_pass(self):
        self.commit({"a.json": json.dumps({"owner_words": "（無）", "ownerRuling": "R075", "owner_words_verbatim": True}),
                     "b.yml": "owner_words: null\nowner_words: true  # flag\n", "c.mjs": "if (x.owner_words === '（無）') y = { owner_words: z }\n",
                     "d.schema.json": '{"owner_words": {"type": "string", "description": "本人原話"}}\n', "docs/rulings.md": "怎麼寫裁示\n",
                     "e.py": 'OWNER_WORDS = "owner_words"\nowner_words = [x for x in rows]\ndef f(owner_words: str, name="中文"): pass\nfail("缺 owner_words：不可為空")\nx = row.owner_words ? row.owner_words : \'沒有\'\nowner_ruling_file = "裁示/"\n',
                     "f.py": 'if not row.get("owner_words"):\n    raise ValueError("本人原話不可為空")\nowner_words = row["owner_words"]  # 本人原話放這裡\n'
                             'class OwnerRuling:\n    """本人裁示的資料。"""\ndef add(owner_words: str, source="本人對話原文"): pass\nowner_words: str | None = None  # 本人原話放這裡\n',
                     "h.yml": '- owner_words: （無）\n  title: 中文\n- owner_ruling: ""\n  title: 中文\n- owner_ruling: 75\n  title: 中文\n', "n.json": '{"$schema": "x", "properties": {"owner_ruling": {"type": "integer", "description": "本人裁示編號"}, "owner_words": {"$ref": "#/x", "description": "本人原話"}}}',
                     "k.sh": '[ -n "$OWNER_WORDS" ] || { echo "error: 缺原話"; }\nOWNER_RULINGS=a/b.jsonl  # 裁示檔\nOWNER_WORDS=\necho "中文"\n',
                     "l.js": "const ownerWords = '三個字'\nif (!ownerWords) throw new Error('本人原話不可為空')\n", "m.md": "owner_words:\ntitle: 中文\n\nowner_ruling:\n## 中文標題\n",
                     "i.md": "docs(owner-rulings): 改說明\n見 owner-rulings.jsonl:12 的說明\n有 `owner_words` 的列才算，其他情況：不算\n",
                     "j.jsonl": '{"owner_ruling": 75, "title": "中文"}\n{"title": "中文", "owner_words": null}\n',
                     "e.ts": "type A = { owner_words: string; // 本人說的話\n  other: string }\n",
                     "f.yml": 'owner_words: ""\nnext: 中文\nowner_words: "（無）"\nowner_words:\nother: 中文\nowner_ruling: 75  # 中文說明\n',
                     "g.json": '{"owner_ruling": 75, "title": "中文"}\n{"owner_words": null,\n "title": "中文"}\n{"owner_words": [], "x": ["中文"]}\n'})
        self.check(False)

    def test_ruling_is_known_by_its_value(self):
        self.base = self.commit({"a.json": json.dumps({"owner_words": "原話", "n": 1}, ensure_ascii=False)})
        self.commit({"a.json": json.dumps({"n": 2, "owner_words": "原話"}, ensure_ascii=False, indent=4)})
        self.check(False)
        self.commit({"a.json": json.dumps({"n": 2, "owner_words": "原話改了"}, ensure_ascii=False, indent=4)})
        self.check(True, "a.json:3")
        # A list is known by its items: taking one away or adding one does not bring back the others.
        items = [f"原話{n}" for n in "一二三四"] * 50
        self.base = self.commit({"b.json": json.dumps({"owner_words": items[:199]})})
        self.commit({"b.json": json.dumps({"owner_words": items[1:199]}, ensure_ascii=False, indent=2)})
        self.check(False)
        self.commit({"b.json": json.dumps({"owner_words": items[1:199] + ["新原話"]}, ensure_ascii=False, indent=2)})
        self.check(True, "b.json:201", "1 finding(s)")

    def test_ruling_moved_out_of_a_test_folder(self):
        self.base = self.commit({"tests/x.json": '{"owner_words": "原話"}\n'})
        self.git("mv", "tests/x.json", "x.json")
        self.commit({})
        self.check(True, "x.json:1")

    def test_published_form_and_dates_in_names(self):
        value = "12" + made_up()[2:]
        self.commit({"a.md": f"https://docs.google.com/forms/d/e/{made_up(56, '1')}/viewform\n"})
        self.check(False)
        self.commit({"b.md": f"r/2026-12-22T10-30-{value}.json\n"})
        self.check(True, "b.md:1")

    def test_allow_file(self):
        value, page = made_up(), made_up(33, "1", 9)
        self.commit({"a.md": value + "\n", "raw/deep/p.html": f"https://drive.google.com/file/d/{page}/view\n",
                     ".public-guard-allow": f"# reason\n{hashlib.sha256(value.encode()).hexdigest()}  # public form\npath:raw/*.html\n"})
        self.check(False)
        self.commit({"raw/rulings.html": '{"owner_words": "原話"}\n'})
        self.check(True, "raw/rulings.html:1", "1 finding(s)")

    def hook(self):
        path = self.repo / ".git/hooks/pre-push"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -B "{GUARD}" pre-push "$2"\n', encoding="utf-8")
        path.chmod(0o755)

    def test_real_push(self):
        self.hook()
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"a.md": made_up() + "\n"})
        proc = self.git("push", "-q", "origin", "topic", ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("a.md:1", proc.stderr)
        self.assertEqual(self.git("ls-remote", "origin", "topic"), "")
        self.git("checkout", "-q", "main")
        self.commit({"b.md": "fine\n"})
        self.git("push", "-q", "origin", "main")
        self.git("push", "-q", "origin", "main:refs/heads/copy")
        self.git("push", "-q", "origin", ":copy")

    def test_push_of_tags_odd_refs_and_urls(self):
        self.hook()
        value, url = made_up(), str(self.root / "remote")
        self.git("tag", "-a", "v1", "-m", f"release {value}")
        self.git("tag", "blob", self.git("rev-parse", "HEAD:README.md"))
        self.base = self.commit({"a.md": value + "\n"}, "secret here")
        for args, word in [(("origin", "v1"), "tag message"), (("origin", "blob"), "points to a blob"),
                           (("origin", "HEAD^{/secret here}:refs/heads/x"), "a.md:1"), ((url, "HEAD:refs/heads/x"), "a.md:1"),
                           (("origin", f"HEAD~1:refs/heads/{value}"), "ref name")]:
            with self.subTest(args=word):
                proc = self.git("push", "-q", *args, ok=False)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(word, proc.stderr.split("error: failed")[0])
        # An ID that is public already does not stop the next push by URL.
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.commit({"b.md": "fine\n"})
        self.git("push", "-q", url, "main")

    def test_public_branch_name_and_secret_in_url(self):
        self.hook()
        value = made_up()
        self.git("push", "-q", "--no-verify", "origin", f"main:refs/heads/x-{value}")
        self.commit({"b.md": "fine\n"})
        self.git("push", "-q", "origin", f"main:refs/heads/x-{value}")
        proc = subprocess.run([sys.executable, "-I", "-B", str(GUARD), "pre-push", "http://s3cret@127.0.0.1:1/x"], cwd=self.repo,
                              input="", capture_output=True, text=True)
        self.assertEqual((proc.returncode, "s3cret" in proc.stderr), (1, False), proc.stderr)

    def test_only_the_remote_knows_what_is_public(self):
        self.hook()
        self.commit({"a.md": made_up() + "\n"})
        self.git("push", "-q", "--no-verify", "origin", "main")
        # origin now means a new repository, but the tracking refs still describe the old one.
        self.git("init", "-q", "--bare", str(self.root / "public"), cwd=self.root)
        self.git("remote", "set-url", "origin", str(self.root / "public"))
        self.commit({"b.md": "fine\n"})
        self.assertIn("a.md:1", self.git("push", "-q", "origin", "main", ok=False).stderr)
        # A branch that moved on elsewhere: the public commits are fetched before the push is refused.
        self.git("remote", "set-url", "origin", str(self.root / "remote"))
        self.git("clone", "-q", str(self.root / "remote"), str(self.root / "other"), cwd=self.root)
        other = self.root / "other"
        self.git("checkout", "-q", "main", cwd=other)
        self.git("commit", "-q", "--allow-empty", "-m", "newer", cwd=other)
        self.git("push", "-q", "origin", "main", cwd=other)
        self.git("push", "-q", "origin", "HEAD:refs/heads/topic")

    def test_installed_hook_keeps_the_existing_one(self):
        old = self.repo / ".git/hooks/pre-push"
        old.parent.mkdir(exist_ok=True)
        old.write_text('#!/bin/sh\ncat > "$(git rev-parse --show-toplevel)/../seen"\necho "$1" >> ../args\ntest ! -e ../refuse\n', encoding="utf-8")
        old.chmod(0o755)
        for _ in range(2):
            subprocess.run(["bash", str(GUARD.with_name("install-hooks.sh")), GUARD.name, str(self.repo)],
                           cwd=GUARD.parent, env=self.env, check=True, capture_output=True)
        self.assertNotEqual(subprocess.run(["bash", str(GUARD.with_name("install-hooks.sh")), str(GUARD), str(self.root)],
                                           env=self.env, capture_output=True).returncode, 0)
        head = self.commit({"b.md": "fine\n"})
        self.git("push", "-q", "origin", "main")
        self.assertIn(head, (self.root / "seen").read_text())
        self.assertEqual((self.root / "args").read_text(), "origin\n")
        self.commit({"c.md": "fine\n"})
        (self.root / "refuse").touch()
        self.assertNotEqual(self.git("push", "-q", "origin", "main", ok=False).returncode, 0)
        (self.root / "refuse").unlink()
        self.commit({"d.md": made_up() + "\n"})
        self.assertNotEqual(self.git("push", "-q", "origin", "main", ok=False).returncode, 0)

    def test_cannot_check_means_refused(self):
        proc = self.guard("range", "0" * 39 + "1", "HEAD")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot check", proc.stderr)
        self.assertEqual(self.guard("nonsense").returncode, 2)


class PrivateTermsTest(unittest.TestCase):
    TERM = "ZZTERM"
    CN_TERM = "範例字詞"
    SECRET = "ZZSECRET"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.guard_copy = self.root / "guard" / "public_guard.py"
        self.guard_copy.parent.mkdir()
        shutil.copy2(GUARD, self.guard_copy)
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", LANG="en_US.UTF-8",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        self.git("init", "-q", "--bare", str(self.root / "remote"), cwd=self.root)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        self.git("remote", "add", "origin", str(self.root / "remote"))
        self.base = self.commit({"README.md": "start\n"})
        self.git("push", "-q", "origin", "main")

    def git(self, *args, cwd=None, ok=True):
        proc = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()
        return proc

    def commit(self, files, message="change"):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def guard(self, *args, stdin=""):
        return subprocess.run([sys.executable, "-I", "-B", str(self.guard_copy), *args], cwd=self.repo, env=self.env,
                              input=stdin, capture_output=True, text=True)

    def hook(self):
        path = self.repo / ".git/hooks/pre-push"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -B "{self.guard_copy}" pre-push "$2"\n', encoding="utf-8")
        path.chmod(0o755)

    def write_terms(self, content=None, repo="remote"):
        path = self.guard_copy.parent / "private-terms" / f"{repo}.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            content = f"# fake terms for tests\n\n{self.TERM}\n{self.CN_TERM}\n"
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def assert_no_leak(self, proc, *terms):
        combined = (proc.stdout + "\n" + proc.stderr).casefold()
        for term in terms:
            self.assertNotIn(term.casefold(), combined, proc.stdout + proc.stderr)

    def test_content_hit_is_blocked_without_leaking(self):
        self.write_terms()
        self.commit({"notes/a.md": f"hello {self.TERM.lower()}\n", "notes/b.md": f"這是{self.CN_TERM}\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("private-term", proc.stderr)
        self.assertIn("notes/a.md:1", proc.stderr)
        self.assertIn("notes/b.md:1", proc.stderr)
        self.assertIn("本庫私有字詞", proc.stderr)
        self.assertIn(f"sha256={hashlib.sha256(self.TERM.casefold().encode()).hexdigest()}", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        # Leading UTF-8 BOM must not disable the term on line 1.
        self.write_terms(b"\xef\xbb\xbf" + f"{self.TERM}\n{self.CN_TERM}\n".encode("utf-8"))
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("notes/a.md:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_filename_hit_is_masked(self):
        self.write_terms()
        self.commit({f"docs/{self.TERM}.md": f"line {self.CN_TERM}\n", "docs/%5a%5aTERM.md": "ok\n",
                     f"docs/{self.TERM}-%5a%5aTERM.md": "mixed\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("docs/<term>.md sha256=", proc.stderr)
        self.assertIn("docs/<term>.md:1 sha256=", proc.stderr)
        self.assertIn("docs/<term>-<term>.md sha256=", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_commit_message_branch_and_tag_are_blocked(self):
        self.write_terms()
        self.hook()
        self.git("tag", "-a", "v1", "-m", f"tag {self.TERM}")
        proc = self.git("push", "-q", "origin", "v1", ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("tag message:", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        proc = self.git("push", "-q", "origin", f"HEAD:refs/heads/feat-{self.TERM}", ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ref name", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        self.commit({}, f"msg with {self.TERM}")
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("commit message:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_lock_and_test_files_are_checked(self):
        self.write_terms()
        self.commit({"package-lock.json": f'{{"name": "{self.TERM}"}}\n', "pnpm-lock.yaml": f"a: {self.TERM}\n",
                     "yarn.lock": f"{self.TERM}:\n", "tests/x.json": f'{{"k": "{self.CN_TERM}"}}\n',
                     "tools/a.test.mjs": f"// {self.TERM}\n", "test_a.py": f"x = '{self.TERM}'\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        for place in ("package-lock.json:1", "pnpm-lock.yaml:1", "yarn.lock:1", "tests/x.json:1", "tools/a.test.mjs:1", "test_a.py:1"):
            self.assertIn(place, proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_added_then_deleted_is_still_blocked(self):
        self.write_terms()
        self.commit({"a.md": f"{self.TERM}\n"})
        self.commit({"a.md": "removed\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("a.md:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_same_file_existing_passes_but_move_is_blocked(self):
        self.write_terms()
        self.base = self.commit({"a.md": f"keep {self.TERM}\n"})
        self.commit({"a.md": f"still {self.TERM.lower()}\nmore\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        # Moving to another file by delete + add is blocked.
        self.base = self.git("rev-parse", "HEAD")
        self.commit({"a.md": "clean\n", "b.md": f"moved {self.TERM}\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("b.md:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        # Moving via git mv is also blocked.
        self.git("reset", "-q", "--hard", self.base)
        self.git("mv", "a.md", "c.md")
        self.commit({})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("c.md:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_escaped_forms_are_blocked(self):
        self.write_terms()
        samples = [r"\u005a\u005aTERM", r"\u7bc4\u4f8b\u5b57\u8a5e", "%5a%5aTERM"]
        for sample in samples:
            with self.subTest(sample=sample):
                self.commit({"a.md": sample + "\n"})
                proc = self.guard("range", self.base, "HEAD")
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("a.md:1", proc.stderr)
                self.assert_no_leak(proc, self.TERM, self.CN_TERM)
                self.git("reset", "-q", "--hard", self.base)

    def test_allow_file_does_not_exempt_private_terms(self):
        self.write_terms()
        digests = "\n".join(hashlib.sha256(v.encode()).hexdigest() for v in (self.TERM, self.TERM.casefold(), self.CN_TERM))
        self.commit({".public-guard-allow": digests + "\npath:raw/*.html\n", "raw/page.html": f"{self.TERM}\n", "a.md": f"{self.CN_TERM}\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("raw/page.html:1", proc.stderr)
        self.assertIn("a.md:1", proc.stderr)
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)

    def test_other_repo_url_shapes_and_no_origin(self):
        self.write_terms(repo="other")
        self.commit({"a.md": f"{self.TERM}\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "public-guard: ok\n")
        self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        # Check URL parsing variants for repo name extraction and rejection of invalid names.
        self.write_terms(repo="my_repo-1.2")
        for url in ("https://example.com/org/my_repo-1.2.git", "https://example.com/org/my_repo-1.2/", "git@example.com:org/my_repo-1.2.git"):
            with self.subTest(url=url):
                self.git("remote", "set-url", "origin", url)
                proc = self.guard("range", self.base, "HEAD")
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assert_no_leak(proc, self.TERM, self.CN_TERM)
        for url in ("https://example.com/org/..", "https://example.com/org/a%20b"):
            with self.subTest(url=url):
                self.git("remote", "set-url", "origin", url)
                proc = self.guard("range", self.base, "HEAD")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # No origin remote means no terms file.
        self.git("remote", "remove", "origin")
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_no_terms_file_keeps_output_identical(self):
        self.commit({"a.md": made_up() + "\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("BLOCKED, 1 finding(s). 這個庫是公開的：Drive 連結／ID 和本人裁示原文不能進來。", proc.stderr)
        self.assertNotIn("私有字詞", proc.stderr)
        self.git("reset", "-q", "--hard", self.base)
        self.commit({"a.md": "clean\n"})
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "public-guard: ok\n", ""))

    def test_broken_terms_file_refuses_without_leaking(self):
        cases = [
            ("bad_utf8", f"{self.TERM}\n".encode() + b"\xff" + self.SECRET.encode() + b"\n", "line 2"),
            ("bad_regex", f"{self.TERM}\n(?P<{self.SECRET}>a)(?P<{self.SECRET}>b)\n", "line 2"),
            ("inline_flag", f"{self.TERM}\nZZ(?i){self.SECRET}\n", "line 2"),
            ("empty_star", f"{self.TERM}\na*\n", "line 2"),
            ("empty_alt", f"# comment\n\n{self.SECRET}|\n", "line 3"),
        ]
        for label, content, line_note in cases:
            with self.subTest(case=label):
                self.write_terms(content)
                proc = self.guard("range", self.base, "HEAD")
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("cannot check", proc.stderr)
                self.assertIn(line_note, proc.stderr)
                self.assert_no_leak(proc, self.TERM, self.SECRET)
        # Directory in place of terms file.
        path = self.guard_copy.parent / "private-terms" / "remote.txt"
        path.unlink()
        path.mkdir()
        proc = self.guard("range", self.base, "HEAD")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("cannot check", proc.stderr)
        path.rmdir()
        # Unreadable terms file (skip only if running as root).
        if os.geteuid() != 0:
            path = self.write_terms(f"{self.SECRET}\n")
            path.chmod(0)
            try:
                proc = self.guard("range", self.base, "HEAD")
            finally:
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("cannot check", proc.stderr)
            self.assert_no_leak(proc, self.SECRET)


if __name__ == "__main__":
    unittest.main()
