import sys, traceback, importlib
class F:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("numpy", "pandas", "scipy", "sklearn", "matplotlib"):
            print("PLAIN IMPORT", name); traceback.print_stack(limit=30)
            raise ImportError("blocked " + name)
sys.meta_path.insert(0, F())
sys.path[:0] = [sys.argv[1] + "/A", sys.argv[1] + "/B"]
for m in sys.argv[2:]:
    try:
        importlib.import_module(m)
    except Exception as e:
        print("ERR", m, type(e).__name__, e)
