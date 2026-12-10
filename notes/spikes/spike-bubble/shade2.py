"""Produce a renamed ("shaded") copy of installed top-level packages.

usage: python shade.py SRC_DIR OUT_DIR old=new [old=new ...] [--copy pkg ...]

* every top-level package named in a mapping is copied to OUT_DIR/<new>
* packages listed after --copy are copied unchanged in name but still have
  their references rewritten (e.g. a pandas that must import the renamed numpy)
* .py files: identifier-bounded `old` (not preceded by '.' or a word char)
  -> `new`, in code AND strings (module paths, set_module('numpy'), ...)
* compiled files (.so/.dylib/.pyd): byte-level replacement of identifier-bounded
  `old` with `new`; REQUIRES len(new) == len(old); then ad-hoc codesign on macOS
* .dylibs/ .libs/ bundled shared libs are copied as-is (relative rpaths keep working)
"""
import os, re, shutil, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lzss_patch, elfpatch

SUBSCRIPT_KEY = re.compile(r"\[\s*(['\"])[\w.]+\1\s*\]")
FROM_IMPORT = re.compile(r"(^[ \t]*from[ \t]+)([\w.]+)([ \t]+import[ \t]+)(\([^)]*\)|[^\n]*)", re.M)

def keep_spans(txt, mapping):
    """Char spans of string constants that are exactly a bare mapped name used as a dict key or a
    subscript index (config["plotting"]["matplotlib"], {"numpy": cap}) -- data keys, not module
    references, so they are left alone. Subscripts of *.modules (sys.modules["numpy"]) are renamed.
    f-string pieces are skipped. Returns None when the file does not parse."""
    import ast
    try:
        tree = ast.parse(txt)
    except (SyntaxError, ValueError):
        return None
    lines = txt.splitlines(keepends=True)
    starts = [0]
    for l in lines:
        starts.append(starts[-1] + len(l))
    def off(lineno, col):  # col is a UTF-8 byte offset
        line = lines[lineno - 1]
        return starts[lineno - 1] + len(line.encode("utf-8")[:col].decode("utf-8", "ignore"))
    keep = []
    def bare(node):
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in mapping \
            and getattr(node, "end_lineno", None)
    def mark(node):
        keep.append((off(node.lineno, node.col_offset), off(node.end_lineno, node.end_col_offset)))
    sub_keys = set(); dict_keys = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and bare(node.slice) and \
                not (isinstance(node.value, ast.Attribute) and node.value.attr == "modules"):
            mark(node.slice); sub_keys.add(node.slice.value)
        elif isinstance(node, ast.Dict):
            dict_keys += [k for k in node.keys if k is not None and bare(k)]
    # a dict literal key is left alone only if the same key is also read by subscript in this file
    # (scipy: {"numpy": cap} ... capabilities['numpy']); otherwise it is renamed like other constants
    # (scipy.fft: {'scipy': backend} ... set_global_backend('scipy'))
    for k in dict_keys:
        if k.value in sub_keys:
            mark(k)
    return keep

def rewrite_py(txt, py_re, mapping):
    """Rename top-level package names. In `from X import a, b`, only X is renamed: a and b are
    attributes/submodules of X (e.g. scipy's array_api_compat has a SUBPACKAGE named `numpy`)."""
    count = 0
    keys = {}
    spans = keep_spans(txt, mapping)
    if spans is None:  # unparsable: fall back to "subscript keys are not module names"
        def protect(m):
            keys[len(keys)] = m.group(0); return "\x00K%d\x00" % (len(keys) - 1)
        txt = SUBSCRIPT_KEY.sub(protect, txt)
    else:
        parts = []; last = 0
        for a, b in sorted(spans):
            parts.append(txt[last:a]); keys[len(keys)] = txt[a:b]; parts.append("\x00K%d\x00" % (len(keys) - 1)); last = b
        parts.append(txt[last:]); txt = "".join(parts)
    def sub(t):
        nonlocal count
        r, n = py_re.subn(lambda m: mapping[m.group(1)], t); count += n; return r
    out = []; last = 0
    for m in FROM_IMPORT.finditer(txt):
        out.append(sub(txt[last:m.start()]))
        out.append(m.group(1) + sub(m.group(2)) + m.group(3) + m.group(4))
        last = m.end()
    out.append(sub(txt[last:]))
    res = "".join(out)
    if keys:
        res = re.sub("\x00K(\\d+)\x00", lambda m: keys[int(m.group(1))], res)
    return res, count

