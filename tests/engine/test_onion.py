"""Onion grammar: per-installer parsers, reserved options, normalized cache keys."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from packaging.version import Version

from davos.core.exceptions import OnionArgumentError, OnionParserError
from davos.core.installers.sources import parse_direct
from davos.core.onion import Onion, SmuggleRequest
from davos.core.parsers import PINNED_VERSIONS, RESERVED_OPTIONS, get_parser
from davos.core.regexps import smuggle_statement_regex

from .helpers import installer_version


def test_parse_pip_basic():
    o = Onion.parse("# pip: tabulate==0.9.0")
    assert (o.installer, o.requirement, o.install_name, o.version_spec, o.is_editable) == (
        "pip",
        "tabulate==0.9.0",
        "tabulate",
        "==0.9.0",
        False,
    )
    assert o.option_args() == () and o.cache_key == "pip;tabulate==0.9.0"


@pytest.mark.parametrize("text", ["pip: -v foo==0.0.1", "pip: foo==0.0.1 -v", "pip: --verbose foo==0.0.1"])
def test_cache_key_order_and_form_insensitive(text):
    assert Onion.parse(text).cache_key == "pip;foo==0.0.1;--verbose"


def test_cache_key_resolves_relative_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Onion.parse("pip: ./pkg").cache_key == f"pip;{tmp_path / 'pkg'}"


@pytest.mark.parametrize(
    ("installer", "option"),
    [
        ("pip", "-t /x"),
        ("pip", "--target=/x"),
        ("pip", "--user"),
        ("pip", "--root /x"),
        ("pip", "--prefix /x"),
        ("pip", "--src /x"),
        ("pip", "--python /x"),
        ("pip", "--dry-run"),
        ("pip", "--report r.json"),
        ("pip", "-r req.txt"),
        ("pip", "--platform any"),
        ("uv", "--system"),
        ("uv", "-p /x"),
        ("uv", "--target /x"),
        ("uv", "--prefix /x"),
        ("uv", "--user"),
        ("uv", "--dry-run"),
        ("uv", "--output-format json"),
        ("uv", "-r req.txt"),
        ("conda", "-n base"),
        ("conda", "-p /x"),
        ("conda", "--dry-run"),
        ("conda", "--json"),
        ("conda", "-f env.yml"),
        ("conda", "--revision 1"),
        ("conda", "--shortcuts-only spyder"),
        ("mamba", "--shortcuts"),
        ("conda", "--download-only"),
        ("mamba", "-r /x"),
        ("mamba", "--json"),
        ("mamba", "--relocate-prefix /x"),
    ],
)
def test_reserved_options_rejected(installer, option):
    with pytest.raises(OnionArgumentError, match="is reserved by davos"):
        Onion.parse(f"{installer}: {option} tabulate")


@pytest.mark.parametrize(
    ("text", "installer", "args"),
    [
        ("uv: --no-deps tabulate==0.9.0", "uv", ("--no-deps",)),
        ("conda: -c conda-forge tabulate=0.9.0", "conda", ("--channel", "conda-forge")),
        ("conda: -y tabulate", "conda", ()),
        ("mamba: tabulate", "mamba", ()),
    ],
)
def test_other_installers(text, installer, args):
    o = Onion.parse(text)
    assert (o.installer, o.option_args()) == (installer, args)


def test_uv_rejects_options_uv_lacks():
    with pytest.raises(OnionArgumentError, match="Unrecognized arguments: --no-input"):
        Onion.parse("uv: --no-input tabulate")


def test_single_requirement_only():
    with pytest.raises(OnionArgumentError, match="Unrecognized arguments: b"):
        Onion.parse("pip: a b")


def test_editable_vcs_split():
    o = Onion.parse("pip: -e git+https://github.com/ContextLab/hypertools.git@564c1d4#egg=hypertools")
    assert (o.is_editable, o.install_name, o.version_spec) == (
        True,
        "git+https://github.com/ContextLab/hypertools.git#egg=hypertools",
        "@564c1d4",
    )


def test_bare():
    o = Onion.bare("yaml")
    assert (o.installer, o.requirement, o.cache_key) == ("pip", "yaml", "pip;yaml")


@pytest.mark.parametrize("inst", ["uv", "mamba"])
def test_regex_matches_new_installers(inst):
    m = smuggle_statement_regex.match(f"smuggle foo  # {inst}: foo==1")
    assert m.group("ONION") == f"# {inst}: foo==1"


# The release that added each accepted option that some earlier release lacks, found by running the
# `install --help` of the real releases: uv from 0.5.0 (PyPI), conda from 24.1.1 and mamba from 2.0.0
# (conda-forge) up to `PINNED_VERSIONS`. The release just before each one lacks the option.
ADDED_IN: dict[str, dict[str, str]] = {
    "pip": {},
    "uv": {
        "--build-constraints": "0.5.4",
        "--cert": "0.12.0",
        "--config-settings-package": "0.8.1",
        "--constraints": "0.5.4",
        "--exclude-newer-package": "0.8.4",
        "--excludes": "0.9.8",
        "--fork-strategy": "0.5.9",
        "--managed-python": "0.6.8",
        "--no-editable": "0.11.12",
        "--no-editable-package": "0.11.17",
        "--no-managed-python": "0.6.8",
        "--no-sources-package": "0.9.26",
        "--no-verify-hashes": "0.5.3",
        "--overrides": "0.5.4",
        "--prerelease-package": "0.12.1",
        "--require-build-hashes": "0.13.0",
        "--system-certs": "0.11.0",
        "--tls-ca-store": "0.13.17",
        "--torch-backend": "0.6.9",
    },
    "conda": {
        "--env-spec": "26.3.1",
        "--environment-specifier": "26.3.1",
        "--exclude-newer": "26.9.0",
        "--format": "26.5.0",
        "--no-repodata-use-shards": "26.5.0",
        "--override-frozen": "25.5.0",
        "--repodata-use-shards": "26.5.0",
    },
    "mamba": {
        "--copy": "2.0.1",
        "--exclude-newer": "2.10.0",
        "--exclude-newer-package": "2.10.0",
        "--mamba-repodata-parsing": "2.9.0",
        "--no-mamba-repodata-parsing": "2.9.0",
        "--run-link-scripts": "2.9.0",
        "--skip-run-link-scripts": "2.9.0",
        "--use-uv": "2.2.0",
    },
}


@pytest.mark.parametrize("tool", ["pip", "uv", "conda", "mamba"])
def test_parser_options_exist_in_real_tool(tool, real_help_options: Callable[[str], set[str]]):
    """davos never accepts an option the tool lacks, except one that a later release of the tool added (review 13,
    M1): the installed tool may be older than the release davos's option table follows, never the other way round."""
    real = real_help_options(tool)
    accepted = get_parser(tool).long_option_strings()
    version = installer_version(tool)
    assert version is not None
    # an ADDED_IN entry can't excuse an option that the pinned release lacks, or one davos doesn't accept
    assert set(ADDED_IN[tool]) <= accepted
    assert all(Version(added) <= Version(PINNED_VERSIONS[tool]) for added in ADDED_IN[tool].values())
    newer = {opt: added for opt, added in ADDED_IN[tool].items() if Version(version) < Version(added)}
    missing = accepted - real - set(newer)
    assert not missing, f"{tool} {version} lacks options davos accepts, and no later release added them: {missing}"
    # an entry that is too late would hide a real gap: the installed tool must lack what it is too old for
    assert not set(newer) & real, f"{tool} {version} already has options that ADDED_IN says came later: {newer}"
    if installer_version(tool) == PINNED_VERSIONS[tool]:
        reserved = {opt for opt in RESERVED_OPTIONS[tool] if opt.startswith("--")}
        assert real - accepted - reserved - {"--help", "--version"} == set()


