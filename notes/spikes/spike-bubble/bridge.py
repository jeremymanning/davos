"""Cross-bubble interop shims for pandas objects (spike).

install([(tag, np_module, pd_module), ...]) after the bubbles are imported:
  * pandas DataFrame/Series/Index of every bubble get an ``__array_interface__`` property, so a *foreign*
    numpy (which rejects ``__array__`` results that are not its own ndarray) can convert them. The
    interface's ``data`` is a buffer object (a uint8 view of a contiguous copy), and numpy keeps that
    object as the new array's base, so the memory stays alive. Object dtype has no buffer, so it is
    passed by pointer and kept alive in a weak-keyed table.
  * DataFrame/Series constructors and pd.concat of every bubble accept the other bubbles' pandas objects,
    rebuilding them column by column (labels, index and dtypes kept for numpy dtypes; categoricals kept).
"""
import weakref

_KEEP = {}


def _iface_factory(np):
    def __array_interface__(self):
        a = np.ascontiguousarray(self.__array__())
        d = dict(a.__array_interface__)
        if a.dtype.hasobject:
            # pointer data: keep the array alive as long as the pandas object lives
            try:
                weakref.finalize(self, _KEEP.pop, id(a), None)
            except TypeError:
                pass
            _KEEP[id(a)] = a
            return d
        d["data"] = a.reshape(-1).view("u1") if a.size else a
        d.pop("strides", None)
        return d
    return property(__array_interface__)


def install(bubbles):
    pds = {pd.__name__: (np, pd) for _, np, pd in bubbles}

    def foreign(obj, pd):
        mod = type(obj).__module__.split(".")[0]
        return mod in pds and mod != pd.__name__

    def convert(obj, np, pd):
        name = type(obj).__name__
        if name == "DataFrame":
            cols = {c: convert(obj[c], np, pd) for c in obj.columns}
            return pd.DataFrame(cols, index=convert(obj.index, np, pd))
        if name == "Series":
            if str(obj.dtype) == "category":
                vals = pd.Categorical(list(obj.astype(object)), categories=list(obj.cat.categories),
                                      ordered=bool(obj.cat.ordered))
            else:
                vals = np.asarray(obj)
            return pd.Series(vals, index=convert(obj.index, np, pd), name=obj.name)
        if name in ("Index", "RangeIndex", "DatetimeIndex", "MultiIndex") or name.endswith("Index"):
            if name == "RangeIndex":
                return pd.RangeIndex(obj.start, obj.stop, obj.step, name=obj.name)
            if name == "MultiIndex":
                return pd.MultiIndex.from_tuples(list(obj), names=list(obj.names))
            return pd.Index(np.asarray(obj), name=obj.name)
        return obj

    for _, np, pd in bubbles:
        prop = _iface_factory(np)
        for cls in (pd.DataFrame, pd.Series, pd.Index):
            cls.__array_interface__ = prop

        def wrap_init(cls, np=np, pd=pd):
            orig = cls.__init__

            def __init__(self, data=None, *a, **k):
                if data is not None and foreign(data, pd):
                    data = convert(data, np, pd)
                orig(self, data, *a, **k)
            __init__.__wrapped__ = orig
            cls.__init__ = __init__
        wrap_init(pd.DataFrame); wrap_init(pd.Series)
        orig_concat = pd.concat

        def concat(objs, *a, _orig=orig_concat, np=np, pd=pd, **k):
            if isinstance(objs, dict):
                objs = {kk: convert(v, np, pd) if foreign(v, pd) else v for kk, v in objs.items()}
            else:
                objs = [convert(v, np, pd) if foreign(v, pd) else v for v in objs]
            return _orig(objs, *a, **k)
        pd.concat = concat
