# Research notes: loading two versions of one package in one CPython 3.12 process via renaming ("shading")

Compiled 2026-12-09. Every source below was fetched during this session (raw GitHub files, docs pages, `gh api` repo metadata). Anything I could not verify is marked **unverified**, and anything I inferred rather than read is marked **inference**.

---

## 1. Existing Python tools

| Tool | What it does | Renames the top-level package or rewrites imports? | C extensions? | Status (from `gh api`) |
|-|-|-|-|-|
| pip `vendoring` | Copies dependencies into `pip/_vendor` | Regex rewrite of `.py` files only | No ("pure Python") | Active; last push 2026-12-07 |
| `python-vendorize` | Copies dependencies into `pkg/_vendor` | Rewrites imports to *relative* imports using the AST | No ("pure-Python") | Last push 2024-08-07 |
| mitsuhiko `multiversion` | Import hook that loads `name-version/` directories under internal names | Rewrites names at runtime via a `__import__` override | Docstring says it can import "c extensions" | Python 2 only; last push 2011-06-15 |
| mitsuhiko `pluginbase` | Loads plugins into a hidden namespace | Runtime namespace `pluginbase._internalspace._sp<md5>` | Not addressed | Last push 2021-05-16 |
| `localimport` | Imports in isolation and restores `sys.modules` afterwards | No renaming (restores importer state) | Not addressed | **Archived** (last push 2022-02-23) |
| nixpkgs-pytools `python-rewrite-imports` | Renames a package to a hashed name and rewrites importers | Yes, via the rope refactoring library | No; the author called C extensions "a little harder" | Last push 2025-03-08 |
| setuptools `pkg_resources` multi-version eggs | `require()` / `__requires__` activates one egg version on `sys.path` | No; still one version per process | n/a | Deprecated since v67.5.0 |

Details:

- **vendoring**: https://github.com/pradyunsg/vendoring. The README says "A command line tool, to simplify vendoring pure Python dependencies" and "it has only one intended user: pip".
  - The rewrite code is https://github.com/pradyunsg/vendoring/blob/main/src/vendoring/tasks/vendor.py (`rewrite_file_imports`). It first applies the user's regex `substitute` pairs (`additional_substitutions` with `match`/`replace`). It then makes these replacements:
    - `import a` becomes `from {namespace} import a`
    - `import a.b as b` becomes `import {namespace}.a.b as b`
    - `from a` becomes `from {namespace}.a`
  - A bare `import a.b` raises an error: "Encountered import that cannot be transformed for a namespace."
  - Only files ending in `.py` are processed (`elif item.name.endswith(".py")`), so `.so` files are never touched.
- **python-vendorize**: https://github.com/mwilliamson/python-vendorize. The README says it "allows pure-Python dependencies to be vendorized" and is "Best used for small, pure-Python dependencies". `vendorize/import_rewrite.py` uses `ast` and emits `"from ." + ("." * depth) + ...`, which are relative imports.
- **multiversion**: https://github.com/mitsuhiko/multiversion.
  - README: "works by rewriting import calls internally into an version encoded name... looking for `modulename-version`."
  - Its stated limitation: "The boundary is the current file."
  - Code: internal names have the form `'multiversion.space.%s___%s' % (package, binascii.hexlify(version))`, and it replaces `__builtin__.__import__ = version_import`. It uses `imp`/`__builtin__`, so it is Python 2 only.
  - The docstring says it can "import regular modules, c extensions and modules can can be found with the help of a path hook". It does not explain how C-extension init names or hard-coded C-level imports are handled; I consider that unsolved there (**inference**).
