"""Cross-copy interop between shaded stacks A (npv01=numpy 1.26.4, pdsv01, sklv001, matplotv01)
and B (npv02=numpy 2.x, pdsv02, sklv002, matplotv02) in ONE process.
usage: python scen_interop.py ROOT SCENARIO     (ROOT has A/ and B/)
SCENARIO is either a named function s_<name> or 'op:<key>' from OPS (one expression per process,
so a segfault is attributable)."""
import os, sys, warnings
root = sys.argv[1]
sys.path[:0] = [os.path.join(root, "A"), os.path.join(root, "B")]
import npv01 as n1, npv02 as n2
a1 = n1.arange(6.).reshape(2, 3)
a2 = n2.arange(6.).reshape(2, 3)
i1 = n1.array([0, 1]); i2 = n2.array([0, 1])

OPS = {
    "np2.add(a1,a1)": lambda: n2.add(a1, a1),
    "np1.add(a2,a2)": lambda: n1.add(a2, a2),
    "np2.add(a1,a2)": lambda: n2.add(a1, a2),
    "np2.sum(a1)": lambda: n2.sum(a1),
    "np2.mean(a1)": lambda: n2.mean(a1),
    "np2.sqrt(a1)": lambda: n2.sqrt(a1),
    "a1+a2": lambda: a1 + a2,
    "a2+a1": lambda: a2 + a1,
    "a1*2.0 (control)": lambda: a1 * 2.0,
    "a1==a2": lambda: a1 == a2,
    "a2<a1": lambda: a2 < a1,
    "np2.concatenate([a1,a2])": lambda: n2.concatenate([a1, a2]),
    "np2.concatenate([a1,a1])": lambda: n2.concatenate([a1, a1]),
    "np2.dot(a1,a2.T)": lambda: n2.dot(a1, a2.T),
    "a1@a2.T": lambda: a1 @ a2.T,
    "a2[i1]": lambda: a2[i1],
    "a1[i2]": lambda: a1[i2],
    "a2[a1>2]": lambda: a2[a1 > 2],
    "np2.array([a1,a2])": lambda: n2.array([a1, a2]),
    "np2.stack([a1,a2])": lambda: n2.stack([a1, a2]),
    "np2.where(a1>2,a1,0)": lambda: n2.where(a1 > 2, a1, 0),
    "a2[0]=a1[0] (setitem)": lambda: (a2.__setitem__(0, a1[0]), a2)[1],
    "np2.copyto(a2,a1)": lambda: (n2.copyto(a2, a1), a2)[1],
    "np2.from_dlpack(a1)": lambda: n2.from_dlpack(a1),
    "np1.from_dlpack(a2)": lambda: n1.from_dlpack(a2),
    "np2.asarray(a1)": lambda: n2.asarray(a1),
}

def ptr(x):
    return x.__array_interface__["data"][0]

def s_conversion():
    cases = {
        "float64 2d": n1.arange(6.).reshape(2, 3),
        "int32": n1.arange(4, dtype="i4"),
        "bool": n1.array([True, False]),
        "complex": n1.array([1 + 2j]),
        "structured": n1.zeros(2, dtype=[("x", "f8"), ("y", "i4")]),
        "datetime64[D]": n1.array(["2020-01-01", "2021-06-30"], dtype="datetime64[D]"),
        "timedelta64[s]": n1.array([1, 2], dtype="timedelta64[s]"),
        "unicode <U3": n1.array(["a", "bcd"]),
        "bytes S2": n1.array([b"ab", b"c"]),
        "object": n1.array([1, "a", None], dtype=object),
        "strided view": n1.arange(20.).reshape(4, 5)[::2, 1::2],
        "transposed (F-order)": n1.arange(6.).reshape(2, 3).T,
        "0-d": n1.array(3.5),
        "big-endian >f8": n1.arange(3, dtype=">f8"),
        "float16": n1.arange(3, dtype="f2"),
        "longdouble": n1.arange(3, dtype=n1.longdouble),
    }
    for name, a in cases.items():
        for direction, src, conv in (("1->2", a, n2.asarray), ):
            try:
                b = conv(src)
                same = ptr(b) == ptr(src)
                eq = (b.tolist() == src.tolist())
                print(f"  {name:22s} {direction} ok dtype {src.dtype}->{b.dtype} zero-copy={same} values-equal={eq} type={type(b).__module__}.{type(b).__name__}")
            except Exception as e:
                print(f"  {name:22s} {direction} FAIL {type(e).__name__}: {e}")
    # reverse direction, a few
    for name, a in {"float64": n2.arange(4.), "datetime64": n2.array(["2020-01-01"], dtype="M8[D]"),
                    "StringDType (numpy2-only)": n2.array(["a", "bb"], dtype=n2.dtypes.StringDType()),
                    "object": n2.array([1, None], dtype=object), "strided": n2.arange(10.)[::3]}.items():
        try:
            b = n1.asarray(a)
            print(f"  {name:22s} 2->1 ok dtype {a.dtype}->{b.dtype} zero-copy={ptr(b) == ptr(a)} values-equal={b.tolist() == a.tolist()}")
        except Exception as e:
            print(f"  {name:22s} 2->1 FAIL {type(e).__name__}: {e}")
    # scalars, masked arrays
    for name, f in {"np2.float64(np1.float64(1.5))": lambda: n2.float64(n1.float64(1.5)),
                    "np2.asarray(np1.float64(1.5))": lambda: n2.asarray(n1.float64(1.5)),
                    "np2.int64(np1.int64(3))": lambda: n2.int64(n1.int64(3)),
                    "np2.datetime64(np1.datetime64('2020-01-01'))": lambda: n2.datetime64(n1.datetime64("2020-01-01")),
                    "np2.asarray(np1 masked)": lambda: n2.asarray(n1.ma.masked_array([1, 2, 3], mask=[0, 1, 0])),
                    "np2.ma.asarray(np1 masked)": lambda: n2.ma.asarray(n1.ma.masked_array([1, 2, 3], mask=[0, 1, 0])),
                    "np2.ma.masked_array(np1 m.data, mask=np1 m.mask)": lambda: (lambda m: n2.ma.masked_array(m.data, mask=n2.asarray(n1.ma.getmaskarray(m))))(n1.ma.masked_array([1, 2, 3], mask=[0, 1, 0])),
                    "np2.dtype(a1.dtype)": lambda: n2.dtype(a1.dtype),
                    "np2.dtype(a1.dtype.str)": lambda: n2.dtype(a1.dtype.str),
                    "np2.dtype(structured.descr)": lambda: n2.dtype(n1.zeros(1, dtype=[("x", "f8")]).dtype.descr),
                    }.items():
        try:
            r = f(); print(f"  {name:45s} -> {r!r} ({type(r).__module__}.{type(r).__name__})")
        except Exception as e:
            print(f"  {name:45s} FAIL {type(e).__name__}: {e}")

