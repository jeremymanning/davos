from importlib import metadata
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

def test_version():
    assert metadata.version("davos") == "0.3.0.dev0"

def test_requires_python_and_runtime_deps():
    md = metadata.metadata("davos")
    assert md["Requires-Python"] == ">=3.11"
    assert [r for r in metadata.requires("davos") if "extra ==" not in r] == ["packaging"]

def test_classifiers():
    cls = metadata.metadata("davos").get_all("Classifier")
    for minor in range(11, 16):
        assert f"Programming Language :: Python :: 3.{minor}" in cls
    assert not any(f"Python :: 3.{m}" in c for c in cls for m in range(6, 11))

def test_legacy_files_removed():
    assert not (REPO / "setup.cfg").exists()
    assert not (REPO / "davos/implementations/ipython_pre7.py").exists()
    assert not (REPO / "tests/test_ipython_pre7.ipynb").exists()
