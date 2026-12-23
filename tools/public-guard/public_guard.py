"""Stop Google Drive IDs and the owner's ruling texts from entering a public repository.

A push is already public, so the pre-push hook is the real gate and CI is the backstop.
Every commit is read, not just the final diff: text added and removed again stays in history.
File names, file contents, commit and tag messages and ref names count; packed files (zip, docx) are not opened.
Findings name the place and a SHA-256, never the value itself.

  public_guard.py range BASE HEAD       check the commits in BASE..HEAD (CI)
  public_guard.py pre-push URL          check what a push would publish (git hook, refs on stdin)

.public-guard-allow in the repository root lists exceptions, one per line: the full SHA-256 of a value
that is meant to be public, or `path:<glob>` for downloaded third-party pages (Drive IDs only).
private-terms/<repo>.txt next to this script checks per-repo case-insensitive regexes (`private-term`); .public-guard-allow does not apply to them.
Standard library only; Python 3.9 or newer.
"""
from fnmatch import fnmatchcase
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import warnings

EDGE = "A-Za-z0-9_-"
# File and folder IDs have 33 characters, native Docs 44, old folders 28 (0B...). A name may touch one with - or _.
BARE_ID = re.compile(rf"(?:(?<![{EDGE}])|(?<=[_-]))(?=(1[{EDGE}]{{43}}|1[{EDGE}]{{32}}|0B[{EDGE}]{{26}})(?:[_-]|(?![{EDGE}])))")
LINK_ID = re.compile(rf"(?:drive|docs|drive\.usercontent)\.google\.com/[^\s\"'<>]{{0,300}}?(?:/d/(?:e/)?|/folders/|[?&]id=)([{EDGE}]{{19,}})")
BASE64 = re.compile(r"[A-Za-z0-9+/]{120,}")
ESCAPE = re.compile(r"\\u([0-9A-Fa-f]{4})|(?:%|\\x)([0-9A-Fa-f]{2})|\\([nrt/])|(&amp;)|\\[23][0-7]{2}|\x1b\[[0-9;]*m")
# Dates such as those in session file names; the digits after them can look like the start of an ID.
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d(?:-\d\d(?![A-Za-z0-9]))?")
SYNTHETIC = re.compile(r"test|fake|example|dummy|fixture|synthetic|sample|placeholder|xxxx", re.I)
RULING_FILE = re.compile(r"(?i)(?:^|/)(?:owner[-_]?rulings?/.*|[^/]*owner[-_]?rulings?[^/]*|rulings?[-_]\d[^/]*)\.(?:jsonl?|ya?ml|md)\Z"
                         r"|(?:^|/)rulings?\.(?:jsonl?|ya?ml)\Z")
# Names of fields that hold the owner's words. A ruling is such a field with Chinese text in its value; see README.md.
FIELD = re.compile(r"(?i)owner[-_ ]?(?:words|rulings?|statement|verbatim|quotes?)|user[-_ ]?quote")
SCHEMA_TYPES = ("string", "object", "array", "boolean", "integer", "number")
CHINESE = re.compile("[\u3400-\u9fff]")
SCOPE = re.compile(r"\A\w+\([\w, -]*\)!?:")  # docs(owner-rulings): ...
# In notes: the field, at most a few more words or a remark in brackets, then a separator. owner-rulings.jsonl:12 is a file name.
GAP = r"(?:[^:=：，。；、,;（(|\u3400-\u9fff]{0,24}|[^:=：，。；、,;（(|]{0,12})"
NOTE_FIELD = re.compile(rf"(?:{FIELD.pattern[4:]})(?![\w-]*\.\w)[a-z0-9_]{{0,40}}{GAP}(?:[(（][^)）]{{0,40}}[)）]{GAP})?[:=：]", re.I)
# The value starts on the next line: nothing, or a YAML marker, an opening quote or bracket, a here-document.
NOTHING = re.compile(r"""[\s*_)]*(?:&\w+\s*)?(?:!!?\w+\s*)?(?:[|>][-+\d]{0,2})?\s*(?:["']?(?:\$\(cat )?<<-?\s*["']?\w+["']?|\"{3}|["'`]|[\[{(]+)?\s*\Z""")
COMMENT = re.compile(r"""\A(?:("[^"]*"|'[^']*'|[^\s"'#]\S*)\s+)?#\s.*""")
NEXT_FIELD = re.compile(r"""\s*(?:- )?["']?[\w -]+["']?\s*:(?:\s|\Z)""")
PIECES = re.compile(r"""["'`\n\r]|\\+(?=["'])""")
CODE_FILE = re.compile(r"\.(?:py|[cm]?[jt]sx?|swift)\Z")
STRING = r"""(?:\"{3}.*?\"{3}|\'{3}.*?\'{3}|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)"""
# In code: field, maybe a type, "=" or ":", then a string (maybe in a call) or a list or object with strings somewhere in it.
CODE_VALUE = re.compile(rf"""(?xs) \w{{0,40}} [\\"'`\]]{{0,3}} [ \t]*
                             (?: (?: : (?: [^=,()\[<\n"'`] | \[[^\]\n]{{0,60}}\] | <[^>\n]{{0,60}}> ){{0,60}} )? =(?![=>])\s* | :(?!\s*\n\s*(?:\"{{3}}|\'{{3}}))\s* )
                             (?: (?: (?:new[ ])? (?:Object\.freeze|frozenset|tuple|list|set|dict|Map|Set) \s* | (?:new[ ])? [\w.]{{1,60}} \(\s* (?=[\[{{]) )? (?P<open> [\[{{(] )
                               | (?:new[ ])? [\w.]{{0,60}} (?:[ \t]*\(\s*)* (?P<text> {STRING} (?: \s*\+?\s* {STRING} )* ) )""")
