"""Scenarios for two shaded numpys (npv01 = 1.26.4, npv02 = 2.x) in ONE process.
usage: python scen_numpy.py SHADED_ROOT SCENARIO   (run_all.py runs each in a subprocess)
SHADED_ROOT contains a/npv01 and b/npv02 (separate dirs, both put on sys.path)."""
import os, sys, pickle, io, warnings
root = sys.argv[1]
sys.path[:0] = [os.path.join(root, "a"), os.path.join(root, "b")]
for extra in sys.argv[3:]:
    sys.path.insert(0, extra)

def both():
    import npv01, npv02
    return npv01, npv02

def s_import():
    n1, n2 = both()
    print(n1.__version__, n1.__file__); print(n2.__version__, n2.__file__)
    assert n1.__version__.startswith("1.26") and n2.__version__.startswith("2.")
    assert not any(k == "numpy" or k.startswith("numpy.") for k in sys.modules), "real numpy got imported"
    print("numpy-named modules in sys.modules:", [k for k in sys.modules if k.split('.')[0] == 'numpy'])

def s_basic():
    n1, n2 = both()
    x = n1.arange(5).sum(); y = n2.linspace(0, 1, 5)
    print(x, y, type(x), type(y))
    assert x == 10 and abs(y[-1] - 1) < 1e-12
    a = n1.arange(12.).reshape(3, 4); b = n2.arange(12.).reshape(3, 4)
    print(repr(a.T @ a)[:60], repr(b.T @ b)[:60])
    print(type(a).__module__, type(b).__module__, type(a.sum()).__module__)
    print(n1.sin(a).mean(), n2.sin(b).mean(), n1.add.reduce(a, axis=0), n2.add.reduce(b, axis=0))
    s1 = n1.array(["a", "bb"]); s2 = n2.array(["a", "bb"])
    print(n1.char.upper(s1), n2.strings.upper(s2))
    d1 = n1.array(["2020-01-01"], dtype="datetime64[D]") + 1; d2 = n2.array(["2020-01-01"], dtype="datetime64[D]") + 1
    print(d1, d2)
    print(n1.ma.masked_array([1, 2], mask=[0, 1]).sum(), n2.ma.masked_array([1, 2], mask=[0, 1]).sum())

def s_random_linalg_fft():
    n1, n2 = both()
    r1 = n1.random.default_rng(0).normal(size=(50, 50)); r2 = n2.random.default_rng(0).normal(size=(50, 50))
    print("rng equal across versions:", bool((r1 == n1.asarray(r2)).all()) if False else float(abs(r1.sum() - float(r2.sum()))))
    print(n1.random.RandomState(1).rand(2), n2.random.RandomState(1).rand(2))
    i1 = n1.linalg.inv(r1); i2 = n2.linalg.inv(r2)
    print("inv err", float(abs(i1 @ r1 - n1.eye(50)).max()), float(abs(i2 @ r2 - n2.eye(50)).max()))
    print("svd", n1.linalg.svd(r1)[1][:3], n2.linalg.svd(r2)[1][:3])
    print("eig", n1.linalg.eigvalsh(r1 @ r1.T)[-1], n2.linalg.eigvalsh(r2 @ r2.T)[-1])
    big1 = n1.ones((400, 400)); big2 = n2.ones((400, 400))
    print("matmul", (big1 @ big1)[0, 0], (big2 @ big2)[0, 0])
    print("fft", n1.fft.fft(n1.arange(4.)), n2.fft.fft(n2.arange(4.)))
    print(n1.show_config.__module__, n2.show_config.__module__)

def s_asarray():
    n1, n2 = both()
    a1 = n1.arange(6.).reshape(2, 3)
    b = n2.asarray(a1)
    print(type(b), b.dtype, "zero-copy:", b.__array_interface__["data"][0] == a1.__array_interface__["data"][0])
    b[0, 0] = 99; print("write visible in a1:", a1[0, 0])
    a2 = n1.asarray(n2.arange(3))
    print(type(a2), a2)
    print("memoryview path:", n2.asarray(memoryview(a1)).sum())
    print("float/int scalars:", n2.float64(n1.float64(1.5)), n1.int64(n2.int64(3)))
    print("structured:", n2.asarray(n1.zeros(2, dtype=[("x", "f8"), ("y", "i4")])).dtype)
    print("object dtype:", n2.asarray(n1.array([1, "a"], dtype=object)))

def s_ufunc_cross():
    n1, n2 = both()
    a1 = n1.arange(5.)
    sys.stdout.flush()
    print("np2.add(arr1, arr1) ->", repr(n2.add(a1, a1)))

def s_ufunc_cross_rev():
    n1, n2 = both()
    a2 = n2.arange(5.)
    sys.stdout.flush()
    print("np1.add(arr2, arr2) ->", repr(n1.add(a2, a2)))