# ---- beyond the brief: arity, option forms, and cache-key details ----


def test_options_never_swallow_the_requirement():
    for tool, flag in [("pip", "--no-deps"), ("uv", "--no-deps"), ("conda", "--no-deps"), ("mamba", "--no-deps")]:
        o = Onion.parse(f"{tool}: {flag} tabulate")
        assert o.requirement == "tabulate" and o.option_args() == (flag,)


def test_value_and_repeatable_options():
    o = Onion.parse("pip: --extra-index-url https://a/simple --extra-index-url=https://b/simple tabulate")
    assert o.option_args() == ("--extra-index-url", "https://a/simple", "--extra-index-url", "https://b/simple")
    assert o.cache_key == "pip;tabulate;--extra-index-url=https://a/simple;--extra-index-url=https://b/simple"


def test_counted_verbosity_in_pip_and_conda():
    assert Onion.parse("pip: -vv tabulate").option_args() == ("--verbose", "--verbose")
    assert Onion.parse("pip: -q tabulate").option_args() == ("--quiet",)
    assert Onion.parse("pip: -v -q tabulate").option_args() == ()
    assert Onion.parse("conda: -vv tabulate").option_args() == ("--verbose", "--verbose")


def test_cache_key_normalizes_requirement_and_resolves_option_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert Onion.parse("pip: 'tabulate[widechars]>=0.8,<0.10'").cache_key == "pip;tabulate[widechars]<0.10,>=0.8"
    assert Onion.parse("pip: -c cons.txt tabulate").cache_key == f"pip;tabulate;--constraint={tmp_path / 'cons.txt'}"
    assert Onion.parse("conda: tabulate=0.9.0").cache_key == "conda;tabulate=0.9.0"


