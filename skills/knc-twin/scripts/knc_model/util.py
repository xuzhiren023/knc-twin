"""Hashing, resource resolution, stable JSON."""
import datetime
import hashlib
import json
import ntpath
import os
import re
import unicodedata

from .errors import InvalidInput


def skill_root():
    """knc-twin/ directory, resolved from this file, never from the cwd."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resource_path(*parts):
    return os.path.join(skill_root(), *parts)


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_of_obj(obj):
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path, what="file"):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise InvalidInput("%s not found: %s" % (what, path))
    except json.JSONDecodeError as e:
        raise InvalidInput("%s is not valid JSON: %s (%s)" % (what, path, e))


def dump_json(obj, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")


def _utc():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def utc_now_iso():
    return _utc().isoformat() + "Z"


def utc_stamp():
    """The time as a file-name part: 20261222T150000Z."""
    return _utc().strftime("%Y%m%dT%H%M%SZ")


def parse_int(value, what):
    """Accept int, or a decimal/hex string. Reject floats."""
    if isinstance(value, bool):
        raise InvalidInput("%s: boolean is not an integer" % what)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip().replace("_", "")
        try:
            if s.lower().startswith(("0x", "-0x")):
                return int(s, 16)
            if s.lower().startswith(("0b", "-0b")):
                return int(s, 2)
            return int(s, 10)
        except ValueError:
            raise InvalidInput("%s: cannot parse integer %r" % (what, value))
    raise InvalidInput("%s: expected integer, got %r" % (what, value))


def mask64(x):
    return x & 0xFFFFFFFFFFFFFFFF


def mask32(x):
    return x & 0xFFFFFFFF


def to_signed(x, bits):
    x &= (1 << bits) - 1
    if x & (1 << (bits - 1)):
        return x - (1 << bits)
    return x


# ---- text, paths and program names that come from an input file --------------------------------

def plain_text(value, what, limit=500):
    """A name from an input file, as one line of visible text. It is copied into assembler, Markdown and
    terminal output, where a line break or an invisible character would let the file write lines of its own."""
    if not isinstance(value, str):
        raise InvalidInput("%s must be text, not %s" % (what, type(value).__name__))
    if len(value) > limit:
        raise InvalidInput("%s has %d characters; the limit is %d" % (what, len(value), limit))
    for ch in value:
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Cs"):
            raise InvalidInput("%s contains a line break or an invisible character (U+%04X)" % (what, ord(ch)))
    return value


def folder_name(value):
    """One folder name for `value`: never empty, never '.' or '..', never a path."""
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", value)
    return name if name.strip(".") else "_" + name.replace(".", "_")


def _share(path):
    path = path.replace("/", "\\")
    return ntpath.splitdrive(path)[0].lower() if path.startswith("\\\\") else ""


def refuse_other_computer(base_dir, path, what, windows=None):
    """Refuse a path in an input file that Windows would open over the network (\\\\host\\share\\..., and the
    device forms \\\\?\\ and \\\\.\\): opening it offers the user's login to that host. The share the input
    file itself lies on is allowed. A path the user gives on the command line is not checked here."""
    if not isinstance(path, str):
        raise InvalidInput("%s must be a path, not %s" % (what, type(path).__name__))
    windows = os.name == "nt" if windows is None else windows
    if windows and _share(path) and _share(path) != _share(base_dir):
        raise InvalidInput("%s names a file on another computer or a device (%s); copy the file here and name the copy" % (what, path))
    return path


def referenced_path(base_dir, path, what, windows=None):
    """The file an input file names: absolute, or relative to the folder of the input file."""
    refuse_other_computer(base_dir, path, what, windows)
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def find_program(name):
    """The full path of a program, or None. A bare name is looked up in the absolute folders of PATH only:
    Windows would also run a file of that name from the working folder."""
    names = [name]
    if os.name == "nt" and not os.path.splitext(name)[1]:
        names = [name + x for x in (".exe", ".cmd", ".bat")] + [name]
    if os.path.dirname(name):
        folders = [""]
    else:
        folders = [d for d in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(d)]
    for folder in folders:
        for n in names:
            path = os.path.abspath(os.path.join(folder, n))
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None
