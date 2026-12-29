"""What takes up the space in a .hip file, node by node.

    import DW_HipSize
    report = DW_HipSize.read("C:/scenes/shot_v012.hiplc")   # any saved scene
    report = DW_HipSize.measure_open_scene()                # the scene open in Houdini
    for row in report.largest(20):
        print(row.own, row.path, row.note())

From a command line, with any Python 3 (no Houdini needed):

    python DW_HipSize.py shot_v012.hiplc              the 20 largest nodes
    python DW_HipSize.py --top 50 scenes/*.hip        more rows, many files
    python DW_HipSize.py --json "D:/jobs/**/*.hip*"   everything, as JSON

--json prints one list with an entry per file: its size, the bytes per kind
of data, and every node with its own and total bytes (Report.as_dict()). A
file that can't be read gets an entry with "error", and the exit code is 1.

A .hip file is an archive of named sections, written one after another:

    .start  .variables  .defotl ...          scene-wide settings and definitions
    obj/geo1.init                            one group of sections per node
    obj/geo1.def
    obj/geo1.parm
    obj/geo1/box1.init ...

So nothing has to be estimated: read() lists the sections and adds their bytes
to the node each belongs to. Every byte of the file is counted exactly once,
and the totals add up to the size of the file. It reads the file only; it does
not cook or change anything, and needs Houdini only for measure_open_scene().

The two archive layouts
-----------------------
Full commercial (.hip): a plain cpio archive. Each section header holds the
length of its data, so the reader steps from header to header.

Limited commercial and non-commercial (.hiplc, .hipnc): the same idea, but the
header is 34 bytes and the length is hidden: it is stored XORed with a number
worked out from the section's name. That number is the same in every file, so
for the scene-wide sections, whose names never change, it is known (_KEYS
below) and their length is read exactly. For a node's sections the reader
takes the section to end at the next header instead.

That alone would be wrong in one case, which every file contains: section
data can hold an archive of its own (.OPdummydefs always does), and its
headers look exactly like real ones. Three checks tell them apart:

1. Scene-wide sections are stepped over by their known length, so headers
   inside them are never looked at. This covers every nested archive Houdini
   itself is known to write.
2. The end-of-archive header is only real as the last thing in the file.
3. Any other section is only real if its name could be in a scene: it starts
   with one of Houdini's top-level networks (obj/, out/, stage/ ...) and has
   not been seen already. Headers of a nested archive carry names from
   somewhere else, fail this, and stay part of the section that holds them.

A header that passes all three inside a node's own data would still be taken
for real. That needs a whole scene's worth of sections stored inside a node,
under names the scene itself does not use; Report.nested_in_nodes counts the
look-alikes that were found inside nodes, so it would at least show.

Checks 2 and 3 were run alone against commercial files, where the true
lengths are known, and found exactly the same sections.
"""

import argparse
import collections
import glob
import json
import mmap
import os
import re
import sys
import time

__all__ = ["read", "measure_open_scene", "Report", "Row", "Section", "KIND_LABELS"]

SCENE_WIDE = "(scene-wide data)"

# What each kind of section holds, in the words an artist would use.
KIND_LABELS = {
    "init": "node type",
    "def": "flags, position, comment",
    "spareparmdef": "spare parameter interface",
    "parm": "parameter values",
    "chn": "animation channels",
    "data": "locked or cached data",
    "userdata": "user data",
    "inp": "subnet inputs",
    "order": "list of children",
    "net": "network settings",
    "datablocks": "data blocks",
    "expression.func": "expression functions",
    "contextoptions": "context options",
    # scene-wide
    ".defotl": "asset definitions saved in the scene",
    ".OPdummydefs": "parameter layouts kept for node types (fallback copies)",
    ".OPfallbacks": "asset fallback list",
    ".OPlibraries": "asset library list",
    ".OPpreferences": "asset preferences",
    ".application": "desktop and viewer state",
    ".variables": "scene variables",
    ".aliases": "aliases",
    ".start": "playback and frame range",
    ".takeconfig": "takes",
    ".hou.session": "hou.session Python code",
    ".scenefilevisualizers": "viewport visualizers",
    "(end of file)": "end marker",
}

# One line that explains a heavy node, by the kind that makes it heavy.
_NOTES = {
    "data": "locked node: its geometry is stored in the file",
    "spareparmdef": "large spare parameter interface",
    "parm": "large parameter values (stashed or painted data, long text, ramps)",
    "chn": "many keyframes",
    "userdata": "large user data",
    "datablocks": "large data blocks",
    ".defotl": "assets embedded in the scene",
    ".OPdummydefs": "one layout per node type used; grows with the variety of nodes",
}

