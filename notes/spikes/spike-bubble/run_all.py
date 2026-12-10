"""Run each scenario in its own subprocess; report exit code + last lines.
usage: python run_all.py SCRIPT SHADED_ROOT LOGDIR scen1 scen2 ... [-- extra sys.path entries]
(pickles loaded in scenarios are ones the scenario itself just wrote, in-process)"""
import os, subprocess, sys, time
script, root, logdir, *rest = sys.argv[1:]
extra = []
if "--" in rest:
    i = rest.index("--"); extra = rest[i + 1:]; rest = rest[:i]
os.makedirs(logdir, exist_ok=True)
for sc in rest:
    t = time.time()
    p = subprocess.run([sys.executable, "-I", script, root, sc, *extra], capture_output=True, text=True,
                       env={**os.environ, "OUT": logdir})
    out = p.stdout + p.stderr
    open(os.path.join(logdir, sc + ".log"), "w").write(out)
    ok = p.returncode == 0 and "SCENARIO_OK" in p.stdout
    tail = [l for l in out.strip().splitlines() if l.strip()][-6:]
    print(f"== {sc}: {'OK' if ok else 'FAIL'} rc={p.returncode} ({time.time()-t:.1f}s)")
    for l in tail:
        print("   ", l[:220])