def main():
    args = sys.argv[1:]
    copy_only = []
    if "--copy" in args:
        i = args.index("--copy"); copy_only = args[i + 1:]; args = args[:i]
    attrs = {}
    if "--attr" in args:  # protocol attribute renames, e.g. __array_ufunc__=__arr_ufunc01__
        i = args.index("--attr"); attrs = dict(a.split("=") for a in args[i + 1:]); args = args[:i]
    src, out, *maps = args
    mapping = dict(m.split("=") for m in maps)
    attr_py = re.compile(r"(?<!\w)(" + "|".join(map(re.escape, attrs)) + r")(?!\w)") if attrs else None
    attr_bin = re.compile(rb"(?<![A-Za-z0-9])(" + b"|".join(re.escape(k.encode()) for k in attrs) + rb")(?![A-Za-z0-9_])") if attrs else None
    abmap = {k.encode(): v.encode() for k, v in attrs.items()}
    t0 = time.time()
    py_re = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, mapping)) + r")(?!\w)")
    # identifier-bounded name, OR Cython length-prefixed mangling (e.g. __pyx_t_5numpy_6random_...)
    bin_re = re.compile(rb"(?<![A-Za-z_])(" + b"|".join(re.escape(k.encode()) for k in mapping)
                        + rb")(?:(?![A-Za-z0-9_])|(?=_[0-9]))")
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    mangled_re = re.compile(rb"(?<=[0-9])(" + b"|".join(re.escape(k.encode()) for k in mapping) + rb")(?=_)")
    bin_re_loose = re.compile(rb"(?<![_.])(" + b"|".join(re.escape(k.encode()) for k in mapping)
                              + rb")(?:(?![a-z0-9_])|(?=_[0-9])|(?=[a-z]))")
    stats = dict(lzss_blobs=[], zlib_blobs=[], py_files=0, py_subs=0, bin_files=0, bin_subs=0, signed=0, skipped_len=[], elf={})
    os.makedirs(out, exist_ok=True)
    # identifiers that merely CONTAIN a mapped name (to_numpy, assert_numpy_array_equal, ...):
    # never rename inside them in separator-less Cython string tables
    ident_re = re.compile(r"\w+")
    for k in mapping:
        found = set()
        for top in list(mapping) + copy_only:
            for r, _, fs in os.walk(os.path.join(src, top)):
                for fn in fs:
                    if fn.endswith((".py", ".pyi", ".pyx", ".pxd")):
                        t = open(os.path.join(r, fn), encoding="utf-8", errors="ignore").read()
                        if k in t:
                            found.update(w for w in ident_re.findall(t) if k in w and not w.startswith(k))
        lzss_patch.PROTECT[k] = [w.encode() for w in sorted(found, key=len, reverse=True)]
    stats["protected_identifiers"] = sum(len(v) for v in lzss_patch.PROTECT.values())
    quals = set()
    for top in mapping:
        for r, ds, fs in os.walk(os.path.join(src, top)):
            rel = os.path.relpath(r, src).replace(os.sep, ".")
            for fn in fs:
                if fn.endswith((".py", ".so", ".pyd")):
                    mod = fn.split(".")[0]
                    q = rel if mod == "__init__" else rel + "." + mod
                    if "." in q:
                        quals.add(q)
    global QUALNAMES_RE
    QUALNAMES_RE = re.compile(rb"(?<!\.)(" + b"|".join(re.escape(k.encode()) for k in mapping) + rb")(\.(?:"
                              + b"|".join(re.escape(q.split(".", 1)[1].encode()) for q in sorted(quals, key=len, reverse=True))
                              + rb"))(?![A-Za-z0-9_.])")
    bmap0 = {k.encode(): v.encode() for k, v in mapping.items()}
    # inside separator-less tables the byte after a name belongs to the next string: no right guard
    # (alternatives are longest-first, so the longest real module name wins)
    qual_tab = re.compile(QUALNAMES_RE.pattern.replace(rb"(?![A-Za-z0-9_.])", b""))
    lzss_patch.EXTRA = lambda t: qual_tab.subn(lambda m: bmap0[m.group(1)] + m.group(2), t)
    jobs = [(old, new) for old, new in mapping.items()] + [(p, p) for p in copy_only]
    for old, new in jobs:
        s, d = os.path.join(src, old), os.path.join(out, new)
        if os.path.exists(d):
            shutil.rmtree(d)
        shutil.copytree(s, d, ignore=shutil.ignore_patterns(*(("__pycache__",) if os.environ.get("SHADE_KEEP_TESTS") else ("__pycache__", "tests"))), symlinks=True)
        for root, _, files in os.walk(d):
            for fn in files:
                p = os.path.join(root, fn)
                if fn.endswith(".py"):
                    txt = open(p, encoding="utf-8", errors="surrogateescape").read()
                    new_txt, n = rewrite_py(txt, py_re, mapping)
                    if attr_py:
                        new_txt, na = attr_py.subn(lambda m: attrs[m.group(1)], new_txt); n += na
                    if n:
                        open(p, "w", encoding="utf-8", errors="surrogateescape").write(new_txt)
                        stats["py_files"] += 1; stats["py_subs"] += n
                elif fn.endswith((".so", ".dylib", ".pyd")) or ".so." in fn:
                    data = open(p, "rb").read()
                    def rep(m):
                        k = m.group(1); v = bmap[k]
                        if len(v) != len(k):
                            stats["skipped_len"].append(p); return k
                        return v
                    blobs = []
                    if b"LZSS string data decompression failed" in data:  # Cython >= 3.1 compressed strings
                        lz_data, rep_l = lzss_patch.patch_exact(data, {**mapping, **attrs})
                        stats["lzss_blobs"].append((fn, [(r["U"], r["C"], r["subs"], r.get("how")) for r in rep_l]))
                        blobs = [(r["start"], r["start"] + r["C"]) for r in rep_l]
                        data_in = lz_data
                    elif b"String compression was configured" in data:  # Cython 3.2+ zlib/bz2 tables
                        data_in, rep_l = lzss_patch.patch_zlib(data, {**mapping, **attrs})
                        stats["zlib_blobs"].append((fn, [(r["U"], r["C"], r["subs"], r.get("how")) for r in rep_l]))
                        blobs = [(r["start"], r["start"] + r["C"]) for r in rep_l]
                    else:
                        data_in = data
                    if data_in[:4] == b"\x7fELF" and os.environ.get("SHADE_ELF", "refs") == "refs":
                        new_data, rep_e = elfpatch.patch(data_in, mapping, skip_ranges=blobs, report=stats["elf"])
                        if attr_bin:
                            new_data, n3 = attr_bin.subn(lambda m: m.group(0) if any(a <= m.start() < b for a, b in blobs) else abmap[m.group(1)], new_data)
                        if new_data != data:
                            open(p, "wb").write(new_data); stats["bin_files"] += 1
                        continue
                    prot = lzss_patch.protected_spans(data_in, mapping)
                    def rep2(m):
                        digit_before = m.start() > 0 and data_in[m.start() - 1:m.start()].isdigit()
                        if (m.start() in prot and not digit_before) or any(a <= m.start() < b for a, b in blobs):
                            return m.group(0)
                        return rep(m)
                    # Cython >= 3.1 concatenates its string table with NO separators
                    # ("...enablednumpy._core..."), so drop the left boundary there
                    rx = bin_re_loose if b"_cython_3_" in data_in and not re.search(rb"_cython_3_0_", data_in) else bin_re
                    new_data, n = rx.subn(rep2, data_in)
                    # exact dotted names of real modules of the renamed packages are unambiguous even
                    # when the byte before them is data rather than a NUL (sklearn _hashing_fast m_name)
                    new_data, nq = QUALNAMES_RE.subn(lambda m: bmap[m.group(1)] + m.group(2), new_data); n += nq
                    # Cython-mangled C type/function names: __pyx_t_5numpy_int32_t etc.
                    new_data, n2 = mangled_re.subn(rep2, new_data); n += n2
                    if attr_bin:
                        new_data, n3 = attr_bin.subn(lambda m: m.group(0) if any(a <= m.start() < b for a, b in blobs) else abmap[m.group(1)], new_data); n += n3
                    if n and new_data != data:
                        open(p, "wb").write(new_data)
                        stats["bin_files"] += 1; stats["bin_subs"] += n
                        if sys.platform == "darwin":
                            subprocess.run(["codesign", "-f", "-s", "-", p], check=True,
                                           capture_output=True)
                            stats["signed"] += 1
    stats["skipped_len"] = sorted(set(stats["skipped_len"]))
    stats["seconds"] = round(time.time() - t0, 2)
    print(stats)

if __name__ == "__main__":
    main()