def s_binop_cross():
    n1, n2 = both()
    try:
        print(n1.arange(3.) + n2.arange(3.))
    except Exception as e:
        print("arr1+arr2:", type(e).__name__, e)
    try:
        print(n2.sum(n1.arange(3.)))
    except Exception as e:
        print("np2.sum(arr1):", type(e).__name__, e)
    try:
        print("np2.mean(list of arr1):", n2.mean([n1.arange(3.)]))
    except Exception as e:
        print("np2.mean(list):", type(e).__name__, e)
    try:
        print("np2.concatenate([arr1, arr2]):", n2.concatenate([n1.arange(2.), n2.arange(2.)]))
    except Exception as e:
        print("concat:", type(e).__name__, e)

def s_isinstance():
    n1, n2 = both()
    a1 = n1.zeros(2); a2 = n2.zeros(2)
    print("isinstance(a1, n2.ndarray)", isinstance(a1, n2.ndarray), "isinstance(a1, n1.ndarray)", isinstance(a1, n1.ndarray))
    print("repr types:", type(a1), type(a2), n1.float64, n2.float64)
    print("dtype eq:", a1.dtype == a2.dtype)
    for f in (lambda: n2.dtype(a1.dtype), lambda: n2.dtype(a1.dtype.str), lambda: n2.zeros(2, dtype=a1.dtype)):
        try: print("  ok", f())
        except Exception as e: print("  ", type(e).__name__, e)

def s_pickle():
    n1, n2 = both()
    a1 = n1.arange(4.); a2 = n2.arange(4.)
    p1 = pickle.dumps(a1); p2 = pickle.dumps(a2)
    print("p1 refs:", [m for m in (b"npv01", b"numpy") if m in p1], "p2 refs:", [m for m in (b"npv02", b"numpy") if m in p2])
    print("roundtrip", type(pickle.loads(p1)), pickle.loads(p1), type(pickle.loads(p2)), pickle.loads(p2))
    for obj in (n1.float64(2.5), n2.float64(2.5), n1.dtype("f4"), n2.dtype("f4"), n1.random.default_rng(1), n2.random.default_rng(1), n1.ma.masked_array([1, 2], mask=[0, 1])):
        print(type(obj).__name__, "->", repr(pickle.loads(pickle.dumps(obj)))[:60])
    open(os.path.join(os.environ.get("OUT", "."), "p1.pkl"), "wb").write(p1)
    open(os.path.join(os.environ.get("OUT", "."), "p2.pkl"), "wb").write(p2)
    # load a pickle written by npv01 into npv02 by remapping module names
    class Remap(pickle.Unpickler):
        def find_class(self, mod, name):
            if mod.split(".")[0] == "npv01":
                mod = "npv02" + mod[5:]
                mod = mod.replace("npv02.core", "npv02._core")
            return super().find_class(mod, name)
    print("npv01 pickle -> npv02:", repr(Remap(io.BytesIO(p1)).load()))

def s_pickle_canonical():
    """dump with module names mapped back to 'numpy' so a plain numpy can load it."""
    n1, n2 = both()
    class Canon(pickle.Pickler):
        def reducer_override(self, obj):
            return NotImplemented
    # approach: pickle normally, then rewrite the module strings in the stream (protocol 0/2 text-safe)
    data = pickle.dumps(n1.arange(4.), protocol=0)
    canon = data.replace(b"npv01", b"numpy")
    open(os.path.join(os.environ.get("OUT", "."), "p1_canon.pkl"), "wb").write(canon)
    print("canonical pickle written; contains numpy:", b"numpy" in canon)

def s_load_in_real_numpy():
    """run with real numpy 2 on path: load the pickles written by shaded copies."""
    import numpy as np
    out = os.environ.get("OUT", ".")
    print("real numpy", np.__version__)
    print("canon npv01 pickle ->", repr(pickle.loads(open(os.path.join(out, "p1_canon.pkl"), "rb").read())))
    try:
        pickle.loads(open(os.path.join(out, "p2.pkl"), "rb").read())
    except Exception as e:
        print("raw npv02 pickle in plain numpy:", type(e).__name__, e)
    import importlib
    class Remap(pickle.Unpickler):
        def find_class(self, mod, name):
            if mod.split(".")[0] in ("npv01", "npv02"):
                mod = "numpy" + mod[5:]
            return super().find_class(mod, name)
    print("remapped npv02 pickle ->", repr(Remap(open(os.path.join(out, "p2.pkl"), "rb")).load()))

def s_threads_gc():
    n1, n2 = both()
    import threading, gc
    res = []
    def w(n):
        for _ in range(20):
            m = n.random.default_rng().normal(size=(200, 200)); res.append(float((m @ m).trace()))
    ts = [threading.Thread(target=w, args=(n,)) for n in (n1, n2, n1, n2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    gc.collect(); print("threads ok", len(res))

def s_with_real_numpy():
    """shaded copies alongside an unrenamed numpy (third copy)."""
    n1, n2 = both()
    import numpy as np
    print(np.__version__, n1.__version__, n2.__version__, np.arange(3).sum() + n1.arange(3).sum() + n2.arange(3).sum())

if __name__ == "__main__":
    warnings.simplefilter("default")
    globals()["s_" + sys.argv[2]]()
    print("SCENARIO_OK")
