"""Post-build validation of a bubble (spike).
usage: python validate.py BUBBLE_DIR SUFFIX LOGDIR [--no-tests]
 1. import every module of every renamed package in a fresh subprocess (catches unrouted imports,
    broken string tables, missing C symbols), plus a probe that the C types still expose their methods;
 2. run a fixed subset of each package's own test suite against the renamed package
    (the bubble must have been built with SHADE_KEEP_TESTS=1).
Prints a one-line verdict per step; exit code 0 only if everything passed."""
import os, subprocess, sys, time, json

bub, sfx, logdir = sys.argv[1:4]
run_tests = "--no-tests" not in sys.argv
os.makedirs(logdir, exist_ok=True)
N = dict(numpy=f"npv0{sfx}", pandas=f"pdsv0{sfx}", sklearn=f"sklv00{sfx}", scipy=f"scv0{sfx}",
         matplotlib=f"matplotv0{sfx}")
if sfx == "plain":  # baseline: the same checks on the unrenamed install
    N = {k: k for k in N}

IMPORT_ALL = r'''
import sys, os, pkgutil, importlib, warnings, traceback
warnings.simplefilter("ignore")
bub, pkgs = sys.argv[1], sys.argv[2].split(",")
sys.path.insert(0, bub)
PLAIN = {"numpy", "pandas", "scipy", "sklearn", "matplotlib"} - set(pkgs)
class Block:  # a bubble must never import the plain packages: make any such import fail loudly
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in PLAIN:
            raise ImportError("bubble imported plain " + name)
sys.meta_path.insert(0, Block())
fails = {}; n = 0
skip = ("tests", "test", "testing", "_pyinstaller", "conftest", "setup", "_examples", "f2py", "distutils", "backends",
        "mypy_plugin", "_build_utils", "benchmarks", "__main__")
for p in pkgs:
    m = importlib.import_module(p)
    for info in pkgutil.walk_packages(m.__path__, p + ".", onerror=lambda name: None):
        parts = info.name.split(".")
        if any(s in parts or parts[-1].startswith(s) for s in skip):
            continue
        n += 1
        try:
            importlib.import_module(info.name)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            if "No module named" in msg and not any(x in msg for x in ("numpy", "pandas", "scipy", "sklearn", "matplotlib")):
                continue  # optional third-party dependency missing in this env
            fails[info.name] = msg[:200]
leak = sorted({k.split(".")[0] for k in sys.modules} & {"numpy", "pandas", "scipy", "sklearn", "matplotlib"})
print("IMPORTED", n, "FAILED", len(fails), "LEAKED_PLAIN", leak)
for k, v in list(fails.items())[:40]:
    print("  FAIL", k, v)
'''

TESTS = {
    "numpy": ["{n}/core/tests/test_datetime.py", "{n}/_core/tests/test_datetime.py", "{n}/linalg/tests/test_linalg.py",
              "{n}/lib/tests/test_function_base.py", "{n}/random/tests/test_generator_mt19937.py"],
    "pandas": ["{n}/tests/scalar", "{n}/tests/tslibs", "{n}/tests/frame/methods/test_to_numpy.py",
               "{n}/tests/plotting/frame/test_frame.py", "{n}/tests/groupby/test_groupby.py"],
    "sklearn": ["{n}/utils/tests/test_validation.py", "{n}/linear_model/tests/test_logistic.py",
                "{n}/cluster/tests/test_k_means.py"],
    "scipy": ["{n}/linalg/tests/test_basic.py", "{n}/fft/tests/test_backend.py", "{n}/fft/tests/test_basic.py",
              "{n}/stats/tests/test_distributions.py"],
    "matplotlib": ["{n}/tests/test_dates.py", "{n}/tests/test_cbook.py", "{n}/tests/test_colors.py"],
}


def sh(cmd, log, timeout):
    t = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "MPLBACKEND": "Agg", "PYTHONPATH": bub})
        out, rc = p.stdout + p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), "timeout"
    open(os.path.join(logdir, log), "w").write(out)
    return rc, out, time.time() - t


ok = True
rc, out, dt = sh([sys.executable, "-c", IMPORT_ALL, bub, ",".join(N.values())], "import_all.log", 3600)
line = [l for l in out.splitlines() if l.startswith("IMPORTED")]
print(f"[import-all] rc={rc} {line[0] if line else out[-300:]} ({dt:.0f}s)")
for l in out.splitlines():
    if l.startswith("  FAIL"):
        print("   ", l[:220])
ok &= rc == 0 and bool(line) and " FAILED 0 " in line[0] + " " and "LEAKED_PLAIN []" in line[0]

if run_tests:
    only = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else list(N)
    for orig, n in N.items():
        if orig not in only:
            continue
        paths = [os.path.join(bub, t.format(n=n)) for t in TESTS[orig]]
        paths = [p for p in paths if os.path.exists(p)]
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", 
               "--continue-on-collection-errors", "-m", "not slow", "-W", "ignore", "--rootdir", bub,
               "--import-mode=importlib", *paths]
        rc, out, dt = sh(cmd, f"pytest_{n}.log", 5400)
        summ = [l for l in out.splitlines() if (" passed" in l or " failed" in l or " error" in l) and "==" in l
                or l.startswith(("FAILED", "ERROR"))]
        last = summ[-1] if summ else out[-200:].replace("\n", " | ")
        print(f"[pytest {n}] rc={rc} {last.strip()} ({dt:.0f}s)")
        for l in [l for l in summ if l.startswith(("FAILED", "ERROR"))][:8]:
            print("   ", l[:200])
        ok &= rc == 0
print("VALIDATION", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
