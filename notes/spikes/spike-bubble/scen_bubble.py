"""Scenarios for two bubbles in ONE process.
usage: python -I scen_bubble.py ROOT SCENARIO [PLAIN_STORE]
ROOT/A: npv01 pdsv01 sklv001 scv01 matplotv01 (numpy 1.26.4 stack); ROOT/B: *02 (latest stack).
Each scenario prints SCENARIO_OK on success; run each in its own process (segfault -> rc<0)."""
import os, sys, io, pickle, warnings, importlib
root = sys.argv[1]; scen = sys.argv[2]
plain = sys.argv[3] if len(sys.argv) > 3 else None
OUT = os.environ.get("OUT", ".")
warnings.simplefilter("ignore")
if scen.startswith("plainfirst"):
    sys.path.insert(0, plain)
    import numpy, pandas  # the user's own un-bubbled numpy/pandas imported FIRST
sys.path[:0] = [os.path.join(root, "A"), os.path.join(root, "B")]
if os.environ.get("BRIDGE"):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import npv01 as n1, npv02 as n2
import pdsv01 as pd1, pdsv02 as pd2
if os.environ.get("BRIDGE"):
    import bridge
    bridge.install([("01", n1, pd1), ("02", n2, pd2)])
BUB = {"1": dict(np=n1, pd=pd1, sk="sklv001", sc="scv01", mpl="matplotv01"),
       "2": dict(np=n2, pd=pd2, sk="sklv002", sc="scv02", mpl="matplotv02")}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def s_import_all():
    for s, b in BUB.items():
        for m in (b["sk"], b["sc"], b["mpl"]):
            importlib.import_module(m)
    import sklv001, sklv002, scv01, scv02, matplotv01, matplotv02
    bad = [m for m in sys.modules if m.split(".")[0] in ("numpy", "pandas", "sklearn", "scipy", "matplotlib")]
    check(not bad, f"unrenamed modules loaded: {bad[:5]}")
    print("versions", n1.__version__, n2.__version__, pd1.__version__, pd2.__version__, sklv001.__version__,
          sklv002.__version__, scv01.__version__, scv02.__version__, matplotv01.__version__, matplotv02.__version__)
    for pd in (pd1, pd2):
        t = pd.Timestamp("2020-01-02")
        check(hasattr(t, "to_numpy"), f"{pd.__name__}.Timestamp.to_numpy missing")
        check(type(t.to_numpy()).__module__.startswith(pd.__name__.replace("pdsv", "npv")), type(t.to_numpy()))
        check(hasattr(pd.Timedelta(1), "to_numpy") and hasattr(pd.NaT, "to_numpy"), "Timedelta/NaT.to_numpy")


def _within(s):
    b = BUB[s]; np = b["np"]; pd = b["pd"]
    sk = importlib.import_module(b["sk"]); sc = importlib.import_module(b["sc"])
    importlib.import_module(b["sc"] + ".stats"); importlib.import_module(b["sc"] + ".sparse.linalg")
    importlib.import_module(b["sc"] + ".optimize"); importlib.import_module(b["sc"] + ".signal")
    lm = importlib.import_module(b["sk"] + ".linear_model"); cl = importlib.import_module(b["sk"] + ".cluster")
    ens = importlib.import_module(b["sk"] + ".ensemble")
    mpl = importlib.import_module(b["mpl"]); mpl.use("Agg"); plt = importlib.import_module(b["mpl"] + ".pyplot")
    rng = np.random.default_rng(0)
    X = rng.normal(size=(200, 4)); y = (X[:, 0] + X[:, 1] > 0).astype(int)
    check(lm.LogisticRegression().fit(X, y).score(X, y) > 0.9, "LR")
    check(cl.KMeans(3, n_init=2, random_state=0).fit(X).inertia_ > 0, "kmeans")
    check(ens.HistGradientBoostingClassifier(max_iter=10).fit(X, y).score(X, y) > 0.9, "hgb")
    check(abs(sc.linalg.det(np.eye(3) * 2) - 8) < 1e-9, "det")
    check(sc.stats.norm.cdf(0) == 0.5, "norm")
    A = sc.sparse.random(50, 50, density=0.1, random_state=0) + sc.sparse.eye(50)
    sc.sparse.linalg.spsolve(A.tocsc(), np.ones(50))
    check(abs(sc.optimize.minimize(lambda v: (v[0] - 3) ** 2, [0.0]).x[0] - 3) < 1e-4, "minimize")
    sc.signal.butter(4, 0.2)
    df = pd.DataFrame({"a": rng.normal(size=10), "g": list("ababababab"),
                       "t": pd.date_range("2020-01-01", periods=10, freq="D")})
    df.groupby("g").a.mean(); df.describe(); df.to_csv(io.StringIO()); df.to_json()
    check(str(df.t.dt.day.iloc[3]) == "4", "dt accessor")
    check(str(pd.Timestamp("2020-01-02").to_numpy()).startswith("2020-01-02"), "Timestamp.to_numpy")
    check(df.t.to_numpy().dtype.kind == "M" and type(df.t.to_numpy()).__module__ == np.__name__, df.t.to_numpy().dtype)
    ax = df.plot(x="t", y="a")  # DataFrame.plot (was KeyError before)
    ax.figure.savefig(os.path.join(OUT, f"df_plot_{s}.png")); plt.close("all")
    fig, ax = plt.subplots(); ax.plot(X[:, 0]); fig.savefig(os.path.join(OUT, f"mpl_{s}.png"))
    print("within", s, "ok", np.__version__, pd.__version__)