def s_dlpack():
    for name, a, conv in (("np2.from_dlpack(a1)", n1.arange(6.).reshape(2, 3), n2.from_dlpack),
                          ("np1.from_dlpack(a2)", n2.arange(6.).reshape(2, 3), n1.from_dlpack),
                          ("np2.from_dlpack(strided a1)", n1.arange(20.).reshape(4, 5)[::2], n2.from_dlpack),
                          ("np2.from_dlpack(int8 a1)", n1.arange(4, dtype="i1"), n2.from_dlpack)):
        try:
            b = conv(a); print(f"  {name}: ok zero-copy={ptr(b) == ptr(a)} {b.tolist() == a.tolist()} {type(b).__module__}")
        except Exception as e:
            print(f"  {name}: FAIL {type(e).__name__}: {e}")

def s_pandas_B_on_a1():
    import pdsv02 as pd2
    df = pd2.DataFrame(a1, columns=list("abc")); print(df.describe().loc["mean"].tolist())
    s = pd2.Series(a1[0]); print((s * 2 + s).tolist(), s.to_numpy().__class__)
    print("Series(a1) values backed by npv02:", type(pd2.Series(a1[0]).values).__module__)
    df["d"] = a1[:, 0]; print(df.groupby("a").sum().shape, df.to_csv()[:40].replace("\n", "|"))

def s_pandas_A_on_a2():
    import pdsv01 as pd1
    df = pd1.DataFrame(a2, columns=list("abc")); print(df.describe().loc["mean"].tolist())
    df["d"] = a2[:, 0]; print(df.groupby("a").sum().shape)

def s_pandas_both():
    import pdsv01 as pd1, pdsv02 as pd2
    d1 = pd1.DataFrame({"x": n1.arange(3.), "y": ["a", "b", "c"]})
    d2 = pd2.DataFrame({"x": n2.arange(3.), "y": ["a", "b", "c"]})
    print(pd1.__version__, pd2.__version__, d1.x.sum(), d2.x.sum(), type(d1.x.values).__module__, type(d2.x.values).__module__)
    for name, f in {"pd2.DataFrame(d1)": lambda: pd2.DataFrame(d1),
                    "pd2.DataFrame(d1.to_dict('list'))": lambda: pd2.DataFrame(d1.to_dict("list")),
                    "pd2.DataFrame({c: d1[c].to_numpy() ...})": lambda: pd2.DataFrame({c: d1[c].to_numpy() for c in d1}),
                    "pd2.concat([d2, d1])": lambda: pd2.concat([d2, d1]),
                    "d2.x + d1.x": lambda: d2.x + d1.x,
                    "pd2 via __dataframe__ interchange": lambda: pd2.api.interchange.from_dataframe(d1),
                    "pd2 via arrow (no pyarrow?)": lambda: pd2.DataFrame(d1.to_records(index=False)),
                    }.items():
        try:
            r = f(); print(f"  {name}: ok -> {type(r).__module__}.{type(r).__name__} {str(r.values.tolist() if hasattr(r, 'values') else r)[:80]}")
        except Exception as e:
            print(f"  {name}: FAIL {type(e).__name__}: {str(e)[:200]}")

