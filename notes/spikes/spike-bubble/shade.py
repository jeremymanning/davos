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
import lzss_patch

FROM_IMPORT = re.compile(r"(^[ \t]*from[ \t]+)([\w.]+)([ \t]+import[ \t]+)(\([^)]*\)|[^\n]*)", re.M)

def rewrite_py(txt, py_re, mapping):
    """Rename top-level package names. In `from X import a, b`, only X is renamed: a and b are
    attributes/submodules of X (e.g. scipy's array_api_compat has a SUBPACKAGE named `numpy`)."""
    count = 0
    def sub(t):
        nonlocal count
        r, n = py_re.subn(lambda m: mapping[m.group(1)], t); count += n; return r
    out = []; last = 0
    for m in FROM_IMPORT.finditer(txt):
        out.append(sub(txt[last:m.start()]))
        out.append(m.group(1) + sub(m.group(2)) + m.group(3) + m.group(4))
        last = m.end()
    out.append(sub(txt[last:]))
    return "".join(out), count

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
    stats = dict(lzss_blobs=[], zlib_blobs=[], py_files=0, py_subs=0, bin_files=0, bin_subs=0, signed=0, skipped_len=[])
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
    jobs = [(old, new) for old, new in mapping.items()] + [(p, p) for p in copy_only]
    for old, new in jobs:
        s, d = os.path.join(src, old), os.path.join(out, new)
        if os.path.exists(d):
            shutil.rmtree(d)
        shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "tests"), symlinks=True)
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