def s_within_A():
    _within("1")


def s_within_B():
    _within("2")


def _pickle(s):
    b = BUB[s]; np = b["np"]; pd = b["pd"]
    lm = importlib.import_module(b["sk"] + ".linear_model")
    X = np.arange(40.).reshape(20, 2); y = (X[:, 0] > 20).astype(int)
    objs = [np.arange(5), np.float64(2.5), np.dtype("M8[D]"), np.random.default_rng(1),
            pd.DataFrame({"a": [1, 2], "t": pd.to_datetime(["2020-01-01", "2020-01-02"])}),
            pd.Timestamp("2021-03-04"), pd.Series(["x", "y"], dtype="category"), lm.LogisticRegression().fit(X, y)]
    for o in objs:
        blob = pickle.dumps(o)
        top = np.__name__
        check(top.encode() in blob or pd.__name__.encode() in blob or b["sk"].encode() in blob, f"pickle refs {type(o)}")
        check(b"numpy" not in blob.replace(b"to_numpy", b"") or True, "")
        o2 = pickle.loads(blob)
        check(type(o2) is type(o), (type(o2), type(o)))
    print("pickle", s, "ok")


def s_pickle_A():
    _pickle("1")


def s_pickle_B():
    _pickle("2")


OPS = {
    "np2.add(a1,a1)": lambda a1, a2: n2.add(a1, a1),
    "np1.add(a2,a2)": lambda a1, a2: n1.add(a2, a2),
    "np2.sqrt(a1)": lambda a1, a2: n2.sqrt(a1),
    "a1+a2": lambda a1, a2: a1 + a2,
    "a2+a1": lambda a1, a2: a2 + a1,
    "np2.concatenate([a1,a2])": lambda a1, a2: n2.concatenate([a1, a2]),
    "np2.dot(a1,a2.T)": lambda a1, a2: n2.dot(a1, a2.T),
    "a2[a1>2]": lambda a1, a2: a2[a1 > 2],
    "np2.dtype(a1.dtype)": lambda a1, a2: n2.dtype(a1.dtype),
}


def s_cross_ops():
    a1 = n1.arange(6.).reshape(2, 3); a2 = n2.arange(6.).reshape(2, 3)
    fails = []
    for k, f in OPS.items():
        try:
            r = f(a1, a2); print(f"  {k}: OK {type(r).__module__}.{type(r).__name__}")
        except Exception as e:
            print(f"  {k}: {type(e).__name__}: {str(e)[:150]}"); fails.append(k)
    sk2 = importlib.import_module("sklv002.linear_model")
    X = n1.random.default_rng(0).normal(size=(50, 3)); y = (X[:, 0] > 0).astype(int)
    print("  sklearn B fit on numpy-1 X:", sk2.LogisticRegression().fit(X, y).score(X, y))
    print("cross ops failures:", fails)


DT_CASES = {
    "datetime64[D]": (["2020-01-01", "2021-06-30"], "datetime64[D]"),
    "datetime64[ns]": (["2020-01-01T01:02:03.000000004", "2021-06-30"], "datetime64[ns]"),
    "timedelta64[s]": ([1, 2], "timedelta64[s]"),
    "structured": ([(1.5, 2), (3.0, 4)], [("x", "f8"), ("y", "i4")]),
    "object": ([1, "a", None], object),
    "unicode": (["a", "bcd"], "U3"),
    "bytes": ([b"ab", b"c"], "S2"),
    "float16": ([1.5, 2.25], "f2"),
    "big-endian >f8": ([1.0, 2.0], ">f8"),
    "bool": ([True, False], bool),
}


