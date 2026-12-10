# Research: davos in modern Google Colab (2026-12-09)

Scope: why davos no longer works in Google Colab, what to fix for 0.3.0, and how to rebuild the Colab testing infrastructure.
No repo files were changed apart from this note. All scratch work is in `/private/tmp/claude-501/s/077417489320/scratchpad`.

## 1. The current Colab runtime (verified)

Source: `googlecolab/backend-info` (`os-info.txt`, `pip-freeze.txt`, `README.md`), fetched with `gh api` on 2026-12-09.
Latest commit is 2026-12-08: "Forced rebuild also picks up Ubuntu 24.04.5, Python 3.13.18, and R 4.6.2."
- https://github.com/googlecolab/backend-info

Verbatim from `os-info.txt` and `pip-freeze.txt`:
```
Ubuntu 24.04.5 LTS
Python 3.13.18
google-colab @ file:///colabtools/dist/google_colab-1.0.0.tar.gz
ipykernel==6.17.1
ipython==7.34.0
jupyter_server==2.21.1
notebook==6.5.7
packaging==26.4
pip==26.2.2
setuptools==80.10.2
tornado==6.6.1
traitlets==5.7.1
jupyter_client==7.4.9
```
- Colab still runs **IPython 7.34.0** (pinned in colabtools `setup.py`: `'ipython==7.34.0'`, `'ipykernel==6.17.1'`, `'jupyter-server==2.21.1'`).
  The IPython version is not what broke. The changes are the **Python version** (3.10 → 3.11 → 3.12 → **3.13**) and the **notebook server**.
- Past runtime versions (from the backend-info README and the FAQ): 2026.10 = Python 3.13.18 on Ubuntu 24.04.5; 2026.07 and 2026.04 = Python 3.12.13 on Ubuntu 22.04.5.
  The FAQ says: "Currently, past runtime versions are available for 1 year after their release."
  - https://research.google.com/colaboratory/runtime-version-faq.html
- The kernel shell class is still `google.colab._shell.Shell`, a subclass of `zmqshell.ZMQInteractiveShell`.
  davos's detection (`'google.colab' in str(self._ipython_shell)`) still works; WIP reported `Colaboratory`.
- Colab still accepts the `application/vnd.colab-display-data+json` `{"pip_warning": ...}` payload that davos uses for its restart button.
  It is in `google/colab/_pip.py` (`_COLAB_DATA_MIMETYPE`, `"pip_warning"`).
- `ipython-genutils` is still imported by `google/colab/_shell.py` (`from ipython_genutils import py3compat`).

### Colab moved from the `notebook` server to `jupyter_server` (verified from source history)
- colabtools `setup.py` at `009446f` (2025-03-18) pinned `'notebook==6.5.7'`.
  At `cbdfa7c` (2025-07-29) it pinned `'jupyter-server==1.16.0'`. Today it pins `'jupyter-server==2.21.1'`.
- `google/colab/_serverextension/__init__.py` changed from `from notebook import utils` (at 009446f) to `from jupyter_server import utils` (at cbdfa7c).
- `jupyter-config/jupyter_server_config.d/google.colab._serverextension.json` registers the extension under `"ServerApp": {"jpserver_extensions": ...}`.
  So the hosted server is a jupyter_server `ServerApp`, not a classic `NotebookApp`.
- https://github.com/googlecolab/colabtools/blob/main/setup.py
- https://github.com/googlecolab/colabtools/tree/main/google/colab/_serverextension

## 2. Root causes

### 2a. VERIFIED (reproduced): `import davos` fails in a Colab-class kernel at committed HEAD (0.2.3)