Section = collections.namedtuple("Section", "name offset size exact")
Section.__doc__ = """One section of the file. size counts its header and data.
exact is False when the length was taken from where the next header begins."""


class Row(object):
    """A node (or a network, or the scene-wide data) in the report."""

    __slots__ = ("name", "path", "parent", "children", "own", "total", "kinds", "sections")

    def __init__(self, name, path, parent):
        self.name, self.path, self.parent = name, path, parent
        self.children = {}        # name -> Row
        self.own = 0              # bytes of this node's own sections
        self.total = 0            # own, plus everything inside it
        self.kinds = {}           # kind -> bytes, own sections only
        self.sections = 0

    def is_node(self):
        return self.path.startswith("/") and self.path != "/"

    def largest_kind(self):
        return max(self.kinds, key=self.kinds.get) if self.kinds else ""

    def note(self):
        """Why this row is large, or "" when nothing stands out."""
        kind = self.largest_kind()
        if not kind or self.kinds[kind] < 0.5 * self.own or self.kinds[kind] < 4096:
            return ""
        return _NOTES.get(kind, "")

    def sorted_children(self):
        return sorted(self.children.values(), key=lambda row: -row.total)


class Report(object):
    """The result of read(). root.total is the size of the file."""

    def __init__(self, path, size, layout, sections, seconds):
        self.path, self.size, self.layout = path, size, layout
        self.sections, self.seconds = sections, seconds
        self.estimated = sum(s.size for s in sections if not s.exact)
        self.nested = 0           # look-alike headers left inside their section
        self.nested_in_nodes = 0  # ...of which inside a node's own data
        self.temporary = False    # measured from a temporary copy of the open scene
        self.root = Row("/", "/", None)
        self.rows = {"/": self.root}
        for section in sections:
            self._add(section)
        self._total(self.root)

    def _row(self, path):
        row = self.rows.get(path)
        if row is None:
            parent_path, _, name = path.rpartition("/")
            parent = self._row(parent_path or "/")
            row = self.rows[path] = parent.children[name] = Row(name, path, parent)
        return row

    def _add(self, section):
        node, kind = split_name(section.name)
        if node:
            row = self._row("/" + node)
        else:
            # Scene-wide data: one row per section, under one heading.
            top = self.rows.get(SCENE_WIDE)
            if top is None:
                top = self.rows[SCENE_WIDE] = self.root.children[SCENE_WIDE] = Row(SCENE_WIDE, SCENE_WIDE, self.root)
            path = SCENE_WIDE + "/" + kind
            row = self.rows.get(path)
            if row is None:
                row = self.rows[path] = top.children[kind] = Row(kind, path, top)
        row.own += section.size
        row.sections += 1
        row.kinds[kind] = row.kinds.get(kind, 0) + section.size

    def _total(self, row):
        row.total = row.own + sum(self._total(child) for child in row.children.values())
        return row.total

    def largest(self, count=None, nodes_only=False):
        """Rows by their own size, largest first."""
        rows = [r for r in self.rows.values() if r.own and (r.is_node() or not nodes_only)]
        rows.sort(key=lambda row: -row.own)
        return rows[:count]

    def by_kind(self):
        """Bytes per kind of section over the whole file, largest first."""
        totals = collections.Counter()
        for row in self.rows.values():
            totals.update(row.kinds)
        return totals.most_common()

    def as_dict(self, top=None):
        """The report as plain lists and dictionaries, ready for json.dumps.
        "nodes" holds every row but the root, largest own size first: nodes,
        the networks above them, and the scene-wide sections (their paths
        start with "(scene-wide data)"). top keeps only that many."""
        rows = [row for row in self.rows.values() if row.parent is not None]
        rows.sort(key=lambda row: (-row.own, row.path))
        return {
            "path": self.path,
            "size": self.size,
            "layout": self.layout,
            "sections": len(self.sections),
            "lookalikes_in_nodes": self.nested_in_nodes,
            "from_temporary_copy": self.temporary,
            "kinds": dict(self.by_kind()),
            "nodes": [{"path": row.path, "own": row.own, "total": row.total, "is_node": row.is_node(),
                       "kinds": dict(row.kinds), "note": row.note()} for row in rows[:top]],
        }


def split_name(name):
    """'obj/geo1/box1.parm' -> ('obj/geo1/box1', 'parm'). Scene-wide sections
    ('.start', the end marker) give ('', name)."""
    if name.startswith(".") or name in _END_NAMES:
        return "", ("(end of file)" if name in _END_NAMES else name)
    node, _, kind = name.rpartition(".")
    if not node or node == "expression":          # expression.func: the scene's expression functions
        return "", name
    return node, kind


