"""Method A hypothesis check: when compiled modules import numpy, what can a Python-level hook see?
Hooks: builtins.__import__ (logs the globals' __name__ it is given) and a sys.meta_path finder
(sees only the name). numpy is imported first (so sys.modules hits bypass both hooks unless the C code
calls __import__), then pandas' Cython modules are imported and exercised."""
import sys, builtins, collections
sys.path.insert(0, sys.argv[1])
import numpy
calls = collections.Counter()
orig = builtins.__import__
def hook(name, globals=None, locals=None, fromlist=(), level=0):
    if name.split(".")[0] == "numpy":
        g = (globals or {}).get("__name__", "<no globals>")
        f = sys._getframe(1)
        calls[(name, g, f.f_globals.get("__name__"))] += 1
    return orig(name, globals, locals, fromlist, level)
builtins.__import__ = hook
class Finder:
    seen = collections.Counter()
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "numpy":
            self.seen[name] += 1
sys.meta_path.insert(0, Finder())
import pandas._libs.tslibs.timestamps as ts  # Cython module: cimport numpy -> type imports
import pandas
t = pandas.Timestamp("2020-01-01").to_numpy()
pandas.DataFrame({"a": [1, 2]}).describe()
try:
    numpy.ones(3) + numpy.ones(4)
except ValueError:
    pass
print("builtins.__import__ calls for numpy* (name, globals.__name__ passed, calling Python frame):")
for k, v in calls.most_common(25):
    print("  ", v, k)
print("meta_path find_spec for numpy*:", dict(Finder.seen))
