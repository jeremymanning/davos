"""Classify every occurrence of mapped package names in the plain (uncompressed) strings of
x86-64 ELF extension modules: who references the bytes, and would an in-place rename be safe."""
import os, re, sys, json, time, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from elfrefs import Elf
IDENT = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")

def scan(path, names):
    data = open(path, "rb").read()
    e = Elf(data)
    rx = re.compile(b"|".join(re.escape(n.encode()) for n in names))
    occ = []
    for m in rx.finditer(data):
        sec = e.section_of_off(m.start())
        if sec not in (".rodata", ".data.rel.ro", ".data"):  # loaded string data only
            continue
        occ.append((m.start(), m.group()))
    if not occ:
        return []
    refs = collections.defaultdict(list)
    for ro, tgt, kind, _ in e.relocs():
        refs[tgt].append(kind)
    # string starts: scan back to NUL
    starts = {}
    targets = set()
    for o, n in occ:
        s = o
        while s > 0 and data[s - 1] != 0:
            s -= 1
        end = data.index(b"\0", o)
        starts[o] = (s, end)
        for off in range(s, end + 1):
            targets.add(e.off2addr(off))
    cref = e.code_refs([t for t in targets if t is not None])
    out = []
    for o, n in occ:
        s, end = starts[o]
        a = e.off2addr(o)
        reflist = {}
        for off in range(s, end + 1):
            ad = e.off2addr(off)
            r = refs.get(ad, []) + [x[2] for x in cref.get(ad, [])]
            if r and off - o < len(n):  # refs past the name's end see unchanged bytes
                reflist[off - o] = r   # key: offset relative to name occurrence
        prev = data[o - 1] if o > 0 else 0
        nxt = data[o + len(n)]
        want_rename = {}
        for k in reflist:
            if k == 0:
                want_rename[k] = True
            elif k < 0:
                want_rename[k] = prev not in IDENT and prev != ord(".") and nxt not in IDENT
            else:
                want_rename[k] = False  # a suffix of the name (e.g. "py")
        if not reflist:
            cls = "unreferenced"
        elif all(want_rename.values()):
            cls = "safe_rename"
        elif not any(want_rename.values()):
            cls = "keep"
        else:
            cls = "CONFLICT"
        out.append(dict(name=n.decode(), off=o, cls=cls, s=data[s:end].decode("latin1")[:80],
                        refs={str(k): v for k, v in reflist.items()}, prev=chr(prev) if prev else "\\0"))
    return out

if __name__ == "__main__":
    root, names = sys.argv[1], sys.argv[2].split(",")
    t0 = time.time(); tot = collections.Counter(); conflicts = []; nfiles = 0
    for r, _, fs in os.walk(root):
        for fn in fs:
            if fn.endswith(".so") and "/tests/" not in r + "/":
                p = os.path.join(r, fn)
                with open(p, "rb") as f:
                    if f.read(4) != b"\x7fELF":
                        continue
                nfiles += 1
                for x in scan(p, names):
                    tot[x["cls"]] += 1
                    if x["cls"] == "CONFLICT":
                        conflicts.append((os.path.relpath(p, root), x))
    print("files", nfiles, "seconds", round(time.time() - t0, 1), dict(tot))
    for p, x in conflicts:
        print("CONFLICT", p, json.dumps(x))