BRACKET = re.compile(rf"(?s){STRING}|[\[{{(]|[\]}})]")
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|fixtures?)/|[._-]test\.|(?:^|/)test_[^/]*\Z")
LOCK_FILE = re.compile(r"(?:^|/)(?:package-lock\.json|pnpm-lock\.yaml|yarn\.lock)\Z")
HINT = re.compile(rf"1[{EDGE}]{{32}}|0B[{EDGE}]{{26}}|google\.com|owner|user[-_ ]?quote", re.I)
REPO_NAME = re.compile(r"[A-Za-z0-9._-]+\Z")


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


def load_terms(url):
    name = re.split(r"[/:]", url.strip().rstrip("/"))[-1].removesuffix(".git")
    if not REPO_NAME.match(name) or name in (".", ".."):
        return ()
    path = Path(__file__).absolute().parent / "private-terms" / f"{name}.txt"
    try:
        path.lstat()
    except FileNotFoundError:
        return ()
    patterns = []
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for number, raw in enumerate(path.read_bytes().removeprefix(b"\xef\xbb\xbf").splitlines(), 1):
            try:
                line = raw.decode("utf-8").strip()
                if not line or line.startswith("#"):
                    continue
                compiled = re.compile(line, re.I)
            except (UnicodeDecodeError, re.error, Warning):
                raise ValueError(f"private-terms line {number}: invalid entry")
            if compiled.search("") is not None:
                raise ValueError(f"private-terms line {number}: matches empty string")
            patterns.append(compiled)
    return tuple(patterns)


def term_hits(text, terms):
    if not terms:
        return ()
    plain = unescape(text)
    parts = (text,) if plain == text else (text, plain)
    return [match[0].casefold() for part in parts for pattern in terms for match in pattern.finditer(part) if match[0]]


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


def pieces(text):
    """Return the Chinese parts of a value, however it is quoted or wrapped."""
    return [" ".join(piece.split()) for piece in PIECES.split(text.replace("（無）", "")) if CHINESE.search(piece)]


def json_rulings(value, schema, inside=False):
    if isinstance(value, dict):
        if inside and schema and (value.get("type") in SCHEMA_TYPES or isinstance(value.get("type"), list) or "$ref" in value or "enum" in value):
            return
        for key, item in value.items():
            yield from json_rulings(item, schema, inside or bool(FIELD.search(key)))
    elif isinstance(value, list):
        for item in value:
            yield from json_rulings(item, schema, inside)
    elif isinstance(value, str):
        if inside:
            yield from pieces(value)
        elif FIELD.search(value):  # Text or JSON kept in a string.
            yield from (piece for _, piece in text_rulings(value))