def format_bytes(count):
    if count < 1024:
        return "%d B" % count
    for unit in ("KB", "MB", "GB"):
        count /= 1024.0
        if count < 1024 or unit == "GB":
            return ("%.1f %s" if count < 100 else "%.0f %s") % (count, unit)


# --------------------------------------------------------------------------
# Reading the archive
# --------------------------------------------------------------------------

_END_NAMES = ("TRAILER!!!", "LIMITED_COMMERCIAL_FILE!!!", "NON_COMMERCIAL_FILE!!!")

# Commercial: "070707", then 70 octal digits (the last 17 are the name length
# and the data length), then the name and a NUL.
_CPIO = re.compile(rb"070707[0-7]{53}([0-7]{6})([0-7]{11})")

# Limited commercial / non-commercial: 6 bytes of magic, 28 hex digits, the
# name, a NUL. Digits 6-9 are the name length XOR _NAME_KEY, digits 20-27 the
# data length XOR a number that depends on the name.
_MASKED_MAGIC = (b"HouLC\x1a", b"HouNC\x1a")
_NAME_KEY = 0x0BAD

# name -> the number its data length is XORed with. Worked out from many
# files: a section's length is the distance to one of the headers after it,
# so each file gives a few candidate numbers, and the one that every file
# agrees on is the number.
_KEYS = {
    ".start": 0x9a7e59cc,
    ".variables": 0x43eeb871,
    ".aliases": 0xdba55793,
    ".hou.session": 0xe36d4a3d,
    ".OPlibraries": 0x8029b1f6,
    ".OPpreferences": 0x6c0e60b2,
    ".application": 0xbabaa2e4,
    ".styles": 0x6cd4f6d7,
    ".contextoptions": 0x35048209,
    ".scenefilevisualizers": 0x50fced75,
    ".OPdummydefs": 0x8cfaa47f,
    ".OPfallbacks": 0x757665be,
    ".defotl": 0xd0386de0,
}

_Header = collections.namedtuple("_Header", "start end name size")   # size None = unknown


def _headers(data):
    """Every header-shaped thing in the file, in order, real or nested."""
    magic = bytes(data[:6])
    found = []
    if magic == b"070707":
        layout = "commercial"
        for match in _CPIO.finditer(data):
            name_end = match.end() + int(match.group(1), 8)
            name = bytes(data[match.end():name_end - 1])
            if b"\0" in name or data[name_end - 1:name_end] != b"\0":
                continue
            found.append(_Header(match.start(), name_end, name.decode("utf-8", "replace"), int(match.group(2), 8)))
    elif magic in _MASKED_MAGIC:
        layout = "limited commercial" if magic == _MASKED_MAGIC[0] else "non-commercial"
        keys = _KEYS if magic == _MASKED_MAGIC[0] else {}
        pattern = re.compile(re.escape(magic) + rb"[0-9a-f]{6}([0-9a-f]{4})[0-9a-f]{10}([0-9a-f]{8})([^\0]{1,4096})\0")
        for match in pattern.finditer(data):
            name = match.group(3)
            if int(match.group(1), 16) ^ _NAME_KEY != len(name) + 1:
                continue                       # the stored name length disagrees: not a header
            name = name.decode("utf-8", "replace")
            key = keys.get(name)
            found.append(_Header(match.start(), match.end(), name,
                                 None if key is None else int(match.group(2), 16) ^ key))
    else:
        raise ValueError("Not a Houdini scene file: it starts with %r" % magic)
    if not found or found[0].start != 0:
        raise ValueError("Could not read the first section of the file")
    return layout, found


# Houdini's top-level networks. "expression" is not one, but the scene's
# expression functions are saved as expression.func.
_TOP_LEVEL = frozenset(("obj", "out", "ch", "shop", "img", "vex", "mat", "stage", "tasks", "part", "expression"))


def _plausible(name, seen):
    """Check 3 of the module notes."""
    if name in seen:
        return False                                      # every section exists once
    if name.startswith("."):
        return True
    node, _, kind = name.rpartition(".")
    return bool(kind) and node.partition("/")[0] in _TOP_LEVEL


def _sections(headers, length, use_lengths=True):
    """Pick the real headers out of `headers`. Returns the sections and the
    names of the sections that hold look-alike headers."""
    starts = {header.start: index for index, header in enumerate(headers)}
    starts[length] = len(headers)
    seen, sections, holders, index = set(), [], [], 0
    while index < len(headers):
        header = headers[index]
        seen.add(header.name)
        following = None
        if use_lengths and header.size is not None:
            following = starts.get(header.end + header.size)     # exact, if it lands on a header
        exact = following is not None
        if not exact:
            following = index + 1
            while following < len(headers):
                candidate = headers[following]
                if candidate.name in _END_NAMES:
                    if candidate.end == length:
                        break                                    # the real end of the file
                elif _plausible(candidate.name, seen):
                    break
                following += 1
        holders.extend([header.name] * (following - index - 1))
        end = headers[following].start if following < len(headers) else length
        sections.append(Section(header.name, header.start, end - header.start, exact))
        index = following
    return sections, holders


