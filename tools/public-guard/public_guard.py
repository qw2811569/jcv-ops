"""Stop Google Drive IDs and the owner's ruling texts from entering a public repository.

A push is already public, so the pre-push hook is the real gate and CI is the backstop.
Every commit is read, not just the final diff: text added and removed again stays in history.
File names, file contents, commit and tag messages and ref names count; packed files (zip, docx) are not opened.
Findings name the place and a SHA-256, never the value itself.

  public_guard.py range BASE HEAD       check the commits in BASE..HEAD (CI)
  public_guard.py pre-push URL          check what a push would publish (git hook, refs on stdin)

.public-guard-allow in the repository root lists exceptions, one per line: the full SHA-256 of a value
that is meant to be public, or `path:<glob>` for downloaded third-party pages (Drive IDs only).
Standard library only; Python 3.9 or newer.
"""
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path
import re
import subprocess
import sys

EDGE = "A-Za-z0-9_-"
# File and folder IDs have 33 characters, native Docs 44, old folders 28 (0B...). A name may touch one with - or _.
BARE_ID = re.compile(rf"(?:(?<![{EDGE}])|(?<=[_-]))(?=(1[{EDGE}]{{43}}|1[{EDGE}]{{32}}|0B[{EDGE}]{{26}})(?:[_-]|(?![{EDGE}])))")
LINK_ID = re.compile(rf"(?:drive|docs|drive\.usercontent)\.google\.com/[^\s\"'<>]{{0,300}}?(?:/d/(?:e/)?|/folders/|[?&]id=)([{EDGE}]{{19,}})")
BASE64 = re.compile(r"[A-Za-z0-9+/]{120,}")
ESCAPE = re.compile(r"\\u([0-9A-Fa-f]{4})|(?:%|\\x)([0-9A-Fa-f]{2})|\\([nrt/])|(&amp;)|\\[23][0-7]{2}|\x1b\[[0-9;]*m")
# Dates such as those in session file names; the digits after them can look like the start of an ID.
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d(?:-\d\d(?![A-Za-z0-9]))?")
SYNTHETIC = re.compile(r"test|fake|example|dummy|fixture|synthetic|sample|placeholder|xxxx", re.I)
RULING_FILE = re.compile(r"(?i)(?:^|/)(?:[^/]*owner[-_]?rulings?|rulings?[-_]\d)[^/]*\.(?:jsonl?|ya?ml|md)\Z")
# A field that holds the owner's words, then a separator. What counts is Chinese text in its value.
RULING_KEY = re.compile(r"""(?ix) (?:owner_?(?:words|rulings?|statement|verbatim) | verbatim_owner_words | user_?quote) \w{0,40}
                            (?P<close> [\\"'`*)\]]{0,6} ) [ \t]{0,9}
                            (?: :[ \t]{0,9}[a-z][\w\[\], .|<>]{0,40}=(?!=) | \+?[:=：](?![=>]) ) [ \t]*""")
CHINESE = re.compile("[\u3400-\u9fff]")
# A plain value that ends right there: whatever follows on the line belongs to something else.
SCALAR = re.compile(r"""(?: [\w.$+-]+ | \[\] | \{\} | \\*"(?:[^"\\]|\\.)*" | '(?:[^'\\]|\\.|\'\')*' | `(?:[^`\\]|\\.)*` )
                        (?= [ \t]*(?:[,;}\])]|//|\Z|[\r\n]) | [ \t]+\#[ \t] )""", re.X)
TRIPLE = re.compile(r"""[\w.]*\(?[ \t]*[a-zA-Z]?(\"{3}|'{3})""")
BLOCK = re.compile(r"(?:!!?\w+[ \t]*)?[|>]?[-+\d]{0,2}[ \t]*(?:#.*)?\Z")
PIECES = re.compile(r"""["'`\n\r]|\\+(?=["'])""")
CODE_FILE = re.compile(r"\.(?:py|[cm]?[jt]sx?|sh|swift|css)\Z")
LONGEST = 1 << 20
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|fixtures?)/|[._-]test\.|(?:^|/)test_[^/]*\Z")
LOCK_FILE = re.compile(r"(?:^|/)(?:package-lock\.json|pnpm-lock\.yaml|yarn\.lock)\Z")
HINT = re.compile(rf"1[{EDGE}]{{32}}|0B[{EDGE}]{{26}}|google\.com|owner|user_?quote", re.I)