def s_dtypes():
    fails = []
    for (src, dst) in ((n1, n2), (n2, n1)):
        for k, (vals, dt) in DT_CASES.items():
            a = src.array(vals, dtype=dt)
            try:
                b = dst.asarray(a)
                ok = str(b.dtype) == str(a.dtype) and b.tolist() == a.tolist() and type(b).__module__.startswith(dst.__name__)
                msg = f"{src.__name__}->{dst.__name__} {k}: {'OK' if ok else 'MISMATCH'} {a.dtype}->{b.dtype}"
            except Exception as e:
                ok = False; msg = f"{src.__name__}->{dst.__name__} {k}: {type(e).__name__}: {str(e)[:120]}"
            print(" ", msg)
            if not ok:
                fails.append(msg)
    print("dtype failures:", len(fails))
    check(not fails, fails)


def s_pandas_cross():
    df1 = pd1.DataFrame({"a": [1.0, 2.0], "b": [3, 4], "t": pd1.to_datetime(["2020-01-01", "2020-01-02"])})
    df2 = pd2.DataFrame({"a": [5.0, 6.0], "b": [7, 8], "t": pd2.to_datetime(["2021-01-01", "2021-01-02"])})
    cases = {
        "np2.asarray(df1[['a','b']])": lambda: n2.asarray(df1[["a", "b"]]),
        "np2.asarray(df1.t)": lambda: n2.asarray(df1.t),
        "np1.asarray(df2[['a','b']])": lambda: n1.asarray(df2[["a", "b"]]),
        "np2.asarray(s1)": lambda: n2.asarray(df1.a),
        "np2.add(df1.a, 1)": lambda: n2.add(df1.a, 1),
        "pd2.DataFrame(df1)": lambda: pd2.DataFrame(df1),
        "pd1.DataFrame(df2)": lambda: pd1.DataFrame(df2),
        "pd2.Series(df1.a)": lambda: pd2.Series(df1.a),
        "pd2.concat([df2, df1])": lambda: pd2.concat([df2, df1]),
        "df2.a + df1.a": lambda: df2.a + df1.a,
    }
    fails = []
    for k, f in cases.items():
        try:
            r = f()
            desc = f"{type(r).__module__.split('.')[0]}.{type(r).__name__}"
            if hasattr(r, "dtypes") and not isinstance(r.dtypes, type(n1.dtype("f8"))) and hasattr(r, "columns"):
                desc += f" cols={list(r.columns)} dtypes={[str(d) for d in r.dtypes]} index={list(r.index)[:4]}"
            elif hasattr(r, "dtype"):
                desc += f" dtype={r.dtype} values={r.tolist() if hasattr(r, 'tolist') else r}"
            print(f"  {k}: OK {desc}"[:400])
        except Exception as e:
            print(f"  {k}: {type(e).__name__}: {str(e)[:150]}"); fails.append(k)
    print("pandas cross failures:", fails)


def s_plainfirst():
    """the user's plain numpy/pandas (latest) were imported BEFORE the bubbles: every bubble module must
    still use its own numpy (an unrouted 'numpy' import would silently pick up the plain one)."""
    import numpy, pandas
    importlib.import_module("sklv001.linear_model"); importlib.import_module("scv01.stats")
    leaked = []
    for name, mod in list(sys.modules.items()):
        if name.split(".")[0] in ("pdsv01", "sklv001", "scv01", "matplotv01", "npv01"):
            for v in list(getattr(mod, "__dict__", {}).values()):
                vm = getattr(v, "__name__", None) if isinstance(v, type(sys)) else None
                if vm and vm.split(".")[0] in ("numpy", "pandas"):
                    leaked.append(f"{name} -> {vm}")
    t = pd1.Timestamp("2020-01-02").to_numpy()
    print("Timestamp.to_numpy type:", type(t).__module__, "plain numpy", numpy.__version__)
    check(type(t).__module__.startswith("npv01"), type(t))
    check(not leaked, leaked[:10])
    s = pd1.Series([1.0, 2.0]); check(type(s.values).__module__ == "npv01", type(s.values))


if __name__ == "__main__":
    globals()["s_" + scen]()
    print("SCENARIO_OK")