def s_sklearn_B_on_a1():
    from sklv002.linear_model import LogisticRegression
    from sklv002.preprocessing import StandardScaler
    X = n1.random.default_rng(0).normal(size=(100, 3)); y = (X[:, 0] > 0).astype(int)
    Xs = StandardScaler().fit_transform(X); print(type(Xs).__module__)
    m = LogisticRegression().fit(X, y); print("score", m.score(X, y), type(m.predict(X)).__module__)

def s_sklearn_A_on_a2():
    from sklv001.linear_model import LogisticRegression
    X = n2.random.default_rng(0).normal(size=(100, 3)); y = (X[:, 0] > 0).astype(int)
    m = LogisticRegression().fit(X, y); print("score", m.score(X, y))

def s_sklearn_both():
    import sklv001, sklv002
    from sklv001.cluster import KMeans as K1
    from sklv002.cluster import KMeans as K2
    from sklv001.ensemble import HistGradientBoostingClassifier as H1
    from sklv002.ensemble import HistGradientBoostingClassifier as H2
    X1 = n1.random.default_rng(0).normal(size=(500, 4)); X2 = n2.asarray(X1).copy(); y = (X1[:, 0] > 0).astype(int)
    print(sklv001.__version__, sklv002.__version__)
    print("kmeans", K1(3, n_init=3, random_state=0).fit(X1).inertia_, K2(3, n_init=3, random_state=0).fit(X2).inertia_)
    print("hgb", H1().fit(X1, y).score(X1, y), H2().fit(X2, y).score(X2, y))
    import scv01, scv02
    from scv01 import linalg as l1; from scv02 import linalg as l2
    print("scipy", scv01.__version__, scv02.__version__, l1.det(X1[:4, :4]), l2.det(X2[:4, :4]))

def s_mpl_each():
    import matplotv01, matplotv02
    matplotv01.use("Agg"); matplotv02.use("Agg")
    import matplotv01.pyplot as p1, matplotv02.pyplot as p2
    out = os.environ.get("OUT", ".")
    f1, ax1 = p1.subplots(); ax1.plot(a1[0]); ax1.set_title(f"mpl {matplotv01.__version__} / np {n1.__version__}"); f1.savefig(os.path.join(out, "mpl_A.png"))
    f2, ax2 = p2.subplots(); ax2.plot(a2[0]); ax2.set_title(f"mpl {matplotv02.__version__} / np {n2.__version__}"); f2.savefig(os.path.join(out, "mpl_B.png"))
    print(matplotv01.__version__, matplotv02.__version__, "saved")

def s_mpl_mixed_figure():
    import matplotv02
    matplotv02.use("Agg")
    import matplotv02.pyplot as p2
    out = os.environ.get("OUT", ".")
    f, ax = p2.subplots()
    ax.plot(a1[0], label="a1 (npv01)"); ax.plot(a2[0] + 1, label="a2 (npv02)")
    ax.scatter(a1[1], a2[1]); ax.imshow(a1, extent=(0, 2, 5, 6)); ax.legend()
    f.savefig(os.path.join(out, "mpl_mixed_B.png")); print("mixed figure (mpl B) saved")

def s_mpl_mixed_figure_A():
    import matplotv01
    matplotv01.use("Agg")
    import matplotv01.pyplot as p1
    out = os.environ.get("OUT", ".")
    f, ax = p1.subplots()
    ax.plot(a1[0], label="a1"); ax.plot(a2[0] + 1, label="a2"); ax.legend()
    f.savefig(os.path.join(out, "mpl_mixed_A.png")); print("mixed figure (mpl A) saved")

def s_pandas_plot():
    import matplotv01, matplotv02
    matplotv01.use("Agg"); matplotv02.use("Agg")
    import pdsv01 as pd1, pdsv02 as pd2
    out = os.environ.get("OUT", ".")
    ax = pd1.DataFrame(a1).plot(); ax.figure.savefig(os.path.join(out, "pd_A.png"))
    ax = pd2.DataFrame(a2).plot(); ax.figure.savefig(os.path.join(out, "pd_B.png"))
    print("pandas plots:", type(ax.figure).__module__)

if __name__ == "__main__":
    warnings.simplefilter("ignore")
    sc = sys.argv[2]
    if sc.startswith("op:"):
        key = sc[3:]
        sys.stdout.flush()
        try:
            r = OPS[key]()
            print(f"RESULT {key}: {type(r).__module__}.{type(r).__name__} {str(r).replace(chr(10), ' ')[:120]}")
        except Exception as e:
            print(f"RESULT {key}: EXC {type(e).__name__}: {str(e)[:250]}")
    else:
        globals()["s_" + sc]()
    print("SCENARIO_OK")
