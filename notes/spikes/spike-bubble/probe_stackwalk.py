"""Can a builtins.__import__ hook attribute a C-level import to the extension module being initialised,
by walking up to importlib's exec_module frame and reading its `module` local?"""
import sys, builtins, collections
sys.path.insert(0, sys.argv[1])
import numpy
orig = builtins.__import__
seen = collections.Counter()
def initialising():
    f = sys._getframe(2)
    while f:
        if f.f_code.co_name in ("exec_module", "_load_unlocked") and "module" in f.f_locals:
            return getattr(f.f_locals["module"], "__name__", None)
        f = f.f_back
    return None
def hook(name, g=None, l=None, fromlist=(), level=0):
    if name.split(".")[0] == "numpy" and (g or {}).get("__name__") == "importlib._bootstrap":
        seen[(name, initialising())] += 1
    return orig(name, g, l, fromlist, level)
builtins.__import__ = hook
import pandas
pandas.Timestamp("2020").to_numpy(); pandas.DataFrame({"a": [1.0]}).describe()
for k, v in seen.most_common(8): print(v, k)
print("distinct initialising modules:", len({k[1] for k in seen}), "unattributed:", sum(v for k, v in seen.items() if k[1] is None))