def test_editable_is_part_of_the_cache_key():
    assert Onion.parse("pip: -e ./x").cache_key != Onion.parse("pip: ./x").cache_key


def test_missing_requirement():
    for text in ("pip: -v", "conda: -c conda-forge", "mamba: -v"):
        with pytest.raises(OnionArgumentError, match="must specify a package name"):
            Onion.parse(text)


def test_unknown_installer():
    with pytest.raises(OnionParserError, match="Unsupported installer"):
        Onion.parse("npm: left-pad")


def test_reserved_options_cover_every_table_entry():
    assert set(RESERVED_OPTIONS) == {"pip", "uv", "conda", "mamba"}
    assert "--update-all" not in RESERVED_OPTIONS["mamba"]  # mamba 2.9.0 has no --update-all (F23)
    for installer, reserved in RESERVED_OPTIONS.items():
        assert not reserved.keys() & get_parser(installer).long_option_strings()


def test_smuggle_request_top_name():
    req = SmuggleRequest("a.b.c", Onion.bare("a.b.c"), top_level=True)
    assert req.top_name == "a"


def test_onion_is_frozen_and_hashable():
    o = Onion.parse("pip: tabulate")
    with pytest.raises(AttributeError):
        o.requirement = "x"  # type: ignore[misc]
    assert hash(o) == hash(Onion.parse("pip: tabulate"))


# ---- bypass routes around the reserved options (review fix round 1) ----


@pytest.mark.parametrize(
    "text",
    [
        "pip: -- --target=/x",
        'pip: "--user"',
        "pip: '--user'",
        "uv: -- --system",
        "conda: -- --prefix=/x",
        "mamba: -- -n base",
        "pip: -e=--target=/x",
        "pip: -e --target=/x",
        "uv: -e '--system'",
        "pip: --extra-index-url=--system tabulate",
        "uv: --index=-x tabulate",
        "conda: -c=--prefix tabulate",
    ],
)
def test_option_like_requirements_and_values_rejected(text):
    with pytest.raises(OnionArgumentError):
        Onion.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "pip: -vt /x tabulate",
        "pip: -vt/x tabulate",
        "conda: -yn base tabulate",
        "conda: -yqn base tabulate",
        "conda: -yp /x tabulate",
        "uv: -np /x tabulate",
        "mamba: -yn base tabulate",
    ],
)
def test_short_option_clusters_reach_reserved_options(text):
    with pytest.raises(OnionArgumentError, match="is reserved by davos"):
        Onion.parse(text)


@pytest.mark.parametrize(
    "text",
    ["pip: --tar /x tabulate", "pip: --us tabulate", "uv: --sys tabulate", "conda: --pre /x tabulate", "mamba: --pref /x tabulate"],
)
def test_abbreviated_options_rejected(text):
    with pytest.raises(OnionArgumentError):
        Onion.parse(text)


@pytest.mark.parametrize(
    ("text", "option"),
    [
        ("uv: --config-file x.toml tabulate", "--config-file"),
        ("conda: --console json tabulate", "--console"),
        ("pip: --only-deps tabulate", "--only-deps"),
    ],
)
def test_more_reserved_options(text, option):
    with pytest.raises(OnionArgumentError, match=f"'{option}' is reserved by davos"):
        Onion.parse(text)


def test_cache_key_keeps_value_order_of_repeated_options():
    a = Onion.parse("uv: --index https://a/simple --index https://b/simple tabulate")
    b = Onion.parse("uv: --index https://b/simple --index https://a/simple tabulate")
    assert a.cache_key == "uv;tabulate;--index=https://a/simple;--index=https://b/simple"
    assert a.cache_key != b.cache_key
    # different options are still order-insensitive
    assert (
        Onion.parse("uv: --no-deps -U tabulate").cache_key == Onion.parse("uv: -U --no-deps tabulate").cache_key
    )


URL = "git+https://github.com/org/pkg@8b2168b6"