def read(path):
    """Read a saved .hip / .hiplc / .hipnc file and return a Report."""
    started = time.time()
    size = os.path.getsize(path)
    with open(path, "rb") as handle:
        if size == 0:
            raise ValueError("The file is empty")
        data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            layout, headers = _headers(data)
        finally:
            data.close()
    sections, holders = _sections(headers, size)
    report = Report(path.replace("\\", "/"), size, layout, sections, time.time() - started)
    report.nested = len(holders)
    report.nested_in_nodes = sum(1 for name in holders if split_name(name)[0])
    if report.root.total != size:
        raise AssertionError("Counted %d bytes in a file of %d" % (report.root.total, size))
    return report


# --------------------------------------------------------------------------
# The scene that is open in Houdini
# --------------------------------------------------------------------------

def save_temporary_copy():
    """Save the open scene, unsaved changes included, to a temporary file and
    return its path. The open scene keeps its name and its unsaved state."""
    import hou
    import tempfile
    extension = os.path.splitext(hou.hipFile.basename())[1] or ".hip"
    handle, target = tempfile.mkstemp(prefix="DW_HipSize_", suffix=extension)
    os.close(handle)
    target = target.replace("\\", "/")
    quote = '"' if "'" in target else "'"          # single quotes stop hscript expanding $
    # `mwrite -n` writes a copy without renaming the scene or clearing its unsaved state.
    _, errors = hou.hscript("mwrite -n %s%s%s" % (quote, target, quote))
    if errors.strip() or not os.path.getsize(target):
        os.remove(target)
        raise RuntimeError(errors.strip() or "Houdini did not write the temporary copy")
    return target


def measure_open_scene(current_state=None):
    """Report on the scene open in Houdini.

    current_state=False reads the scene's file as it is on disk.
    current_state=True saves a temporary copy first, so unsaved changes count.
    None (the default) picks: the file on disk when the scene has no unsaved
    changes, otherwise a temporary copy.
    """
    import hou
    path = hou.hipFile.path()
    on_disk = os.path.isfile(path)
    if current_state is None:
        current_state = hou.hipFile.hasUnsavedChanges() or not on_disk
    if not current_state:
        if not on_disk:
            raise ValueError("This scene has never been saved")
        return read(path)
    copy = save_temporary_copy()
    try:
        report = read(copy)
    finally:
        os.remove(copy)
    report.path, report.temporary = path, True
    return report


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def _files(patterns):
    """The files the arguments name. A shell on Windows does not expand
    wildcards, so that is done here; ** matches any depth of folders."""
    found = []
    for pattern in patterns:
        matches = sorted(glob.glob(pattern, recursive=True)) if glob.has_magic(pattern) else [pattern]
        found += [path for path in matches if path not in found]
    return found


def main(arguments=None):
    parser = argparse.ArgumentParser(
        prog="DW_HipSize.py", description="Show which nodes take up the space in Houdini scene files.")
    parser.add_argument("files", nargs="+", help="scene files; wildcards are allowed, ** for any depth of folders")
    parser.add_argument("--top", type=int, default=None, metavar="N",
                        help="how many rows to give per file (default: 20, or all of them with --json)")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    options = parser.parse_args(arguments)
    if options.top is not None and options.top < 0:
        parser.error("--top can't be negative")

    files = _files(options.files)
    results, failed = [], 0
    for path in files:
        try:
            report = read(path)
        except (ValueError, OSError) as error:
            failed += 1
            results.append({"path": path.replace("\\", "/"), "error": str(error)})
            if not options.json:
                print("%s\n    could not be read: %s\n" % (path, error))
            continue
        if options.json:
            results.append(report.as_dict(options.top))
            continue
        print("%s\n    %s (%s bytes), %s sections, %s file" % (
            report.path, format_bytes(report.size), "{:,}".format(report.size),
            "{:,}".format(len(report.sections)), report.layout))
        if report.nested_in_nodes:
            print("    %d nodes hold data that looks like another scene file; the split around them may be off"
                  % report.nested_in_nodes)
        for row in report.largest(20 if options.top is None else options.top):
            print("    %10s  %5.1f%%  %s%s" % (format_bytes(row.own), 100.0 * row.own / report.size, row.path,
                                              "   (%s)" % row.note() if row.note() else ""))
        print("")
    if options.json:
        json.dump(results, sys.stdout, indent=1)
        sys.stdout.write("\n")
    if not files:
        print("No files match.", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