def text_rulings(text):
    """In notes, YAML, messages: Chinese after the field and a separator on that line, or in the lines that belong to it."""
    lines = text.splitlines()
    for number, line in enumerate(lines):
        field = FIELD.search(line)
        if not field:
            continue
        try:
            found = list(json_rulings(json.loads(line), False)) if line.lstrip()[:1] == "{" else None
        except (ValueError, RecursionError):
            found = None
        if found is not None:
            yield from ((number + 1, piece) for piece in found)
            continue
        line = SCOPE.sub("", unescape(line))
        field = NOTE_FIELD.search(line)
        if not field:
            continue
        value = COMMENT.sub(r"\1", line[field.end():].strip())
        yield from ((number + 1, piece) for piece in pieces(value))
        short, indent = " ".join(value.split()), len(line) - len(line.lstrip())
        starts_below = len(short) < 40 and NOTHING.match(short) and (short or field[0][-1] != "=")
        starts_below = starts_below or sum(map(value.count, "[{")) > sum(map(value.count, "]}"))
        fence = blank = deeper = False
        for below in range(number + 1, min(number + 500, len(lines))):
            other = unescape(lines[below])
            text_below = other.strip()
            if text_below[:3] == "```" and starts_below:
                if fence:
                    break
                fence = True
            elif not text_below:
                blank = True
            elif not fence:
                if len(other) - len(other.lstrip()) > indent:
                    if not starts_below and NEXT_FIELD.match(other):
                        break
                    deeper = True
                elif starts_below and text_below[:2] == "- " and line.lstrip()[:2] != "- ":
                    pass  # A YAML list may stand as far left as its field.
                elif not starts_below or FIELD.search(other) or deeper or blank and below > number + 2 or text_below[0] == "#" or NEXT_FIELD.match(other):
                    break  # Another field, heading or paragraph.
            if not FIELD.search(other):
                yield from ((below + 1, piece) for piece in pieces(other))


def code_rulings(text):
    """In code: a string given to the field, at least four Chinese characters. Comments and messages do not count."""
    line = counted = done = 0
    for field in FIELD.finditer(text):
        if field.start() < done:
            continue
        line, counted = line + text.count("\n", counted, field.start()), field.start()
        value = CODE_VALUE.match(text, field.end())
        if not value:
            continue
        found, depth = value["text"], 1
        if value["open"]:
            parts = []
            done = min(len(text), value.end("open") + (1 << 20))
            for part in BRACKET.finditer(text, value.end("open"), done):
                depth += (part[0] in "([{") - (part[0] in ")]}")
                if not depth:
                    done = part.end()
                    break
                parts.append(part[0] if len(part[0]) > 1 else "\n")
            found = "\n".join(parts)
        found = unescape(found)
        if len(CHINESE.findall(found)) >= 4:
            yield from ((line + 1, piece) for piece in pieces(found))


def rulings(path, text):
    """Yield (line, Chinese text) for every piece of a ruling."""
    if not FIELD.search(text):
        return
    if CODE_FILE.search(path):
        yield from code_rulings(text)
        return
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        yield from text_rulings(text)
        return
    lines = text.splitlines() if isinstance(value, (dict, list)) else []
    places = {}
    for number, line in enumerate(lines, 1):
        for piece in pieces(unescape(line)):
            places.setdefault(piece, number)
    for piece in json_rulings(value, "schema" in path or isinstance(value, dict) and "$schema" in value):
        yield places.get(piece, 1), piece


def findings(path, text, third_party=(), terms=()):
    """Return {(rule, value): line} for one file or message; line 0 is the path itself."""
    found = {("drive-id", value): 0 for value in ids(path)}
    found.update({("private-term", value): 0 for value in term_hits(path, terms)})
    ruling_file = RULING_FILE.search(path)
    scan_other = not LOCK_FILE.search(path) and (ruling_file or HINT.search(text))
    if not scan_other and not terms:
        return found
    foreign = any(fnmatchcase(path, glob) for glob in third_party)
    for number, line in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        for value in term_hits(line, terms):
            found.setdefault(("private-term", value), number)
        if scan_other:
            for value in () if foreign else ids(line):
                found.setdefault(("drive-id", value), number)
            if ruling_file and line.strip():
                found.setdefault(("owner-ruling", line.strip()), number)
    if scan_other and not ruling_file and not TEST_FILE.search(path):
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