**Reproduction environment.** I could not use Colab's docker image: Docker Desktop's disk was full (see §5).
Instead I built the same Python stack:
- standalone CPython **3.13.18** (uv-managed, not a venv, like Colab's system Python), with the `EXTERNALLY-MANAGED` marker moved aside
- colabtools installed from source at `4a3dea6` (2026-12-03)
- `ipython==7.34.0`, `ipykernel==6.17.1`, `jupyter_client==7.4.9`, `traitlets==5.7.1`, `notebook==6.5.7`, `jupyter_server==2.21.1`, `pip==26.2.2`
- a kernel launched with `--IPKernelApp.kernel_class=google.colab._kernel.Kernel`
- `type(get_ipython())` printed `<class 'google.colab._shell.Shell'>`

The driver script is `scratchpad/scripts/t2.py`; it runs cells through a real kernel with jupyter_client.

Output for HEAD (`git archive HEAD`):
```
import davos
.../davos/core/project.py:896: UserWarning: Failed to identify notebook path. Falling back to generic default project
RuntimeError                              Traceback (most recent call last)
--> 410 use_default_project()
--> 904     default_project = ConcreteProject(proj_name)
--> 502         curr_notebook_name = get_notebook_path()
--> 703     raise RuntimeError("Could not find notebook path for current kernel")
RuntimeError: Could not find notebook path for current kernel
```

**Mechanism** (HEAD `davos/core/project.py`):
1. `use_default_project()` calls `get_notebook_path()` inside `try/except RuntimeError` and falls back to `"davos-fallback"`.
2. It then calls `ConcreteProject(proj_name)` → `_get_project_name_type()`.
   For `config.environment == 'Colaboratory'`, that function calls `get_notebook_path()` **again with no try/except** (line ~502), so the RuntimeError escapes and `import davos` fails.
3. `get_notebook_path()` fails because it runs `jupyter {notebook|lab} list`.

**`jupyter notebook list` cannot see a jupyter_server ServerApp.** I verified this with Colab's exact pins (notebook 6.5.7, jupyter_server 2.21.1) and a running `jupyter-server --port=18999`:
```
--- jupyter notebook list:
Currently running servers:
--- jupyter server list:
Currently running servers:
http://localhost:18999/?token=abc :: /private/tmp/.../scratchpad
```
The runtime dir holds `jpserver-<pid>.json`; notebook 6.x only reads `nbserver-*.json`.

**Caveats.**
- In my reproduction no server was attached to the kernel, so the lookup fails for that reason too.
- That hosted Colab hits this exact traceback is **strongly suspected**, not observed: I did not log into Colab.
  The evidence is the colabtools ServerApp migration (2025-03 to 2025-07) plus the `notebook list` test above. It also matches the timing of the maintainer's report.

**Side effect at HEAD.** `davos/__init__.py` activates the parser before `use_default_project()`, so the import fails half-way.
`smuggle` statements still parse afterwards, but no Project is set.
Packages then install into the **main** environment. Observed:
```
Successfully uninstalled tqdm-4.70.1
Successfully installed tqdm-4.66.4
```
The `numpy==2.2.6` smuggle printed the restart payload:
```
[display_data] {'application/vnd.colab-display-data+json': {'pip_warning': {'packages': 'numpy'}}}
RuntimeWarning: numpy was partially reloaded. numpy.__version__ may be misleading.
```

### 2b. VERIFIED: the uncommitted WIP tree gets past this in the same environment
Same harness, WIP working tree (rsync of `/Users/jmanning/davos`):
```
import davos -> 0.2.3 Colaboratory .../bin/pip
print(davos.config.project) -> Project('colab-notebook')
smuggle textwrap -> ok
smuggle tqdm  # pip: tqdm==4.66.4 -> Successfully installed tqdm-4.66.4 / 4.66.4
from packaging.version smuggle Version -> 1.0
smuggle numpy as np  # pip: numpy==2.2.6 -> 2.2.6, numpy file under ~/.davos/projects/colab-notebook/...
```
- WIP `get_notebook_path()` has a Colaboratory branch (~line 659).
  It tries `google.colab._message.blocking_request("get_ipynb", timeout_sec=5)`; on any exception it returns the constant `"colab-notebook"`.
- **Unverified, needs a real Colab check:**
  1. `get_ipynb` is not referenced anywhere in colabtools' own source; it is an undocumented frontend request. Its reply shape (`["ipynb"]["metadata"]["colab"]["name"]`) is unconfirmed.
  2. When no frontend answers (local runtime, `colab exec`, headless), each call blocks for up to 5 s. `get_notebook_path()` runs at least twice during `import davos` (`use_default_project` and `_get_project_name_type`), so the import may stall about 10 s.
  3. In WIP, the numpy smuggle printed no restart prompt. The project install goes to a new path, so davos's reload "succeeds" while the old numpy 2.5.5 C extension stays loaded in the process (`numpy` was preloaded by google.colab: `numpy preloaded: True 2.5.5`).
     Loading two numpy C extensions in one process may be unsafe. This is worth a Colab-specific test: confirm whether the `pip_warning` restart prompt should still fire.

### 2c. Other likely breakages (suspected, not reproduced)
- `_find_default_pip_executable()` hard-codes `/usr/local/bin/pip` for Colab, with a PATH fallback. I could not confirm it still exists in the 2026.10 image (docker pull failed, see §5).
- `config._jupyter_interface` parses the parent process cmdline for `notebook`/`lab`. In Colab the parent is a jupyter_server process, so it defaults to `"notebook"`, and that is how `jupyter notebook list` gets chosen.
  **Fix:** in all environments, prefer `jupyter_server.serverapp.list_running_servers()` / `jupyter server list`, then fall back to `notebook`.
- `setup.cfg`: `python_requires = >=3.6`, classifiers stop at 3.11, `version = 0.2.3`. Python 3.12 and 3.13 are not declared or tested.
  The `tests` extra pins `pytest==6.2` and `mypy==1.1.1`, which predate 3.12/3.13.
- Not a Colab issue, but found on the way: davos Projects fail in an ordinary venv. In a no-system-site-packages venv:
  `ERROR: Can not perform a '--user' install. User site-packages are not visible in this virtualenv.`
  In a `--system-site-packages` venv:
  `ERROR: Will not install to the user site because it will lack sys.path precedence to tqdm in .../site-packages`.
  This happened with both HEAD and WIP. The cause is that Projects use `PYTHONUSERBASE=... pip install --user`.
  It probably affects local Jupyter users who run kernels from a venv or uv environment; follow up separately.

## 3. Current Colab test infrastructure and why it is broken
- `.github/workflows/ci-tests-colab.yml`: Ubuntu runner, Firefox, `selenium==3.141`, geckodriver.
  `tests/conftest.py::ColabDriver` opens `https://colab.research.google.com/github/<fork>/davos/blob/<ref>/<nb>`.
  `sign_in_google()` types `GMAIL_ADDRESS`/`GMAIL_PASSWORD` (plus a recovery-email challenge) into Google's login form.
  It then drives the page through `colab.global.notebook` JS internals (`unassignCurrentVm`, `clearAllOutputs`), the shortcut `META+F9`, the `#ok` dialog, and `colab-sessions-dialog` shadow DOM.
- `request-colab-tests.yml` and `trigger-colab-tests-pr.yml` gate fork PRs through a maintainer comment and dispatch, using `secrets.API_PAT`.
- `gh workflow list -R ContextLab/davos --all`: all three Colab workflows are `disabled_manually`; the API shows 0 retained runs.

Why it cannot be revived as-is:
1. Google blocks automated sign-in.
   Google's developer guidance says the browser must not provide automation features, including scripts that automate keystrokes or clicks, especially for automatic sign-ins.
   - https://developers.googleblog.com/en/guidance-to-developers-affected-by-our-effort-to-block-less-secure-browsers-and-applications/
   - https://support.google.com/accounts/answer/7675428
   Password-plus-recovery-email automation in CI is fragile, may break Google's terms, and stores a real Google password in repo secrets.
2. Selenium 3.141 APIs (`find_element_by_*`) were removed in Selenium 4.3. Modern Firefox/geckodriver are not supported by 3.141.
3. It relies on private Colab frontend internals (`colab.global.notebook`, element ids, shadow DOM). The existing code itself says Colab "is changed frequently and without notice."
4. The workflows use `actions/upload-artifact@v2`/`@v3`, `actions/checkout@v2`, and `actions/github-script@v4`.
   Artifact actions v1/v2 were retired on June 30, 2024, and v3 on January 30, 2025: "Starting January 30th, 2025, GitHub Actions customers will no longer be able to use v3 of [the artifact actions]".
   - https://github.blog/changelog/2024-04-16-deprecation-notice-v3-of-the-artifact-actions/
5. The job hard-codes `PYTHON_VERSION: 3.7`, `IPYTHON_VERSION: 7.9.0`. `conftest.py` types `_PyVersions = Literal['3.6','3.7','3.8','3.9']`. Both are stale.

## 4. Options for automated Colab testing (with tradeoffs)

### A. Colab-equivalent kernel in CI, no browser (recommended for every push/PR)
Build the exact runtime from public pins, as I did above:
- Python from `backend-info/os-info.txt` (3.13.x)
- colabtools from `github.com/googlecolab/colabtools` at the backend-info commit's date
- `ipykernel==6.17.1`, `ipython==7.34.0`, `jupyter_client==7.4.9`, `jupyter_server==2.21.1`, `notebook==6.5.7` (from `pip-freeze.txt`)
- a kernelspec with `--IPKernelApp.kernel_class=google.colab._kernel.Kernel`
- a real `jupyter server` started from the same environment, so session lookup paths get exercised

Then run the test notebooks through jupyter_client or nbclient, with no Selenium. A tiny harness that executes the notebook and reads the `run_tests()` results is enough.

| | |
|-|-|
| Pros | Fast (seconds to minutes), no Google account, runs on fork PRs safely, real `google.colab._shell.Shell` and real `_pip`/`_message` code, reproducible pins. Weekly cron can re-fetch `backend-info` to track Colab drift. |
| Cons | No real frontend: `_message.blocking_request` (WIP `get_ipynb`) times out, and the restart button is not clicked. Some `google.colab` imports need extra deps (anywidget, pillow, httplib2). `!cmd` uses `select.epoll`, so it needs a Linux runner (fine on ubuntu-latest; it fails on macOS with `AttributeError: module 'select' has no attribute 'epoll'`). |

### B. Official Colab runtime docker image (nightly/weekly)
- `docker run -p 127.0.0.1:9000:8080 us-docker.pkg.dev/colab-images/public/cpu-runtime`. The page says the image "includes packages found in our hosted runtime environments" and that it "is provided for linux/amd64 platforms".
  - https://research.google.com/colaboratory/local-runtimes.html
- Measured manifest sizes: `cpu-runtime` 6.72 GB (54 layers); GPU `runtime` 20.0 GB (68 layers).
  The CPU image is too large for a default GitHub runner disk unless you free space first, or use a larger runner.
- Use `docker exec` to start a kernel inside the container and run notebooks with nbclient against Colab's real Python, pip location, filesystem layout and server config.
  This also resolves the `/usr/local/bin/pip` and server-lookup questions without a browser.
- Cons: Google says it "can have outdated dependencies" and "should be used only for demo purposes". It is big and slow to pull, and still has no hosted frontend.

### C. Google Colab CLI against hosted Colab (scheduled, plus a manual pre-release gate)
- Announced on 2026-06-05: https://developers.googleblog.com/en/introducing-the-google-colab-cli/
- README: https://raw.githubusercontent.com/googlecolab/google-colab-cli/main/README.md
- Install with `uv tool install google-colab-cli`.
- `colab run [--gpu ...] SCRIPT` provisions a VM, runs the script and tears it down.
- `colab exec -f notebook.ipynb` sends the notebook's code to the kernel, so davos's input transformer runs on real hosted Colab.
- `colab log` exports `.ipynb`.
- Auth is OAuth2, or ADC via `gcloud auth application-default login` with the `colaboratory` scope.
  For CI you would store a refresh token for a dedicated test Google account as a repo secret. This is official, unlike scraping the login page.
- Cons:
  - The README does not document CI/headless auth or exit codes; you need to parse outputs.
  - It uses compute-unit quota.
  - It still has no browser frontend, so `get_ipynb` will probably not answer.
  - The secret must not be exposed to fork PRs: use a `workflow_dispatch`/label gate like the existing one, or a schedule.

### D. Playwright driving colab.research.google.com
Same Google-login problem as Selenium. You can reuse a saved, logged-in `storageState` instead of typing a password, but Google cookies expire and bot detection still applies.
It is the only way to test the real frontend (restart button, `get_ipynb`). It is brittle. Use it only as an occasional manual check, not as CI.

### Recommendation
1. **Every push and PR:** option A, a pinned Colab-equivalent kernel on ubuntu-latest using nbclient instead of Selenium.
   Pins should be generated from `backend-info` by a small script. Add a weekly scheduled job that re-pins to the latest backend-info and opens an issue or PR when tests break.
   This alone would have caught the 0.2.3 import failure.
2. **Weekly, and before each release:** option C, Colab CLI `colab exec`/`colab run` of the test notebooks on real hosted Colab, using a dedicated test account's ADC refresh token.
   Gate it to `schedule` and `workflow_dispatch` only. Optionally add option B when the runner has disk space for it.
3. Retire the Selenium and Google-password flow: delete the `DAVOS_GMAIL_*` secrets and drop `selenium` from the `tests` extra.
   Keep a short manual checklist for frontend-only behaviour (restart button, notebook name).

## 5. Recommended code fixes for 0.3.0
1. In `_get_project_name_type`, never let `get_notebook_path()` raise during `import davos`. Wrap the Colab branch, or compute the Colab notebook name once and cache it on `config`. WIP already avoids the crash; keep that, and add a regression test that imports davos in a Colab-class kernel with no server.
2. For notebook path lookup in all environments, try `jupyter_server.serverapp.list_running_servers()` / `jupyter server list` first, then `notebook` and `lab`. Colab, Notebook 7 and modern JupyterLab all run jupyter_server.
3. Colab notebook name: keep the `"colab-notebook"` fallback, since there is one notebook per VM. Either drop the undocumented `get_ipynb` request or call it once with a short timeout and cache the result, to avoid a 5 s import stall per call.
4. Verify `/usr/local/bin/pip` in the 2026.10 image (option B or a manual Colab check); the PATH fallback exists.
5. Declare and test Python 3.12/3.13 in `setup.cfg` and CI, and bump `pytest`/`mypy` in the `tests` extra.
6. Decide whether a C-extension package (numpy) smuggled into a Project after the runtime has already imported it should still trigger the Colab `pip_warning` restart prompt (see §2b, point 3).

## 6. Environment and housekeeping notes
- Docker: `docker pull` of `cpu-runtime` failed with
  `failed to register layer: write /usr/local/lib/python3.13/dist-packages/pyspark/jars/rocksdbjni-9.8.4.jar: no space left on device`.
  `docker system df` showed a stopped container `clustrix-local-cluster` using 32.7 GB, plus about 6 GB of other images.
  Those are the user's and were **not** deleted. Partially pulled Colab layers from my aborted pulls may still occupy Docker's disk.
  - `docker image prune` would also remove other dangling images, so check before running it.
  - To run option B locally, free space or raise Docker Desktop's disk limit.
- Scratch artifacts, all under `/private/tmp/claude-501/s/077417489320/scratchpad`:
  - `scripts/t1.py`, `t2.py`, `t3.py`
  - logs `run-colab2-head.log`, `run-colab2-wip.log`
  - Colab-like interpreter `uvpy/cpython-3.13.18-macos-aarch64-none`, kernelspec `jpath/kernels/python3/kernel.json`
  - colabtools clone `colabtools/` @ 4a3dea6
