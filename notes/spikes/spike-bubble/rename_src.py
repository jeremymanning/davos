"""Method C: rename a package inside its *source* tree before building.
usage: python rename_src.py SRC_DIR old=new [old=new ...] [--exclude dir ...]
Renames every directory named `old` and rewrites identifier-bounded `old` in text sources
(.py .pyx .pxd .pxi .pyi .c .h .cpp .hpp .src .in .build .txt(meson) .toml .cfg)."""
import os, re, sys
args = sys.argv[1:]
excl = []
if "--exclude" in args:
    i = args.index("--exclude"); excl = args[i + 1:]; args = args[:i]
src, *maps = args
mapping = dict(m.split("=") for m in maps)
rx = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, mapping)) + r")(?!\w)")
# C includes/paths also use "numpy/..." and "numpy." after '/' -> allow '/' before, not '.'
EXT = (".py", ".pyx", ".pxd", ".pxi", ".pyi", ".c", ".h", ".cpp", ".hpp", ".cxx", ".src", ".in", ".build",
       ".toml", ".cfg", ".txt", ".options", ".map", ".def", ".tmpl")
n = 0
for root, dirs, files in os.walk(src, topdown=True):
    dirs[:] = [d for d in dirs if os.path.relpath(os.path.join(root, d), src) not in excl and d != ".git"]
    for fn in files:
        if not (fn.endswith(EXT) or fn in ("meson.build", "meson_options.txt", "meson.options")):
            continue
        p = os.path.join(root, fn)
        t = open(p, encoding="utf-8", errors="surrogateescape").read()
        t2, k = rx.subn(lambda m: mapping[m.group(1)], t)
        if k:
            open(p, "w", encoding="utf-8", errors="surrogateescape").write(t2); n += k
# rename directories bottom-up
for root, dirs, files in os.walk(src, topdown=False):
    if any(os.path.relpath(root, src).startswith(e) for e in excl):
        continue
    for d in dirs:
        # only the top-level package dir and C header dirs ("include/numpy"); a subpackage such as
        # pandas/compat/numpy is addressed as pandas.compat.numpy, which is not renamed
        # (C source/header dirs such as include/numpy or src/vendored/numpy are renamed: their paths are)
        if d in mapping and (os.path.abspath(root) == os.path.abspath(src)
                             or not os.path.exists(os.path.join(root, d, "__init__.py"))):
            os.rename(os.path.join(root, d), os.path.join(root, mapping[d]))
print("substitutions", n)