@pytest.mark.parametrize("installer", ["pip", "uv"])
@pytest.mark.parametrize(("text", "requirement"), [
    (f"pkg[x] @ {URL}", f"pkg[x] @ {URL}"),
    (f"'pkg[x] @ {URL}'", f"pkg[x] @ {URL}"),
    (f'"pkg[x]@{URL}"', f"pkg[x] @ {URL}"),
    (f"pkg[x, y]@ {URL}#subdirectory=a/b", f"pkg[x,y] @ {URL}#subdirectory=a/b"),
    ("pkg @ https://h.org/pkg-1-py3-none-any.whl", "pkg @ https://h.org/pkg-1-py3-none-any.whl"),
    (f"pkg @ {URL} ; python_version >= '3.8'", f'pkg @ {URL} ; python_version >= "3.8"'),
    (f"""'pkg @ {URL} ; python_version >= "3.8" and os_name != "x"'""",
     f'pkg @ {URL} ; python_version >= "3.8" and os_name != "x"'),
])
def test_direct_reference(installer, text, requirement):
    """R24-M1: one requirement however it is spaced and quoted, with options on both sides."""
    for onion in (f"{installer}: {text}", f"{installer}: --no-index {text} -f here"):
        o = Onion.parse(onion)
        assert (o.requirement, o.install_name, o.is_editable) == (requirement, "pkg", False)
        assert o.version_spec == requirement.partition(" ")[2]
    assert dict(o.options) == {"no_index": True, "find_links": ("here",)}
    assert Onion.parse(f"{installer}: {text}").cache_key == Onion.parse(f"{installer}: {requirement}").cache_key
    editable = Onion.parse(f"{installer}: -e {text} --no-deps")
    assert (editable.requirement, editable.is_editable) == (requirement, True) and editable.options["no_deps"]


@pytest.mark.parametrize("installer", ["pip", "uv"])
def test_direct_reference_without_spaces(installer):
    """It is one argument already, and stays as it is."""
    o = Onion.parse(f"{installer}: pkg[x]@{URL} --no-deps")
    assert o.requirement == f"pkg[x]@{URL}" and o.options["no_deps"]
    direct = parse_direct(o.requirement)
    assert direct is not None and (direct.name, direct.extras, direct.ref) == ("pkg", ("x",), "8b2168b6")


@pytest.mark.parametrize(("text", "option", "value"), [
    ("conda: -c user@chan:x numpy", "channel", ("user@chan:x",)),
    ("mamba: numpy -c user@host:8080/chan", "channel", ("user@host:8080/chan",)),
    ("conda: -c 'user@chan:x' numpy", "channel", ("'user@chan:x'",)),
    ("pip: --proxy user@proxy.example.com:8080 numpy", "proxy", "user@proxy.example.com:8080"),
])
def test_option_value_that_looks_like_a_direct_reference(text, option, value):
    """R25-M3: a channel or proxy with a user name isn't `<name> @ <url>`."""
    o = Onion.parse(text)
    assert (o.requirement, o.options[option]) == ("numpy", value)


def test_direct_reference_after_an_option_value_that_looks_like_one():
    o = Onion.parse(f"pip: --proxy user@proxy.example.com:8080 pkg[x] @ {URL}")
    assert (o.requirement, o.options["proxy"]) == (f"pkg[x] @ {URL}", "user@proxy.example.com:8080")
    for text in (f"pkg @ {URL}", f"pkg@{URL}"):
        with pytest.raises(OnionArgumentError, match="conda can't install '<name> @ <url>'"):
            Onion.parse(f"conda: -c user@chan:x {text}")


@pytest.mark.parametrize(("onion", "message"), [
    (f"pip: 'pkg @ {URL}", "No closing quotation"),
    (f"pip: 'pkg @ {URL}'x", "No closing quotation"),
    (f"uv: 'pkg @ {URL} extra'", "Invalid environment marker: unexpected 'extra' after the URL"),
    (f"pip: pkg @ {URL} extra", "Unrecognized arguments: extra"),
    (f"pip: pkg @ {URL} ; python", "Invalid environment marker"),
    (f"pip: pkg @ {URL} ; python_version < '3'", """The environment marker 'python_version < "3"' is false here"""),
    (f"pip: pkg @ {URL} -t /x", "reserved by davos"),
    (f"conda: pkg[x] @ {URL}", "conda can't install '<name> @ <url>'. Use a 'pip:' or 'uv:' onion comment for it"),
    (f"mamba: 'pkg @ {URL}'", "mamba can't install '<name> @ <url>'"),
])
def test_direct_reference_errors(onion, message):
    with pytest.raises(OnionArgumentError) as e:
        Onion.parse(onion)
    assert message in str(e.value)