def git(*args, stdin=b""):
    proc = subprocess.run(["git", "--no-replace-objects", *args], input=stdin, capture_output=True)
    if proc.returncode:
        reason = re.sub(r"\w+://\S+", "<url>", proc.stderr.decode("utf-8", "replace"))  # It may hold a token.
        raise RuntimeError("git " + args[0] + " failed: " + reason.strip()[:300])
    return proc.stdout.decode("utf-8", "replace")


def decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    # Mostly NUL in between means UTF-16 without a mark; otherwise NUL separates fields.
    wide = data[:2000].count(0) * 3 > len(data[:2000])
    return data.replace(b"\0", b"" if wide else b" ").decode("utf-8", "replace")


def unescape(text):
    def plain(match):
        code = match[1] or match[2]
        char = chr(int(code, 16)) if code else {"/": "/"}.get(match[3], "&" if match[4] else " ")
        return char if char.isprintable() and not (match[2] and ord(char) > 126) else " "
    return ESCAPE.sub(plain, ESCAPE.sub(plain, text))


class Objects:
    """Read raw objects, so attributes, encodings and diff settings cannot hide anything."""

    def __init__(self):
        self.proc = subprocess.Popen(["git", "--no-replace-objects", "cat-file", "--batch"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, name):
        self.proc.stdin.write(name.encode() + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().split()
        if len(header) != 3:
            return "missing", ""
        data = self.proc.stdout.read(int(header[2]) + 1)
        return header[1].decode(), decode(data[:-1])

    def close(self):
        self.proc.communicate()


def ids(text):
    text = STAMP.sub(" ", unescape(text))
    # A published form is made to be opened by anyone.
    found = {m[1] for m in LINK_ID.finditer(text) if len(set(m[1])) >= 12 and "/forms/d/e/" not in m[0]}
    for match in BARE_ID.finditer(BASE64.sub(" ", text)):
        value = match[1]
        if (len(set(value)) >= 12 and re.search("[a-z]", value) and re.search("[A-Z]", value)
                and (re.search("[0-9]", value[1:]) or not re.search("[_-]", value))):
            found.add(value)
    return {value for value in found if not SYNTHETIC.search(value)}


def closing(text, start):
    """Return where the bracket at `start` closes; brackets inside strings do not count."""
    depth = 0
    for part in re.compile(r"""\"(?:[^"\\]|\\.)*"|'(?:[^'\\\n]|\\.)*'|[\[{(]|[\]})]""", re.S).finditer(text, start, start + LONGEST):
        depth += (part[0] in "[{(") - (part[0] in "]})")
        if not depth:
            return part.end()
    return min(len(text), start + LONGEST)


def ruling_value(text, key, start, line_start):
    """Return where the value of a field ends. When in doubt it is the rest of the line and what is indented below."""
    below = re.compile(r"""[ \t]*\r?\n\s*(?=["'`\[{\\])(?!\\*"[^"\n]*"\s*:)""").match(text, start)
    if below and key["close"]:
        start = below.end()  # JSON may put the value on the next line.
    triple = TRIPLE.match(text, start)
    if triple:
        end = text.find(triple[1], triple.end(), start + LONGEST)
        return end if end > 0 else start + LONGEST
    scalar = SCALAR.match(text, start, start + LONGEST)
    if scalar:
        return scalar.end()
    end = closing(text, start) if text[start:start + 1] in ("[", "{", "(") else start
    if end > start and re.compile(r"\s*(?:[,;}\])]|\Z)|[ \t]*[\r\n]").match(text, end):
        return end
    line_end = text.find("\n", end)
    line_end = min(line_end if line_end >= 0 else len(text), end + LONGEST // 16)
    before = text[line_start:key.start()]
    empty = BLOCK.match(text[start:line_end].rstrip("\r"))
    # Text without quotes is a value only when nothing but punctuation comes before the field.
    if not empty and end == start and text[start:start + 1] not in ("\"", "'", "`") and re.search(r"[^\W\d]", before):
        return start
    indent = len(before) - len(before.lstrip())
    while line_end < len(text):
        following = text.find("\n", line_end + 1)
        following = following if following >= 0 else len(text)
        line = text[line_end + 1:following]
        depth = len(line) - len(line.lstrip())
        if line.strip() and not (depth > indent or empty and depth == indent and line.lstrip().startswith("- ")):
            break
        line_end = following
    return line_end


def rulings(path, text):
    """Yield (line, Chinese text) for every piece of a ruling in a field."""
    text = unescape(text)
    schema = "schema" in path or '"$schema"' in text
    done = line = counted = 0
    for match in RULING_KEY.finditer(text):
        if match.start() < done:
            continue
        line += text.count("\n", counted, match.start())
        counted = match.start()
        line_start = max(text.rfind("\n", done, counted), text.rfind("\r", done, counted), done - 1) + 1
        done = max(ruling_value(text, match, match.end(), line_start), match.end())
        value = text[match.end():done].replace("（無）", "")
        if schema and re.match(r"""\{[^{}]*["']type["']\s*:""", value) or len(CHINESE.findall(value)) < (4 if CODE_FILE.search(path) else 1):
            continue
        at = line + 1
        for piece, stop in zip(PIECES.split(value), [*PIECES.findall(value), ""]):
            if CHINESE.search(piece):
                yield at, " ".join(piece.split())
            at += stop == "\n"


def findings(path, text, third_party=()):
    """Return {(rule, value): line} for one file or message; line 0 is the path itself."""
    found = {("drive-id", value): 0 for value in ids(path)}
    ruling_file = RULING_FILE.search(path)
    if LOCK_FILE.search(path) or not (ruling_file or HINT.search(text)):
        return found
    foreign = any(fnmatchcase(path, glob) for glob in third_party)
    for number, line in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        for value in () if foreign else ids(line):
            found.setdefault(("drive-id", value), number)
        if ruling_file and line.strip():
            found.setdefault(("owner-ruling", line.strip()), number)
    if not ruling_file and not TEST_FILE.search(path):
        for number, value in rulings(path, text):
            found.setdefault(("owner-ruling", value), number)
    return found


def changes(commits):
    """Return {commit: [{path: (old blob, new blob)} per parent]}."""
    fields = iter(git("diff-tree", "--stdin", "-r", "-m", "--root", "-z", "--no-renames",
                      stdin="\n".join(commits).encode() + b"\n").split("\0"))
    result = {}
    for field in fields:
        if field.startswith(":"):
            old_mode, new_mode, old, new, _ = field[1:].split(" ")
            result[commit][-1][next(fields)] = (old if old_mode != "160000" else "", new if new_mode != "160000" else "")
        elif field.strip():
            commit = field.strip()[:40]
            result.setdefault(commit, []).append({})
    return result


def check(revisions, tags=(), names=()):
    top = Path(git("rev-parse", "--show-toplevel").strip())
    allow = top / ".public-guard-allow"
    text = allow.read_text(encoding="utf-8", errors="replace") if allow.is_file() else ""
    allowed = {line.split("#")[0].strip() for line in text.splitlines()} - {""}
    third_party = sorted(entry[5:] for entry in allowed if entry.startswith("path:"))
    rows, objects, cache = [], Objects(), {}

    def report(where, place, found):
        for (rule, value), line in found.items():
            digest = hashlib.sha256(value.encode()).hexdigest()
            if digest not in allowed:
                for secret in ids(place):
                    place = place.replace(secret, "<id>")
                rows.append((where, f"{place}:{line}" if line else place, rule, digest))

    def look(path, blob):
        if not blob.strip("0"):
            return {}
        if (path, blob) not in cache:
            kind, body = objects.read(blob)
            if kind != "blob":
                raise RuntimeError(f"cannot read a file of the push ({kind})")
            cache[path, blob] = findings(path, body, third_party)
        return cache[path, blob]

    for name in names:
        report("push", "ref name", findings("", name))
    for tag in tags:
        report(tag[:10], "tag message", findings("", objects.read(tag)[1]))
    listing = git("rev-list", "--parents", "--stdin", stdin="\n".join(revisions).encode() + b"\n") if revisions else ""
    lines = [line.split() for line in listing.splitlines()]
    parents = {line[0]: line[1:] for line in lines}
    diffs = changes(parents) if parents else {}
    for commit in parents:
        message = objects.read(commit)[1].partition("\n\n")[2]
        report(commit[:10], "commit message", findings("", message))
        sides = diffs.get(commit, [])
        if len(sides) < max(1, len(parents[commit])):
            continue  # Nothing changed, or a merge that equals one of its parents.
        # A merge adds only what differs from every parent.
        paths = set(sides[0]).intersection(*sides[1:])
        # Whatever the same commit removes elsewhere was public already: the text only moved.
        before = {key for side in sides for path in (side if len(sides) == 1 else paths) for key in look(path, side[path][0])}
        for path in sorted(paths):
            new = look(path, sides[0][path][1])
            report(commit[:10], path, {key: line for key, line in new.items() if key not in before})
    objects.close()
    return rows


def pushed(lines):
    """Turn the hook's stdin into commits, tag objects and ref names."""
    heads, tags, names, objects = [], [], [], Objects()
    for line in filter(None, map(str.strip, lines)):
        fields = line.rsplit(" ", 3)
        if len(fields) != 4:
            raise RuntimeError("unexpected hook input")
        _, new, ref, _ = fields
        if not new.strip("0"):
            continue
        names.append(ref)
        kind, body = objects.read(new)
        while kind == "tag":
            tags.append(new)
            new = body.split("\n", 1)[0].split()[-1]
            kind, body = objects.read(new)
        if kind != "commit":
            raise RuntimeError(f"a pushed ref points to a {kind}")
        heads.append(new)
    objects.close()
    return heads, tags, names


def check_push(url, lines):
    heads, tags, names = pushed(lines)
    # Ask the remote what is public. Local tracking refs may still describe another repository.
    refs = dict(line.split("\t")[::-1] for line in git("ls-remote", "--heads", "--tags", url).splitlines())
    rows = []
    for attempt in range(2):
        objects = Objects()
        kinds = {sha: objects.read(sha)[0] for sha in set(refs.values())}
        objects.close()
        public = [sha for sha, kind in kinds.items() if kind in ("commit", "tag")]
        missing = [ref for ref, sha in refs.items() if kinds[sha] == "missing" and not ref.endswith("^{}")]
        rows = check([*heads, *("^" + sha for sha in public)] if heads else [], tags, [n for n in names if n not in refs])
        if not rows or not missing:
            break
        # A finding may be public already through a branch that moved on: get those commits and look again.
        git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--stdin", url, stdin="\n".join(missing).encode() + b"\n")
    return rows


def main(argv):
    if len(argv) == 3 and argv[0] == "range" and all(argv):
        rows = check([f"{argv[1]}..{argv[2]}"])
    elif len(argv) == 2 and argv[0] == "pre-push":
        rows = check_push(argv[1], sys.stdin)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for commit, place, rule, digest in rows:
        print(f"public-guard: {rule} {commit} {place} sha256={digest}", file=sys.stderr)
    if rows:
        print(f"public-guard: BLOCKED, {len(rows)} finding(s). 這個庫是公開的：Drive 連結／ID 和本人裁示原文不能進來。", file=sys.stderr)
        return 1
    print("public-guard: ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (RuntimeError, OSError, ValueError) as error:
        print(f"public-guard: cannot check, push refused ({error})", file=sys.stderr)
        sys.exit(1)