- **Armin Ronacher's 2024 essay** "Multiversion Python Thoughts": https://lucumr.pocoo.org/2024/9/9/multiversion-python/. He proposes versioned `sys.modules` names plus proxies. On native modules: "The only workaround I know right now would be to perform stack walking." Also: "`sys.modules` can be manipulated but it can't be replaced." This is a proposal only; no implementation was cited.
- **pluginbase**: https://github.com/mitsuhiko/pluginbase. `pluginbase.py` contains `_internalspace = ModuleType(__name__ + '._internalspace')` and `self.spaceid = '_sp' + hashlib.md5(...)`.
- **localimport**: https://github.com/NiklasRosenstein/python-localimport. README: "allows you to import Python modules in an isolated environment, preserving the global importer state"; `assert 'some_package' not in sys.modules`.
- **python-rewrite-imports**: https://github.com/nix-community/nixpkgs-pytools. Example: `--replace pendulum pendulum_1_4_4_55011d...`; "Rewrites are done via rope". It was introduced in https://discuss.python.org/t/allowing-multiple-versions-of-same-python-package-in-pythonpath/2219.
- **pkg_resources**: https://setuptools.pypa.io/en/latest/deprecated/pkg_resources.html. The page says "support for parallel installation of multiple versions) rely specifically on the 'egg' format", "Deprecated since version v67.5.0", and "Coexistence of multiple versions of a package: please consider using a different approach, as this functionality is not supported by Python itself."
- **Other candidates**:
  - `vendy` (https://pypi.org/project/vendy) appeared in search results as a tool that rewrites vendored imports. I did not read its source, so **unverified**.
  - Searches for a Python "shade" tool turned up none.
  - pex, shiv and PyOxidizer: I found no relocation or renaming feature. **Unverified**: I did not read their docs in depth.

### Closest analog for C code: shared-library renaming (auditwheel and delocate)

- **auditwheel** (https://github.com/pypa/auditwheel):
  - `src/auditwheel/repair.py` `copylib` docstring: "Rename the shared object from soname to soname.<unique>". The new name is built as `new_soname = f"{base}-{shorthash}.{ext}"`, followed by `patcher.set_soname(...)`.
  - The `replace_needed` calls patch DT_NEEDED in the libraries that depend on it.
  - README: "Setting RPATH: ... to "$ORIGIN/.libs_cffi_backend"".
- **delocate** (https://github.com/matthew-brett/delocate):
  - README: "update macOS `install_names` and `rpath` to cause code to load from copies".
  - `delocate/delocating.py` has `_make_install_name_ids_unique` ("Replace each library's install name id with a unique id... unique within Python space") and calls `set_install_name(requiring, orig_install_name, new_install_name)`.
- **NumPy/SciPy OpenBLAS** (https://github.com/MacPython/openblas-libs): `tools/build_steps.sh` builds with `SYMBOLPREFIX=scipy_ LIBNAMEPREFIX=scipy_` (and `SYMBOLSUFFIX=64_` for the 64-bit-integer build). Both the exported symbol names and the library file name are prefixed, so the bundled OpenBLAS does not clash with a system BLAS.
- **What none of these tools do**: they rename *library files and sonames/install names*, and only OpenBLAS also prefixes *symbols*, at build time. None of them rewrites Python module-name strings inside a `.so`. I found no tool that does.

---

## 2. Other ecosystems

- **Node.js**: https://nodejs.org/api/modules.html, section "Loading from node_modules folders".
  - "Because Node.js looks up the realpath of any modules it loads ... and then looks for their dependencies in node_modules folders, this situation can be resolved..." with the layout `/usr/lib/node/foo/1.2.3/`.
  - Resolution is relative to the file doing the `require`.
  - Python analog: none built in, because `sys.modules` is a single flat, name-keyed cache. Armin's essay proposes this kind of per-importer resolution.
- **Julia**: allows only one version of a package per session.
  - The code-loading manual (https://docs.julialang.org/en/v1/manual/code-loading/) says "Julia's code loading mechanism allows the same package name to refer to different packages in different components". These are *different* packages distinguished by UUID, not versions.
  - A manifest records "exact versions of each package" (https://pkgdocs.julialang.org/v1/glossary/).
  - The explicit "only one version of each package is loaded in a Julia session" statements I found are from Discourse posts, not the docs: https://discourse.julialang.org/t/multiple-versions-of-one-module-in-same-environment/15162 and https://discourse.julialang.org/t/package-version-conflicts/92047. I only saw these through search-result summaries, so treat the exact wording as **unverified**.
- **Java Maven Shade**: https://maven.apache.org/plugins/maven-shade-plugin/examples/class-relocation.html.
  - "move classes from the package org.codehaus.plexus.util ... into the package org.shaded.plexus.util by moving the corresponding JAR file entries and rewritting the affected bytecode."
  - The plugin overview says: "shade - i.e. rename - the packages of some of the dependencies."
  - Python analog: `vendoring` and `python-vendorize` rewrite source, but they handle pure Python only.
- **OSGi**: https://docs.osgi.org/specification/osgi.core/8.0.0/framework.module.html.
  - "Each bundle has a single class loader."
  - It also notes that for `java.*` "using multiple versions at the same time is not easy. For example, all objects must extend the same Object class."
  - Python analog: none, because there is no per-bundle `sys.modules`. Subinterpreters are the nearest thing, but NumPy rejects them (section 3).
- **Rust/Cargo**: https://doc.rust-lang.org/cargo/reference/resolver.html.
  - "two different versions (e.g. 0.6.5 and 0.7.3) will be resolved and built."
  - A "Version-incompatibility hazards" section covers type mismatches between the versions.
  - Symbol mangling (https://doc.rust-lang.org/rustc/symbol-mangling/v0.html): "Since Rust supports linking multiple crates with the same name, the disambiguator is used to make the name unique across the crate graph."
  - Native-library limit (https://doc.rust-lang.org/cargo/reference/build-scripts.html): "Cargo requires that there is at most one package per links value."
  - That last rule is the same limit OpenBLAS would hit; NumPy avoids it with `scipy_` symbol prefixes.

---

## 3. CPython 3.12 internals

### Init-function lookup uses the last component of `spec.name`

https://github.com/python/cpython/blob/3.12/Python/importdl.c

- `get_encoded_name` (line 40): "Get the short name (substring after last dot)". It encodes the short name to ASCII, otherwise to `punycode` with the prefix `PyInitU`.
- `_PyImport_LoadDynamicModuleWithSpec` (line 96) reads `spec.name` and `spec.origin`, then calls `_PyImport_FindSharedFuncptr(hook_prefix, name_buf, path, fp)`.
- If the symbol is missing, the error is: "dynamic module does not define module export function (%s_%s)".

**Confirmed**: renaming only the top-level package (`numpy.` → `npv01.`) keeps the last component `_multiarray_umath`, so `PyInit__multiarray_umath` is still found.

A module *can* be loaded under a different full name. PEP 489's "Multiple modules in one library" section (https://peps.python.org/pep-0489/) shows `importlib.machinery.ExtensionFileLoader(name, path)` and says "symbolic links ... may be used to install one library under multiple names". The "Export Hook Name" section gives `PyInit_<modulename>`, `PyInitU_<punycode>`, and "For modules with non-ASCII names, single-phase initialization is not supported."

### Module name under each init style

- **Multi-phase init**: `PyModule_FromDefAndSpec2` reads `spec.name` (https://github.com/python/cpython/blob/3.12/Objects/moduleobject.c, `nameobj = PyObject_GetAttrString(spec, "name")`). `__name__` therefore comes from the spec, not from `m_name`.
- **Single-phase init**: the "package context" hack, `_PyImport_ResolveNameWithPackageContext`, at Python/import.c line 716 (https://github.com/python/cpython/blob/3.12/Python/import.c).
  - Its comment: "when the shared library is loaded, the module name is "package.module", but the module calls PyModule_Create*() with just "module" for the name. The shared library loader squirrels away the true name ... and PyModule_Create*() will substitute this (if the name actually matches)."
  - The code: `p = strrchr(PKGCONTEXT, '.'); if (p != NULL && strcmp(name, p+1) == 0) name = PKGCONTEXT;`
  - `_PyImport_SwapPackageContext(newcontext)` is called around the init function in importdl.c ("Package context is needed for single-phase init").
  - Result: a renamed spec name such as `npv01._core._multiarray_umath` is substituted as long as `m_name` equals the last component.

### Extension cache (single-phase modules only)

- `_extensions_cache_get(filename, name)` (import.c line 966) uses the key `hashtable_key_from_2_strings(filename, name, HTSEP)`, so the key is (file path, full module name).
- `import_find_extension` (line 1241) carries the comment "Only single-phase init modules will be in the cache."
- `fix_up_extension` (line 1174) stores `m_copy` and contains the comment "Somebody already imported the module, likely under a different name. XXX this should really not happen."
- **Inference**: a *copied* `.so` at a different path with a different name gets its own cache entry.

### dlopen

- `Python/dynload_shlib.c` calls `dlopen(pathname, dlopenflags)` and `dlsym(handle, funcname)`.
- POSIX (https://pubs.opengroup.org/onlinepubs/9799919799/functions/dlopen.html): "Only a single copy of an executable object file shall be brought into the address space, even if dlopen() is invoked multiple times ... even if different pathnames are used". It also defines `RTLD_LOCAL`: "symbols shall not be made available for relocation processing of any other executable object file."
- **Consequence**: symlinks or hard links to the *same* `.so` share one image, including C static variables. A physical **copy** is a separate object file with its own statics (**inference**). I did not check how glibc or macOS dyld identify a file (device/inode), so that part is **unverified**.

### NumPy guards

- **NumPy 2.4.0** (tag v2.4.0; the guard is absent in v2.3.0), `numpy/_core/src/multiarray/multiarraymodule.c`: https://github.com/numpy/numpy/blob/v2.4.0/numpy/_core/src/multiarray/multiarraymodule.c
  - Line 4904 has `static int module_loaded = 0;`.
  - `_multiarray_umath_exec` raises `ImportError("cannot load module more than once per process")` and links to https://docs.python.org/3/howto/isolating-extensions.html#opt-out-limiting-to-one-module-object-per-process.
  - It declares `{Py_mod_multiple_interpreters, Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED}` (line 5274).
  - It has `.m_size = 0` and multi-phase init via `PyModuleDef_Init`.
  - The flag is a C static, so it is per loaded image. A copied `.so` should not trip it (**inference**; untested).
- **NumPy 1.26.4 and 2.0 through 2.3**: these use single-phase `PyModule_Create(&moduledef)`. `_reload_guard` only *warns*: "The NumPy module was reloaded (imported a second time)" and "NumPy was imported from a Python sub-interpreter but NumPy does not properly support sub-interpreters."
  - 1.26.4: `static int initialized`
  - 2.3.0: `npy_thread_unsafe_state.reload_guard_initialized`

### Module names hard-coded in C strings (the main blocker for renaming)

- `numpy/_core/src/multiarray/npy_static_data.c` (main; same in v2.4.0): `IMPORT_GLOBAL("numpy.exceptions", "AxisError", ...)`, `IMPORT_GLOBAL("numpy._core._exceptions", "_UFuncNoLoopError", ...)`, `"numpy._globals"`, `"numpy._core.printoptions"`, and `INTERN_STRING(numpy, "numpy")`.
- `numpy/_core/code_generators/generate_numpy_api.py` (v2.4.0, lines 65 and 69): `import_array` runs `PyImport_ImportModule("numpy._core._multiarray_umath")`, falling back to `"numpy.core._multiarray_umath"`. This code is compiled **into every downstream extension** (SciPy, scikit-learn, and others), so their `.so` files also hard-code the name `numpy`.
- NumPy 1.26.4 has `"numpy.core._exceptions"` in multiarraymodule.c line 5041.
- `gh api search/code` finds `numpy._core` strings in many more C files: methods.c, descriptor.c, getset.c, dtypemeta.c, ufunc_object.c, scalartypes.c.src, arrayfunction_override.c, strfuncs.c, override.c, funcs.inc.src, and npy_ctypes.h.
- **Inference**: renaming would require patching strings inside the `.so` files. A same-length rename (`numpy` → a 5-character name) would avoid changing string lengths. Alternatively, a `sys.meta_path` alias could redirect `numpy.*` lookups, but that is ambiguous when both versions are loaded.

### Subinterpreters

- PEP 684 (per-interpreter GIL): Final, Python-Version 3.12. https://peps.python.org/pep-0684/
- PEP 734 (`concurrent.interpreters`): Final, Python-Version 3.14, resolved 05-Jun-2025. https://peps.python.org/pep-0734/
- NumPy 2.4.0 declares `Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED`, so subinterpreters are not a route for NumPy.

---

## 4. discuss.python.org threads

1. "Allowing Multiple Versions of Same Python Package in PYTHONPATH" (2019-08-28): https://discuss.python.org/t/allowing-multiple-versions-of-same-python-package-in-pythonpath/2219
   - Proposed the rope-based hashed-rename tool described above.
   - Nathaniel J. Smith: "this will cause tons of bugs to be filed on random packages because of subtle breakage". Thomas Kluyver raised the problem of two NumPys failing each other's `isinstance` checks.
   - Conclusion: skeptical.
2. "Installing multiple versions of a package" (2020-07-28): https://discuss.python.org/t/installing-multiple-versions-of-a-package/4862
   - Brett Cannon: "how are you going to separate the module versions in `sys.modules`..." and "the only way to even consider this is with a working proof-of-concept".
   - Conclusion: rejected as unlikely to be accepted.
3. "Proposal - enable pip to install and manage multiple versions of libraries side by side" (2025-07-02): https://discuss.python.org/t/proposal-enable-pip-to-install-and-manage-multiple-versions-of-libraries-side-by-side/97416
   - Reply: "It also breaks `isinstance()`" (bwoodsend).
   - Steve Dower: the old multi-version install method was dropped as unmanageable, and vendoring is the usual workaround.
   - The original poster withdrew: "I saw the tip of the iceberg and judged too early."

The quotes and attributions in this section come from WebFetch summaries of the threads. They are close to verbatim, but I did not compare them character by character.