def check(revisions, tags=(), names=(), terms=()):
    top = Path(git("rev-parse", "--show-toplevel").strip())
    allow = top / ".public-guard-allow"
    text = allow.read_text(encoding="utf-8", errors="replace") if allow.is_file() else ""
    allowed = {line.split("#")[0].strip() for line in text.splitlines()} - {""}
    third_party = sorted(entry[5:] for entry in allowed if entry.startswith("path:"))
    rows, objects, cache = [], Objects(), {}

    def report(where, place, found, is_path=False):
        for (rule, value), line in found.items():
            digest = hashlib.sha256(value.encode()).hexdigest()
            if rule == "private-term" or digest not in allowed:
                shown = place
                for secret in ids(shown):
                    shown = shown.replace(secret, "<id>")
                for pattern in terms if is_path else ():
                    shown = pattern.sub("<term>", shown)
                    if pattern.search(unescape(shown)):
                        shown = pattern.sub("<term>", unescape(shown))
                rows.append((where, f"{shown}:{line}" if line else shown, rule, digest))

    def look(path, blob):
        if not blob.strip("0"):
            return {}
        if (path, blob) not in cache:
            kind, body = objects.read(blob)
            if kind != "blob":
                raise RuntimeError(f"cannot read a file of the push ({kind})")
            cache[path, blob] = findings(path, body, third_party, terms)
        return cache[path, blob]

    for name in names:
        report("push", "ref name", findings("", name, terms=terms))
    for tag in tags:
        report(tag[:10], "tag message", findings("", objects.read(tag)[1], terms=terms))
    listing = git("rev-list", "--parents", "--stdin", stdin="\n".join(revisions).encode() + b"\n") if revisions else ""
    lines = [line.split() for line in listing.splitlines()]
    parents = {line[0]: line[1:] for line in lines}
    diffs = changes(parents) if parents else {}
    for commit in parents:
        message = objects.read(commit)[1].partition("\n\n")[2]
        report(commit[:10], "commit message", findings("", message, terms=terms))
        sides = diffs.get(commit, [])
        if len(sides) < max(1, len(parents[commit])):
            continue  # Nothing changed, or a merge that equals one of its parents.
        # A merge adds only what differs from every parent.
        paths = set(sides[0]).intersection(*sides[1:])
        # Whatever the same commit removes elsewhere was public already: the text only moved.
        before = {key for side in sides for path in (side if len(sides) == 1 else paths) for key in look(path, side[path][0])}
        for path in sorted(paths):
            new = look(path, sides[0][path][1])
            same = {key for side in sides for key in look(path, side[path][0])}
            report(commit[:10], path, {key: line for key, line in new.items() if key not in (same if key[0] == "private-term" else before)}, True)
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


def check_push(url, lines, terms=()):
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
        rows = check([*heads, *("^" + sha for sha in public)] if heads else [], tags, [n for n in names if n not in refs], terms)
        if not rows or not missing:
            break
        # A finding may be public already through a branch that moved on: get those commits and look again.
        git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--stdin", url, stdin="\n".join(missing).encode() + b"\n")
    return rows


def main(argv):
    if len(argv) == 3 and argv[0] == "range" and all(argv):
        try:
            origin = git("remote", "get-url", "origin").strip()
        except RuntimeError:
            origin = ""
        terms = load_terms(origin)
        rows = check([f"{argv[1]}..{argv[2]}"], terms=terms)
    elif len(argv) == 2 and argv[0] == "pre-push":
        terms = load_terms(argv[1])
        rows = check_push(argv[1], sys.stdin, terms)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for commit, place, rule, digest in rows:
        print(f"public-guard: {rule} {commit} {place} sha256={digest}", file=sys.stderr)
    if rows:
        what = "Drive 連結／ID、本人裁示原文和本庫私有字詞" if terms else "Drive 連結／ID 和本人裁示原文"
        print(f"public-guard: BLOCKED, {len(rows)} finding(s). 這個庫是公開的：{what}不能進來。", file=sys.stderr)
        return 1
    print("public-guard: ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (RuntimeError, OSError, ValueError) as error:
        print(f"public-guard: cannot check, push refused ({error})", file=sys.stderr)
        sys.exit(1)
