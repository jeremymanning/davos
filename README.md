<div align="center">
  <h1>davos</h1>
  <img src="https://user-images.githubusercontent.com/26118297/116332586-0c6ce080-a7a0-11eb-94ad-0502c96cf8ef.png" width=250/>
  <br>
  <br>
  <a href="https://github.com/ContextLab/davos/actions/workflows/ci-tests.yml">
    <img src="https://github.com/ContextLab/davos/actions/workflows/ci-tests.yml/badge.svg?branch=main" alt="CI Tests">
  </a>
  <!-- <a href="https://github.com/ContextLab/davos/actions/workflows/ci-tests-colab.yml">
    <img src="https://github.com/ContextLab/davos/actions/workflows/ci-tests-colab.yml/badge.svg?branch=main&event=push" alt="CI Tests (Colab)">
  </a> -->
  <a href="https://pypi.org/project/davos/">
    <img src="https://img.shields.io/pypi/pyversions/davos?logo=python&logoColor=white" alt="Python Versions">
  </a>
  <a href="https://pepy.tech/project/davos">
    <img src="https://static.pepy.tech/personalized-badge/davos?period=total&units=international_system&left_color=grey&right_color=blue&left_text=Downloads" alt="PyPI Downloads">
  </a>
  <br>
  <a href="https://arxiv.org/abs/2211.15445">
    <img src="https://img.shields.io/badge/arXiv-2211.15445-b31b1b" alt="link to arXiv paper">
  </a>
  <a href="https://www.codefactor.io/repository/github/contextlab/davos">
    <img src="https://img.shields.io/codefactor/grade/github/ContextLab/davos/main?logo=codefactor&logoColor=brightgreen" alt="code quality (CodeFactor)">
  </a>
  <img src="https://img.shields.io/badge/mypy-type%20checked-blue" alt="mypy: checked">
  <br>
  <a href="https://github.com/ContextLab/davos/blob/main/LICENSE">
    <img src="https://img.shields.io/github/license/ContextLab/davos" alt="License: MIT">
  </a>
  <br>
  <br>
</div>

> _Someone once told me that the night is dark and full of terrors. And tonight I am no knight. Tonight I am Davos the
smuggler again. Would that you were an onion._
<div align="right">
  &mdash;<a href="https://gameofthrones.fandom.com/wiki/Davos_Seaworth">Ser Davos Seaworth</a>
  <br>
  <a href="https://en.wikipedia.org/wiki/A_Song_of_Ice_and_Fire"><i>A Clash of Kings</i></a> by
  <a href="https://en.wikipedia.org/wiki/George_R._R._Martin">George R. R. Martin</a>
  <br>
</div>

# Introduction

The `davos` library provides Python with an additional keyword: **`smuggle`**.

[The `smuggle` statement](#the-smuggle-statement) works just like the built-in [`import` statement](https://docs.python.org/3/reference/import.html), with two major differences: 
1. You can `smuggle` a package _without installing it first_
2. You can `smuggle` a _specific version_ of a package

Taken together, these two enhancements to `import` provide a powerful system for developing and sharing reproducible code that works across different users and environments.

## Table of contents
- [Table of contents](#table-of-contents)
- [Introduction (↑)](#introduction)
  - [Why would I want an alternative to `import`?](#why-would-i-want-an-alternative-to-import)
  - [Why not use virtual environments, containers, and/or virtual machines instead?](#why-not-use-virtual-environments-containers-andor-virtual-machines-instead)
  - [Quick start](#okay-so-how-do-i-use-this-thing)
- [Installation](#installation)
  - [Latest Stable PyPI Release](#latest-stable-pypi-release)
  - [Latest GitHub Update](#latest-github-update)
  - [Installing in Colaboratory](#installing-in-colaboratory)
- [Overview](#overview)
  - [Smuggling Missing Packages](#smuggling-missing-packages)
  - [Smuggling Specific Package Versions](#smuggling-specific-package-versions)
  - [Use Cases](#use-cases)
    - [Simplify sharing reproducible code & Python environments](#simplify-sharing-reproducible-code--python-environments)
    - [Guarantee your code always uses the latest version, release, or revision](#guarantee-your-code-always-uses-the-latest-version-release-or-revision)
    - [Compare behavior across package versions](#compare-behavior-across-package-versions)
- [User guide](#usage)
  - [The `smuggle` Statement](#the-smuggle-statement)
    - [Syntax](#smuggle-statement-syntax)
    - [Rules](#smuggle-statement-rules)
  - [The Onion Comment](#the-onion-comment)
    - [Syntax](#onion-comment-syntax)
    - [Rules](#onion-comment-rules)
  - [The `davos` Config](#the-davos-config)
    - [Reference](#config-reference)
    - [Top-level Functions](#top-level-functions)
- [How It Works: The `davos` Parser](#how-it-works-the-davos-parser)
- [Additional Notes](#additional-notes)

## Why would I want an alternative to `import`?

In many cases, `smuggle` and `import` do the same thing&mdash;*if you're
running code in the same environment you developed it in*. But what if you want
to share a [Jupyter notebook](https://jupyter.org/) containing your code with
someone else? If the user (i.e., the "someone else" in this example) doesn't
have all of the packages your notebook imports, Python will raise an exception
and the code won't run. It's not a huge deal, of course, but it's inconvenient
(e.g., the user might need to `pip`-install the missing packages, restart their
kernel, re-run the code up to the point it crashed, etc.&mdash;possibly going
through this cycle multiple times until the thing finally runs).

A second (and more subtle) issue arises when the developer (i.e., the person
who *wrote* the code) used or assumed different versions of the imported
packages than what the user has installed in their environment. So maybe the
original author was developing and testing their code using `pandas` 1.3.5, but
the user hasn't upgraded their `pandas` installation since 0.25.0. Python will
happily "`import pandas`" in both cases, but any changes across those versions
might change what the developer's code actually does in the user's (different)
environment&mdash;or cause it to fail altogether.

The problem `davos` tries to solve is similar to the idea motivating virtual
environments, containers, and virtual machines: we want a way of replicating
the original developer's environment on the user's machine, to a sufficiently
good approximation that we can be "reasonably confident" that the code will
continue to behave as expected.

When you `smuggle` packages instead of importing them, it guarantees (for
whatever environment the code is running in) that the packages are importable,
even if they hadn't been installed previously. Under the hood, `davos` figures
out whether the package is available, and if not, it uses `pip` to download and
install anything that's missing (including missing dependencies). From that
point, after having automatically handled those sorts of dependency issues,
`smuggle` behaves just like `import`.

The second powerful feature of `davos` comes from another construct, called
"[_onion comments_](#the-onion-comment)." These are like standard Python
comments, but they appear on the same line(s) as `smuggle` statements, and they
are formatted in a particular way. Onion comments provide a way of precisely
controlling how, when, and where packages are installed, how (or if) the system
checks for existing installations, and so on. A key feature is the ability to
specify exactly which version(s) of each package are imported into the current
workspace. When used in this way, `davos` enables authors to guarantee that the
same versions of the packages they developed their code with will also be
imported into the user's workspace at the appropriate times.

## Why not use virtual environments, containers, and/or virtual machines instead?

Psst-- we'll let you in on a little secret: importing `davos` *automatically*
creates a virtual environment for your notebook. However, whereas setting up a
virtual environment is usually left to the user, `davos` handles the pesky
details for you, without you needing to think about them. Any packages you
`smuggle` via `davos` that aren't available in the notebook's original runtime
environment are installed into a new virtual environment. This ensures that
`davos` will not change the runtime environment (e.g., by installing new
packages, changing existing package versions, etc.).

By default, each notebook's virtual environment is stored in a "projects" folder
inside `davos`'s home directory, which is a hidden ".davos" folder inside the
current user's home directory unless the `DAVOS_HOME` environment variable is
set before `davos` is imported (i.e., `$DAVOS_HOME/projects`). The default environment name is computed to
uniquely identify each notebook, according to its filename and path: the
Project's folder is named `<file name>-<digest>`, where `<file name>` is the
notebook's file name without `.ipynb` (with every character other than ASCII
letters, digits, `.`, `_`, and `-` replaced by `_`, cut to 40 characters) and
`<digest>` is the first 16 hexadecimal digits of the SHA-256 of the notebook's
full path (e.g., `/Users/me/My Notebooks/analysis v2.ipynb` gets the folder
`analysis_v2-935967f28d82c633`). Folder names are therefore at most 57 bytes,
however long the path, and the Project's full name is stored in the
`davos-project.json` file inside its folder. A Project with a simple name (e.g.,
`davos.project = "my-project"`) is stored in a folder with that name. A
notebook whose folder was created by `davos` 0.2 keeps using it: `davos` installs
into an `env` folder inside it, and prints one notice that the packages `davos` 0.2
installed in its `lib` folder are not used and can be deleted. These
environments (called "Projects") are created the first time a package needs to
be installed, not when `davos` is imported. `davos` installs smuggled packages
only into the active Project; `davos` itself is the one package installed
outside of the Project. However, a notebook's virtual environment may be customized by setting
`davos.project` to any string that can be used as a valid folder name in the
user's operating system and contains no `:` or `\`. This is useful for multi-notebook projects that share
dependencies (without needing to duplicate each package installation for each
notebook).

Child processes that run the same Python (e.g., `joblib` workers started with
`n_jobs=2`, `multiprocessing`, or `!python script.py`) see the active Project's
packages too. `pip`, `conda`, and `mamba` commands run from a notebook (e.g.,
`%pip install`) don't, and work on the runtime environment as usual.

If you prefer, you can also disable `davos`'s virtual environment
infrastructure by setting `davos.project` to `None`. Doing so will cause any
packages installed by `davos` to affect the notebook's runtime environment, so
`davos` asks for permission first: it issues a warning and then asks for
confirmation (`[y/N]`, defaulting to "no") before installing anything outside of
a Project. When no one can answer the prompt (e.g., in non-interactive mode),
the answer is "no" and `davos` raises an error instead of installing. To give
permission ahead of time, set `davos.config.allow_outside_project = True` or set
the environment variable `DAVOS_ALLOW_OUTSIDE_PROJECT` to `1`, `true`, or `yes`
(case-insensitive). Installing into the runtime environment can lead to
unintended consequences for other code that shares it. `davos` never installs
packages into your per-user `site-packages` directory (where `pip install --user`
puts them) and never changes the ones there: if you don't have permission to
write to the runtime environment, or installing would change a package in that
directory, `davos` raises an error and installs nothing. That said, `davos` also
works great when used inside of (standard) virtual environments, containers,
and virtual machines.

There are a few additional specific advantages to `davos` that go beyond more
typical virtual environments, containers, and/or virtual machines. The main
advantage is that `davos` is very lightweight: importing `davos` into a
notebook-based environment unlocks all of its functionality without needing to
install, set up, and learn how to use additional stuff. There is none of the
typical overhead of setting up a new virtual environment (or container, virtual
machine, etc.), installing third-party tools, writing and sharing configuration
files, and so on. All of your code *and its dependencies* may be contained in a
single notebook file.

## Okay... so how do I use this thing?

To turn a standard [Jupyter (IPython) notebook](https://jupyter.org/), including a [Google Colaboratory notebook](https://colab.research.google.com), into a `davos`-enhanced notebook, just add two lines to the first cell:
```python
%pip install davos
import davos
```

This will enable the `smuggle` keyword in your notebook environment.  Then you can do things like:

```python
# pip-install numpy v1.23.1, if needed
smuggle numpy as np    # pip: numpy==1.23.1

# the smuggled package is fully imported and usable
arr = np.arange(15).reshape(3, 5)

# and the onion comment guarantees the desired version!
assert np.__version__ == '1.23.1'
```

Interested? Curious? Intrigued? Check out the table of contents for more
details! You may also want to check out our [paper](paper/main.pdf) for more
formal descriptions and explanations.

## Installation
### Latest Stable PyPI Release
[![](https://img.shields.io/pypi/v/davos?label=PyPI&logo=pypi)](https://pypi.org/project/davos/)
[![](https://img.shields.io/pypi/status/davos)](https://pypi.org/project/davos/)
[![](https://img.shields.io/pypi/format/davos)](https://pypi.org/project/davos/)
```sh
pip install davos
```


### Latest GitHub Update
[![](https://img.shields.io/github/commits-since/ContextLab/davos/latest)](https://github.com/ContextLab/davos/releases)
[![](https://img.shields.io/github/last-commit/ContextLab/davos?logo=git&logoColor=white)](https://github.com/ContextLab/davos/commits/main)
[![](https://img.shields.io/github/release-date/ContextLab/davos?label=last%20release)](https://github.com/ContextLab/davos/releases/latest)

```sh
pip install git+https://github.com/ContextLab/davos.git
```


### Installing in Colaboratory
To install `davos` in [Google Colab](https://colab.research.google.com/), add a new cell to the top of your notebook with a
percentage sign (`%`) followed by one of the commands above (e.g., `%pip install davos`). You'll likely also want to `import davos`,
which enables the `smuggle` syntax.  Run the cell to install `davos` on the runtime virtual machine.

**Note**: restarting the Colab runtime does not affect installed packages. However, if the runtime is "factory reset"
or disconnected due to reaching its idle timeout limit, you'll need to rerun the cell to reinstall `davos` on the fresh
VM instance.


## Overview
The primary way to use `davos` is via [the `smuggle` statement](#the-smuggle-statement), which is made available
simply by running `import davos`. Like
[the built-in `import` statement](https://docs.python.org/3/reference/import.html), the `smuggle` statement is used to
load packages, modules, and other objects into the current namespace. The main difference between the two is in how
they handle missing packages and specific package versions.


### Smuggling Missing Packages
`import` requires that packages be installed _before_ the start of the interpreter session. Trying to `import` a package
that can't be found locally will throw a
[`ModuleNotFoundError`](https://docs.python.org/3/library/exceptions.html#ModuleNotFoundError), and you'll have to
install the package from the command line, restart the Python interpreter to make the new package importable, and rerun
your code in full in order to use it.

**The `smuggle` statement, however, can handle missing packages on the fly**. If you `smuggle` a package that isn't
installed locally, `davos` will install it for you, make its contents available to Python's
[import machinery](https://docs.python.org/3/reference/import.html), and load it into the namespace for immediate use.
You can control _how_ `davos` installs missing packages by adding a special type of inline comment called an
["onion" comment](#the-onion-comment) next to a `smuggle` statement.


### Smuggling Specific Package Versions
One simple but powerful use for [onion comments](#the-onion-comment) is making `smuggle` statements _version-sensitive_.

Python doesn't provide a native, viable way to ensure a third-party package imported at runtime matches a specific
version or satisfies a particular [version constraint](https://www.python.org/dev/peps/pep-0440/#version-specifiers).
Many packages expose their version info via a top-level `__version__` attribute (see
[PEP 396](https://www.python.org/dev/peps/pep-0396/)), and certain tools (such as the standard library's
[`importlib.metadata`](https://docs.python.org/3/library/importlib.metadata.html) and
[`setuptools`](https://setuptools.readthedocs.io/en/latest/index.html)'s
[`pkg_resources`](https://setuptools.readthedocs.io/en/latest/pkg_resources.html)) attempt to parse version info from
installed distributions. However, using these to constrain imported packages would require writing extra code to compare
version strings and _still_ manually installing the desired version and restarting the interpreter any time an
invalid version is caught.

Additionally, for packages installed through a version control system (e.g., [git](https://git-scm.com/)), this would be
insensitive to differences between revisions (e.g., commits) within the same semantic version.

**`davos` solves these issues** by allowing you to specify a specific version or set of acceptable versions for each
smuggled package. To do this, simply provide a
[version specifier](https://www.python.org/dev/peps/pep-0440/#version-specifiers) in an
[onion comment](#the-onion-comment) next to the `smuggle` statement:
```python
smuggle numpy as np              # pip: numpy==1.23.1
from pandas smuggle DataFrame    # pip: pandas>=1.0,<2.0
```
In this example, the first line will load [`numpy`](https://numpy.org/) into the local namespace under the alias "`np`",
just as "`import numpy as np`" would. First, `davos` will check whether `numpy` is installed locally, and if so, whether
the installed version _exactly_ matches `1.23.1`. If `numpy` is not installed, or the installed version is anything
other than `1.23.1`, `davos` will use the specified _installer program_, [`pip`](https://pip.pypa.io/en/stable/), to
install `numpy==1.23.1` before loading the package.

Similarly, the second line will load the "`DataFrame`" object from the [`pandas`](https://pandas.pydata.org/) library,
analogously to "`from pandas import DataFrame`". A local `pandas` version of `1.2.1` would be used, but a local version
of `2.1.1` would cause `davos` to install a valid `pandas` version into the notebook's Project (and load that one), as if
you had manually run `pip install "pandas>=1.0,<2.0"` there.

In both cases, the imported versions will fit the constraints specified in their [onion comments](#the-onion-comment),
and the next time `numpy` or `pandas` is smuggled with the same constraints, valid local installations will be found.

You can also force the state of a smuggled package to match a specific VCS ref (branch, revision, tag, release, etc.).
For example:
```python
smuggle hypertools as hyp    # pip: git+https://github.com/ContextLab/hypertools.git@98a3d80
```
will load [`hypertools`](https://hypertools.readthedocs.io/en/latest/) (aliased as "`hyp`"), as the package existed
[on GitHub](https://github.com/ContextLab/hypertools), at commit
[98a3d80](https://github.com/ContextLab/hypertools/tree/98a3d80). The general format for VCS references in
[onion comments](#the-onion-comment) follows that of the
[`pip-install`](https://pip.pypa.io/en/stable/topics/vcs-support) command. See the
[notes on smuggling from VCS](#notes-vcs-smuggle) below for additional info.

And with [a few exceptions](#notes-c-extensions), smuggling a specific package version will work _even if the package
has already been imported_!

**Note**: `davos` supports Python 3.11 and later, and [IPython](https://ipython.readthedocs.io/en/stable/) 7.34
through 9.x.


### Use Cases
#### Simplify sharing reproducible code & Python environments
Different versions of the same package can often behave quite differently&mdash;bugs are introduced and fixed, features
are implemented and removed, support for Python versions is added and dropped, etc. Because of this, Python code that is
meant to be _reproducible_ (e.g., tutorials, demos, data analyses) is commonly shared alongside a set of fixed versions
for each package used. And since there is no Python-native way to specify package versions at runtime (see
[above](#smuggling-specific-package-versions)), this typically takes the form of a pre-configured development
environment the end user must build themselves (e.g., a [Docker](https://www.docker.com/) container or
[conda](https://docs.conda.io/en/latest/) environment), which can be cumbersome, slow to set up, resource-intensive, and
confusing for newer users, as well as require shipping both additional specification files _and_ setup instructions
along with your code. And even then, a well-intentioned user may alter the environment in a way that affects your
carefully curated set of pinned packages (such as installing additional packages that trigger dependency updates).

Instead, `davos` allows you to share code with one simple instruction: _just `pip install davos`!_ Replace your `import`
statements with `smuggle` statements, pin package versions in onion comments, and let `davos` take care of the rest.
Beyond its simplicity, this approach ensures your predetermined package versions are in place every time your code is
run.


#### Guarantee your code always uses the latest version, release, or revision
If you want to make sure you're always using the most recent release of a certain package, `davos` makes doing so easy:
```python
smuggle mypkg    # pip: mypkg --upgrade
```
Or if you have an automation designed to test your most recent commit on GitHub:
```python
smuggle mypkg    # pip: git+https://github.com/username/reponame.git
```


#### Compare behavior across package versions
The ability to `smuggle` a specific package version even after a different version has been imported makes `davos` a
useful tool for comparing behavior across multiple versions of the same package, within the same interpreter session:
```python
def test_my_func_unchanged():
    """Regression test for `mypkg.my_func()`"""
    data = list(range(10))

    smuggle mypkg                    # pip: mypkg==0.1
    result1 = mypkg.my_func(data)

    smuggle mypkg                    # pip: mypkg==0.2
    result2 = mypkg.my_func(data)

    smuggle mypkg                    # pip: git+https://github.com/MyOrg/mypkg.git
    result3 = mypkg.my_func(data)

    assert result1 == result2 == result3
```


## Usage
### The `smuggle` Statement
#### <a name="smuggle-statement-syntax"></a>Syntax
The `smuggle` statement is meant to be used in place of
[the built-in `import` statement](https://docs.python.org/3/reference/import.html) and shares
[its syntactic definition](https://docs.python.org/3/reference/simple_stmts.html#the-import-statement), except for
relative and wildcard imports:
```ebnf
smuggle_stmt    ::=  "smuggle" module ["as" identifier] ("," module ["as" identifier])*
                     | "from" module "smuggle" identifier ["as" identifier]
                     ("," identifier ["as" identifier])*
                     | "from" module "smuggle" "(" identifier ["as" identifier]
                     ("," identifier ["as" identifier])* [","] ")"
                     | identifier "=" "smuggle" module
module          ::=  (identifier ".")* identifier
```
<sup>
  <i>
    NB: uses the modified BNF grammar notation described in
    <a href="https://docs.python.org/3/reference">The Python Language Reference</a>,
    <a href="https://docs.python.org/3/reference/introduction.html#notation">here</a>; see
    <a href="https://docs.python.org/3/reference/lexical_analysis.html#identifiers">here</a> for the lexical definition
    of <code>identifier</code>
  </i>
</sup>


In simpler terms, **any valid syntax for `import` is also valid for `smuggle`**, except that `from . smuggle a` and
`from a smuggle *` are syntax errors.

`smuggle` also accepts one form that `import` does not have: `name = smuggle module`. It smuggles one module and binds
it to `name`, exactly as `import module as name` would (so `name = smuggle a.b` binds `name` to the submodule `a.b`,
whereas `smuggle a.b` binds `a`). An onion comment goes in the same place as for any other `smuggle` statement:
```python
np = smuggle numpy        # pip: numpy>=2.1
p = smuggle os.path       # the same as `import os.path as p`
```
The target must be a single identifier, and only one module may be smuggled. `x = smuggle a, b`, `x = smuggle a as b`,
`x.y = smuggle a`, and `a, b = smuggle a` are syntax errors.


#### <a name="smuggle-statement-rules"></a>Rules
- Like `import` statements, `smuggle` statements are whitespace-insensitive, unless a lack of whitespace between two
  tokens would cause them to be interpreted as a different token:
  ```python
  from os.path smuggle dirname, join as opj                       # valid
  from   os   . path   smuggle  dirname    ,join      as   opj    # also valid
  from os.path smuggle dirname, join asopj                        # invalid ("asopj" != "as opj")
  ```
- Any context that would cause an `import` statement _not_ to be executed will have the same effect on a `smuggle`
  statement:
  ```python
  # smuggle matplotlib.pyplot as plt           # not executed
  print('smuggle matplotlib.pyplot as plt')    # not executed
  foo = """
  smuggle matplotlib.pyplot as plt"""          # not executed
  ```
- Because the `davos` parser is less complex than the full Python parser, there are two fairly non-disruptive edge
  cases where an `import` statement would be syntactically valid but a `smuggle` statement would not:
  1. The [exec](https://docs.python.org/3.8/library/functions.html#exec) function
     ```python
     exec('from pathlib import Path')         # executed
     exec('from pathlib smuggle Path')        # raises SyntaxError
     ```
  2. A one-line [compound statement](https://docs.python.org/3.9/reference/compound_stmts.html#compound-statements)
     clause:
     ```python
     if True: import random                   # executed
     if True: smuggle random                  # raises SyntaxError

     while True: import math; break           # executed
     while True: smuggle math; break          # raises SyntaxError

     for _ in range(1): import json           # executed
     for _ in range(1): smuggle json          # raises SyntaxError

     # etc...
     ```
- Like `import` statements, `smuggle` statements bind names in the scope that contains them, so a `smuggle` statement
  inside a function binds a local name (and `smuggle a.b` binds `a`):
  ```python
  # example.ipynb
  import davos


  def import_example():
      import datetime


  def smuggle_example():
      smuggle datetime


  import_example()
  type(datetime)                               # raises NameError

  smuggle_example()
  type(datetime)                               # raises NameError
  ```


### The Onion Comment
An _onion comment_ is a special type of inline comment placed on a line containing a `smuggle` statement. Onion comments
can be used to control how `davos`:
1. determines whether the smuggled package should be installed
2. installs the smuggled package, if necessary

Onion comments are also useful when smuggling a package whose _distribution name_ (i.e., the name
used when installing it) is different from its _top-level module name_ (i.e., the name used when importing it). Take for
example:
```python
from sklearn.decomposition smuggle PCA    # pip: scikit-learn
```
The onion comment here (`# pip: scikit-learn`) tells `davos` that if "`sklearn`" does not exist
locally, the "`scikit-learn`" package should be installed.

#### <a name="onion-comment-syntax"></a>Syntax
Onion comments follow a simple but specific syntax, inspired in part by the
[type comment syntax](https://www.python.org/dev/peps/pep-0484/#type-comments) introduced in
[PEP 484](https://www.python.org/dev/peps/pep-0484). The following is a loose (pseudo-)syntactic definition for an onion
comment:
```ebnf
onion_comment   ::=  "#" installer ":" install_opt* pkg_spec install_opt*
installer       ::=  ("pip" | "uv" | "conda" | "mamba")
pkg_spec        ::=  identifier [version_spec]
```
<sup>
  <i>
    NB: uses the modified BNF grammar notation described in
    <a href="https://docs.python.org/3/reference">The Python Language Reference</a>,
    <a href="https://docs.python.org/3/reference/introduction.html#notation">here</a>; see
    <a href="https://docs.python.org/3/reference/lexical_analysis.html#identifiers">here</a> for the lexical definition
    of <code>identifier</code>
  </i>
</sup>

where `installer` is the program used to install the package; `install_opt` is any option accepted by the installer's
"`install`" command (other than the reserved options listed below); and `version_spec` may be a
[version specifier](https://www.python.org/dev/peps/pep-0440/#version-specifiers) defined by
[PEP 440](https://www.python.org/dev/peps/pep-0440) followed by a
[version string](https://www.python.org/dev/peps/pep-0440/#public-version-identifiers), or an alternative syntax valid
for the given `installer` program. For example, [`pip`](https://pip.pypa.io/en/stable/) uses specific syntaxes for
[local](https://pip.pypa.io/en/stable/cli/pip_install/#local-project-installs),
[editable](https://pip.pypa.io/en/stable/cli/pip_install/#editable-installs), and
[VCS-based](https://pip.pypa.io/en/stable/topics/vcs-support) installation. To request a package's extras together with
a URL, write `name[extra] @ <url>`, with or without quotes (`pip` and `uv` only; after `-e`, `pip` needs to be 25.3 or
later), e.g., `# pip: mypkg[extra] @ git+https://github.com/username/reponame.git@v1.0`. An environment marker may
follow the URL, after a space and a semicolon.

Less formally, **an onion comment simply consists of two parts, separated by a colon**:
1. the name of the installer program (e.g., [`pip`](https://pip.pypa.io/en/stable/))
2. arguments passed to the program's "install" command

Thus, you can essentially think of writing an onion comment as taking the full shell command you would run to install
the package, and replacing "_install_" with "_:_". For instance, the command:
```sh
pip install -I --no-cache-dir numpy==1.23.1 -vvv --timeout 30
```
is easily translated into an onion comment as:
```python
smuggle numpy    # pip: -I --no-cache-dir numpy==1.23.1 -vvv --timeout 30
```

In practice, onion comments are identified as matches for the
[regular expression](https://en.wikipedia.org/wiki/Regular_expression):
```regex
\# *(?:pip|uv|conda|mamba) *: *[^#\n ].*?(?= +\#| *\n| *$)
```

**Installers**: the `installer` may be [`pip`](https://pip.pypa.io/en/stable/), [`uv`](https://docs.astral.sh/uv/),
[`conda`](https://docs.conda.io/en/latest/), or [`mamba`](https://mamba.readthedocs.io/). For example:
```python
smuggle numpy as np    # uv: numpy==1.23.1
smuggle scipy          # mamba: scipy>=1.10
```
A smuggle statement without an onion comment, or with a `pip` onion comment, is installed with `pip`. If an installer
is not available (e.g., `pip` is not installed in a [`uv venv`](https://docs.astral.sh/uv/pip/environments/)), `davos`
issues a warning and installs the package with a fallback installer instead (`pip` &harr; `uv`; `conda` &rarr; `mamba`
&rarr; `pip`; `mamba` &rarr; `conda` &rarr; `pip`). Only the package requirement is passed to the fallback installer, so
an onion comment that includes any installer options does not fall back; `davos` raises an error that lists the
options. If no installer can install the package, `davos` raises an error naming the installers it tried. With a
`conda` or `mamba` installer, `davos` installs into the Project's conda environment when the running Python is a conda
Python and `conda` or `mamba` is available; otherwise Projects are virtual environments.

**Reserved options**: onion comments are parsed against the installer's `install` options. Options that would install
somewhere other than the active Project, that `davos` passes itself, or that would change which packages are named
are rejected with an error when the onion comment is parsed (whether or not a Project is active):

|Installer|Reserved options|
|-|-|
|`pip`|`--user` `-t`/`--target` `--root` `--prefix` `--src` `--python` `--dry-run` `--report` `--only-deps` `-r`/`--requirement` `--requirements-from-script` `--group` `--platform` `--python-version` `--implementation` `--abi`|
|`uv`|`--system` `--user` `-t`/`--target` `--prefix` `-p`/`--python` `--directory` `--project` `--config-file` `--dry-run` `--check` `--output-format` `-r`/`--requirements` `--group` `--python-version` `--python-platform`|
|`conda`|`-n`/`--name` `-p`/`--prefix` `--revision` `--shortcuts-only` `-d`/`--dry-run` `--json` `--download-only` `--console` `--update-all`/`--all` `--only-deps` `-f`/`--file`|
|`mamba`|`-n`/`--name` `-p`/`--prefix` `-r`/`--root-prefix` `--relocate-prefix` `--revision` `--shortcuts` `--dry-run` `--json` `--download-only` `--only-deps` `-f`/`--file` `--platform`|

`davos` runs each installer's dry-run mode (`--dry-run`, which is why that option is reserved) to learn what an install
would change before installing anything.


#### <a name="onion-comment-rules"></a>Rules
- An onion comment must be placed on the same line as a `smuggle` statement; otherwise, it is not parsed:
  ```python
  # assuming the dateutil package is not installed...

  # pip: python-dateutil                       # <-- has no effect
  smuggle dateutil                             # raises InstallerError (no "dateutil" package exists)

  smuggle dateutil                             # raises InstallerError (no "dateutil" package exists)
  # pip: python-dateutil                       # <-- has no effect

  smuggle dateutil    # pip: python-dateutil   # installs "python-dateutil" package, if necessary
  ```
- An onion comment may be followed by unrelated inline comments as long as they are separated by at least one space:
  ```python
  smuggle tqdm    # pip: tqdm>=4.46,<4.60 # this comment is ignored
  smuggle tqdm    # pip: tqdm>=4.46,<4.60            # so is this one
  smuggle tqdm    # pip: tqdm>=4.46,<4.60# but this comment raises OnionArgumentError
  ```
- An onion comment must be the first inline comment immediately following a `smuggle` statement; otherwise, it is not
  parsed:
  ```python
  smuggle numpy    # pip: numpy!=1.19.1        # <-- guarantees smuggled version is *not* v1.19.1
  smuggle numpy    # has no effect -->         # pip: numpy==1.19.1
  ```
  This also allows you to easily "comment out" onion comments:
  ```python
  smuggle numpy    ## pip: numpy!=1.19.1       # <-- has no effect
  ```
- Onion comments are generally whitespace-insensitive, but installer arguments must be separated by at least one space:
  ```python
  from umap smuggle UMAP    # pip: umap-learn --pre -v --no-clean      # valid
  from umap smuggle UMAP#pip:umap-learn --pre     -v    --no-clean     # also valid
  from umap smuggle UMAP    # pip: umap-learn --pre-v--no-clean        # raises OnionArgumentError
  ```
- Onion comments have no effect on standard library modules:
  ```python
  smuggle threading    # pip: threading==9999  # <-- has no effect
  ```
- When smuggling multiple packages with a _single_ `smuggle` statement, an onion comment may be used to refer to the
  **first** package listed:
  ```python
  smuggle nilearn, nibabel, seaborn    # pip: nilearn==0.12.1
  ```
- If multiple _separate_ `smuggle` statements are placed on a single line, an onion comment may be used to refer to the
  **last** statement:
  ```python
  smuggle gensim; smuggle spacy; smuggle nltk    # pip: nltk~=3.5 --pre
  ```
- For multiline `smuggle` statements, an onion comment may be placed on the first line:
  ```python
  from scipy.interpolate smuggle (    # pip: scipy==1.16.3
      interp1d,
      interpn as interp_ndgrid,
      LinearNDInterpolator,
      NearestNDInterpolator,
  )
  ```
  ... or on the last line:
  ```python
  from scipy.interpolate smuggle (interp1d,                  # this comment has no effect
                                  interpn as interp_ndgrid,
                                  LinearNDInterpolator,
                                  NearestNDInterpolator)     # pip: scipy==1.16.3
  ```
  ... or on any line in between:
  ```python
  from scipy.interpolate smuggle (
      interp1d,                       # unrelated comment    # <-- ignored
      interpn as interp_ndgrid,       # pip: scipy==1.16.3   # <-- this version is installed
      LinearNDInterpolator,
      NearestNDInterpolator
  )
  ```
  ... but a statement can have only one:
  ```python
  from scipy.interpolate smuggle (    # pip: scipy==1.16.3
      interp1d,
      interpn as interp_ndgrid,
      LinearNDInterpolator,
      NearestNDInterpolator,
  )    # pip: scipy==1.16.2           # <-- raises OnionParserError
  ```
- The onion comment is intended to describe how a specific smuggled package should be installed if it is not found
  locally, in order to make it available for immediate use. Therefore, installer options that either (A) install
  packages other than the smuggled package and its dependencies (e.g., from a specification file), or (B) cause the
  smuggled package not to be installed, are disallowed. The options listed below will raise an `OnionArgumentError`:
  - `-h`, `--help`
  - `-r`, `--requirement`
  - `-V`, `--version`


### The `davos` Config
The `davos` config object stores options and data that affect how `davos` behaves. After importing `davos`, the config
instance (a singleton) for the current session is available as `davos.config`, and its various fields are accessible as
attributes. The config object exposes a mixture of writable and read-only fields. Most `davos.config` attributes can be
assigned values to control aspects of `davos` behavior, while others are available for inspection but are set and used
internally. Additionally, certain config fields may be writable in some situations but not others (e.g. only if the
importing environment supports a particular feature). Once set, `davos` config options last for the lifetime of the
interpreter (unless updated); however, they do *not* persist across interpreter sessions. A full list of `davos` config
fields is available [below](#config-reference):

#### <a name="config-reference"></a>Reference
| Field | Description | Type | Default | Writable? |
| :---: | --- | :---: | :---: | :---: |
| `active` | Whether or not the `davos` parser should be run on subsequent input (cells, in Jupyter/Colab notebooks). Setting to `True` activates the `davos` parser, enables the `smuggle` keyword, and injects the `smuggle()` function into the user namespace. Setting to `False` deactivates the `davos` parser, disables the `smuggle` keyword, and removes "`smuggle`" from the user namespace (if it holds a reference to the `smuggle()` function). See [How it Works](#how-it-works-the-davos-parser) for more info. | `bool` | `True` | ✅ |
| `allow_outside_project` | If `True`, `davos` may install packages outside of a Project (i.e., into the runtime environment when `davos.project` is `None`) without asking for confirmation. Default is `True` if the environment variable `DAVOS_ALLOW_OUTSIDE_PROJECT` is `1`, `true`, or `yes` (case-insensitive) | `bool` | `False` | ✅ |
| `auto_rerun` | If `True`, when smuggling a previously-imported package that cannot be reloaded (see [Smuggling packages with C-extensions](#notes-c-extensions)) in a notebook with an active Project, `davos` asks the notebook to restart the kernel and rerun the cells up to (and including) the current one, and waits up to `restart_timeout` seconds. Otherwise, the `smuggle` statement raises an error with a note on restarting by hand, and Colab and (with an active Project) the classic Notebook also show a restart button (no button is shown if the kernel was asked to restart and was not restarted in time, or if `davos` cannot write its restart marker in the Project's folder). See [Restarting the kernel](#notes-restart) for the behavior in each environment. | `bool` | `False` | ✅ (**Jupyter notebooks only**) |
| `conda_avail` | Whether `conda` or `mamba` is available | `bool` | N/A | ❌ |
| `confirm_install` | Whether or not `davos` should require user confirmation (`[Y/n]` input, defaulting to "yes") before installing a smuggled package | `bool` | `False` | ✅ |
| `environment` | A label describing the environment into which `davos` was imported. Checked internally to determine which interchangeable implementation functions are used, whether certain config fields are writable, and various other behaviors | `Literal['Python', 'IPython>=7.0', 'Colaboratory']` | N/A | ❌ |
| `ipython_shell` | The global IPython interactive shell instance | [`IPython.core`<br>`.interactiveshell`<br>`.InteractiveShell`](https://ipython.readthedocs.io/en/stable/api/generated/IPython.core.interactiveshell.html#IPython.core.interactiveshell.InteractiveShell) | N/A | ❌ |
| `noninteractive` | Set to `True` to run `davos` in non-interactive mode (all user input and confirmation will be disabled). **NB**:<br>1. Setting to `True` disables `confirm_install` if previously enabled <br>2. If `auto_rerun` is `False` in non-interactive mode, `davos` will throw an error if a smuggled package cannot be reloaded | `bool` | `False` | ✅ (**except in Colaboratory**) |
| `pip_executable` | The path to the `pip` executable used to install smuggled packages. Must be a path (`str` or [`pathlib.Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)) to a real file. Default is programmatically determined from the Python environment, and is `None` if no executable can be found (`davos` then runs `sys.executable -m pip`, or falls back to `uv`). `davos` uses this field only if it has been assigned explicitly | `str` or `None` | `pip` exe path or `None` | ✅ |
| `pip_executable_explicit` | Whether `pip_executable` has been assigned explicitly (and is therefore used to install smuggled packages) | `bool` | `False` | ❌ |
| `project` | The [Project](#why-not-use-virtual-environments-containers-andor-virtual-machines-instead) smuggled packages are installed into. May be set to a `davos.Project`, to a Project's name or the path of a notebook (`str` or `pathlib.Path`), or to `None` to turn Projects off | `davos.Project` or `None` | The notebook's own Project | ✅ |
| `restart_timeout` | How many seconds `davos` waits for the notebook to restart the kernel after asking it to (see `auto_rerun`) before it raises an error with a note on restarting by hand. Must be a number greater than 0 and at most 1,000,000,000 (about 31 years) | `int` or `float` | `30` | ✅ |
| `smuggled` | A cache of packages smuggled during the current interpreter session. Formatted as a `dict` whose keys are package names and values are the onion comments in a normalized form (the installer, the requirement, and the options in sorted order, joined by `;`). Implemented this way so that a change to any of them makes `davos` check the package again, and install it if needed. Emptied when the Project in use is removed (`davos.project.remove()`) | `dict[str, str]` | `{}` | ❌ |
| `suppress_stdout` | If `True`, suppress all unnecessary output issued by both `davos` and the installer program. Useful when smuggling packages that need to install many dependencies and therefore generate extensive output. If the installer program throws an error while output is suppressed, both stdout & stderr will be shown with the traceback | `bool` | `False` | ✅ |

**Removed fields**: `davos.config.conda_env` and `davos.config.conda_envs_dirs` no longer exist, and neither does the
function `davos.core.core.check_conda()` (conda support is described under [Installers](#onion-comment-syntax);
`davos.config.conda_avail` reports whether `conda` or `mamba` is available).

#### <a name="top-level-functions"></a>Top-level Functions
`davos` also provides a convenience function for setting config values:
- **`davos.configure(**kwargs)`**
  Set multiple `davos.config` fields at once by passing values as keyword arguments, e.g.:
  ```python
  import davos
  davos.configure(active=False, noninteractive=True, pip_executable='/usr/bin/pip3')
  ```
  is equivalent to:
  ```python
  import davos
  davos.active = False
  davos.noninteractive = True
  davos.pip_executable = '/usr/bin/pip3'
  ```

## How It Works: The `davos` Parser
Functionally, importing `davos` appears to enable a new Python keyword, "_`smuggle`_". However, `davos` doesn't actually
modify the rules or [reserved keywords](https://docs.python.org/3/reference/lexical_analysis.html#keywords) used by
Python's parser and lexical analyzer in order to do so&mdash;in fact, modifying the Python grammar is not possible at
runtime and would require rebuilding the interpreter. Instead, in [IPython](https://ipython.readthedocs.io/en/stable/)
environments like [Jupyter](https://jupyter.org/) and
[Colaboratory](https://colab.research.google.com/notebooks/intro.ipynb) notebooks, `davos` implements the `smuggle`
keyword via a combination of namespace injections and its own (far simpler) custom parser.

The `smuggle` keyword can be enabled and disabled at will by "activating" and "deactivating" `davos` (see the
[`davos` Config Reference](#config-reference) and [Top-level Functions](#top-level-functions), above). When `davos` is
imported, it is automatically activated by default. Activating `davos` triggers two things:
1. The _`smuggle()` function_ is injected into the `IPython` user namespace
2. The _`davos` parser_ is registered as a
[custom input transformer](https://ipython.readthedocs.io/en/stable/config/inputtransforms.html)

IPython preprocesses all executed code as plain text before it is sent to the Python parser in order to handle
special constructs like [`%magic`](https://ipython.readthedocs.io/en/stable/interactive/magics.html) and
[`!shell`](https://ipython.readthedocs.io/en/stable/interactive/reference.html#system-shell-access) commands. `davos`
hooks into this process to transform `smuggle` statements into syntactically valid Python code. The `davos`
parser uses [this regular expression](https://github.com/ContextLab/davos/blob/main/davos/core/regexps.py) to match each
line of code containing a `smuggle` statement (and, optionally, an onion comment), extracts information from its text,
and replaces it with an assignment: the name the statement binds is assigned the result of a call to the _`smuggle()`
function_ (so, like `import`, a `smuggle` statement inside a function binds a local name, and `smuggle a.b` binds `a`).
Thus, even though the code visible to the user may contain `smuggle` statements, e.g.:
```python
smuggle numpy as np    # pip: numpy>1.16,<=1.24 -vv
```
the code that is actually executed by the Python interpreter will not:
```python
np = smuggle("numpy", 'pip: numpy>1.16,<=1.24 -vv')
```

The `davos` parser can be deactivated at any time, and doing so triggers the opposite actions of activating it:
1. The name "`smuggle`" is deleted from the `IPython` user namespace, *unless it has been overwritten and no longer
   refers to the `smuggle()` function*
2. The `davos` parser input transformer is deregistered.

**Note**: in Jupyter and Colaboratory notebooks, IPython parses and transforms all text in a cell before sending it
to the kernel for execution. This means that importing or activating `davos` will not make the `smuggle` statement
available until the _next_ cell, because all lines in the current cell were transformed before the `davos` parser was
registered. However, _deactivating_ `davos` disables the `smuggle` statement immediately&mdash;although the `davos`
parser will have already replaced all `smuggle` statements with `smuggle()` function calls, removing the function from
the namespace causes them to throw `NameError`.


## Additional Notes
- <a name="notes-reimplement-cli"></a>**Reimplementing installer programs' CLI parsers**

  The `davos` parser extracts info from onion comments by passing them to a (slightly modified) reimplementation of
  their specified installer program's CLI parser. This is somewhat redundant, since the arguments will eventually be
  re-parsed by the _actual_ installer program if the package needs to be installed. However, it affords a number of
  advantages, such as:
  - detecting errors early during the parser phase, before spending any time running code above the line containing the
    `smuggle` statement
  - preventing shell injections in onion comments&mdash;e.g., `#pip: --upgrade numpy && rm -rf /` fails due to the
    `OnionParser`, but would otherwise execute successfully.
  - allowing certain installer arguments to temporarily influence `davos` behavior while smuggling the current package
    (see [Installer options that affect `davos` behavior](#notes-installer-opts) below for specific info)

- <a name="notes-installer-opts"></a>**Installer options that affect `davos` behavior**

  Passing certain options to the installer program via an [onion comment](#the-onion-comment) will also affect the
  corresponding `smuggle` statement in a predictable way:

  - [**`--force-reinstall`**](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-force-reinstall) |
    [**`-I`, `--ignore-installed`**](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-I) |
    [**`-U`, `--upgrade`**](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-U)

    The installer is run, even if the package exists locally. With `--force-reinstall` or `--ignore-installed`, the
    package is always installed; with `--upgrade`, it is installed if a newer version is available

  - [**`--no-input`**](https://pip.pypa.io/en/stable/cli/pip/#cmdoption-no-input)

    Disables input prompts, analogous to temporarily setting `davos.config.noninteractive` to `True`. Overrides the value
    of `davos.config.confirm_install`.

  - [**`--src <dir>`**](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-src) |
    [**`-t`, `--target <dir>`**](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-t)

    Not accepted. These options (and the other reserved options listed under
    [Reserved options](#onion-comment-syntax)) are rejected when the onion comment is parsed, because `davos` installs
    only into the active Project. For an editable install (`-e`), the checkout is created in the Project's `src`
    folder.

- <a name="notes-c-extensions"></a>**Smuggling packages with C-extensions**

  Some Python packages that rely heavily on custom data types implemented via
  [C-extensions](https://docs.python.org/3.9/extending/extending.html) (e.g., `numpy`, `pandas`) dynamically generate
  modules defining various C functions and data structures, and link them to the Python interpreter when they are first
  imported. Depending on how these objects are initialized, they may not be subject to normal garbage collection, and
  persist despite their reference count dropping to zero. This can lead to unexpected errors when reloading the Python
  module that creates them, particularly if their dynamically generated source code has been changed (e.g., because the
  reloaded package is a newer version).

  This can occasionally affect `davos`'s ability to `smuggle` a new version of a package (or dependency) that was
  previously imported. To handle this, `davos` first checks each package it installs against
  [`sys.modules`](https://docs.python.org/3.9/library/sys.html#sys.modules). If a different version has already been
  loaded by the interpreter, `davos` will attempt to replace it with the requested version. If this fails, `davos` will
  restore the old package version _in memory_, while replacing it with the new package version _on disk_. This allows
  subsequent code that uses the non-reloadable module to still execute in most cases, while dependency checks for other
  packages run against the updated version. Then, depending on the value of `davos.config.auto_rerun`, `davos` will
  either automatically restart the interpreter to load the updated package, prompt you to do so, or raise an
  exception.

- <a name="notes-restart"></a>**Restarting the kernel**

  When `davos` finds that a smuggled package cannot replace an already-imported one (see
  [Smuggling packages with C-extensions](#notes-c-extensions)), the `smuggle` statement raises an error. Unless the
  package was imported before `davos` was (in which case the error says what to do instead), a restart of the kernel
  resolves it, provided that the `smuggle` then runs before any code that imports the package again. What `davos` does
  to help depends on where the notebook runs:
  - **JupyterLab 4 and Notebook 7**, with `davos.config.auto_rerun = True` (and an active Project): `davos` prints a note
    and displays a JavaScript output that runs JupyterLab's "restart kernel" command, which asks for confirmation
    first, and then its commands that run the cells up to and including the current one. If `davos` cannot use those
    commands, it restarts the kernel through the Jupyter server's REST API instead, without asking for confirmation. If
    `davos` cannot select the running cell in the notebook, it only runs the "restart kernel" command. This can happen
    if the cell is scrolled out of view and JupyterLab has taken it out of the page (its "Full" windowing mode does), if
    the cell was moved or deleted or its output was collapsed while it was running, or if the `smuggle` was run in a
    code console attached to the notebook's kernel. JupyterLab 4.0 to 4.3 can run these commands only on the current
    notebook, and `davos` cannot make the `smuggle`'s notebook the current one while a JupyterLab dialog is open (e.g.,
    another notebook's restart confirmation): it then waits until the dialog is closed, before the restart and, for up
    to 10 minutes, after it. If the dialog is still open then, only the kernel has been restarted. In these cases, and
    if JupyterLab's commands fail after the restart, the cells are _not_ rerun: the note `davos` printed says
    `davos asked the notebook to restart the kernel and rerun the cells up to this one (needed for <packages>). If the kernel restarts but the cells don't run again, run them yourself.`
    `davos` does not install anything into JupyterLab or the Jupyter server for this. The kernel waits for the restart
    for `davos.config.restart_timeout` seconds (30 by default). If the kernel has not been restarted by then (e.g., the
    confirmation was not answered yet or was cancelled, or the front-end cannot run `davos`'s JavaScript), the error is
    raised with a note saying that the kernel was not restarted in time, and to restart it and then run the `smuggle`
    before any code that imports the package (Kernel > Restart Kernel and Run up to Selected Cell does that if no code
    before the `smuggle` imports it). Once the wait runs out, `davos` does not restart the kernel itself, but a
    confirmation that is still open can still be answered: Restart then restarts the kernel and reruns the cells.
    Without `auto_rerun` (or without an active Project), no button is shown and the error's note reads `Restart the
    kernel, then run this smuggle before any code that imports <package>.` Nothing is installed before the restart, so
    if a cell above the `smuggle` imports the package, rerunning the cells in order raises the same error again.
  - **Classic Notebook**, with `auto_rerun = True` (and an active Project): `davos` restarts the kernel and reruns the
    cells up to and including the current one. If the kernel has not been restarted within `restart_timeout` seconds,
    the error is raised with the same note as in JupyterLab (the note names that menu item as JupyterLab's and Notebook
    7's: the classic Notebook's Kernel menu has no such item). Without `auto_rerun`, a "Restart Kernel and Rerun
    Cells" button is displayed (the error is raised right away, without waiting for a click), and the error's
    note reads as in JupyterLab without `auto_rerun`. The button restarts the kernel and reruns the cells up to and
    including the current one. Without an active Project (or if `davos` cannot write its restart marker in the
    Project's folder, which it warns about), `davos` neither restarts the kernel nor displays a button, and the
    error's note reads as in JupyterLab without `auto_rerun`.
  - **Colaboratory**: `auto_rerun` cannot be set to `True`. `davos` displays Colab's own warning that the package was
    previously imported, with Colab's restart button (labelled by Colab), and the error's last line reads `Restart the
    session (Runtime > Restart session), then run this smuggle before any code that imports <package>.` Nothing is
    installed before the restart, so if a cell above the `smuggle` imports the package, rerunning the cells in order
    raises the same error again. After the restart, a `smuggle` that runs before any code that imports the package
    loads the smuggled version from the Project (installing it first if needed), and the cells that import the package
    after it get that version too.
  - **VS Code and PyCharm**: `davos` cannot restart these notebooks' kernels, and neither shows a button nor waits.
    The error's note reads `Restart the kernel (in VS Code: the notebook toolbar's Restart button), then run this
    smuggle before any code that imports <package>.` (or `in PyCharm`). As in Jupyter, rerunning the cells in order
    raises the same error again if a cell above the `smuggle` imports the package.

  In Jupyter with an active Project, when the kernel is restarted after the error (by `davos` with `auto_rerun = True`,
  by the Classic Notebook's button, or by hand, also after `restart_timeout` ran out) and the rerun cells cause the same
  conflict again (e.g., a cell above, or an earlier line of the `smuggle`'s own cell, imports the old version of the
  package), `davos` does not ask for another restart or display another button. Its note reads `Restarting the kernel
  did not resolve this conflict: code that runs before this smuggle (in a cell above, or earlier in this cell) imports
  the old version again. Change that code so this smuggle runs first, then restart the kernel and run the cells again.`
  A cell that catches the error and goes on to other conflicts before the kernel is restarted adds them to the same
  restart: after it, each of them that comes back gets this note, and none of them asks for another restart. After the
  cell that gave this note has finished, running a cell that causes the same conflict again is handled as a new conflict
  (e.g., after the code before the `smuggle` was changed), unless the conflict had already got this note before that
  restart: then it gets this note for the rest of the kernel session.

- <a name="notes-from-reload"></a>**_`from` ... `import` ..._ statements and reloading modules**

  The Python docs for [`importlib.reload()`](https://docs.python.org/3/library/importlib.html#importlib.reload) include
  the following caveat:
  > If a module imports objects from another module using
  > [`from`](https://docs.python.org/3/reference/simple_stmts.html#from) …
  > [`import`](https://docs.python.org/3/reference/simple_stmts.html#import) …, calling
  > [`reload()`](https://docs.python.org/3/library/importlib.html#importlib.reload) for the other module does
  > not redefine the objects imported from it — one way around this is to re-execute the `from` statement, another is to
  > use `import` and qualified names (_module.name_) instead.

  The same applies to smuggling packages or modules from which objects have already been loaded. If object _`name`_ from
  module _`module`_ was loaded using either _`from module import name`_ or _`from module smuggle name`_, subsequently
  running _`smuggle module    # pip: module --upgrade`_ will in fact install and load an upgraded version of _`module`_, but the
  _`name`_ object will still be that of the old version! To fix this, you can simply run _`from module smuggle
  name`_ either in lieu of or after _`smuggle module`_.


- <a name="notes-vcs-smuggle"></a>**Smuggling packages from version control systems**

  Two commits of a package often have the same version number. So if an onion comment names a repository or another URL,
  `davos` compares the commit or archive it asks for with the one the installed package came from, which `pip` and `uv`
  record. If they are the same, nothing is installed. Otherwise (also if nothing is recorded, e.g., for a package
  installed from PyPI), the one asked for is installed into the Project. If another copy of the package was already
  imported, `davos` raises an `ImportedPackageConflictError` instead, as for another version. A commit ID is compared
  without network access. For a branch or tag, `davos` asks the repository which commit it names now; running the same
  `smuggle` statement again in the same interpreter session doesn't ask again. With `pip`, a local directory and an
  editable install (`-e`) are installed again in each new session.

[comment]: <> (- As with _all_ code, you should use caution when running Python code containing `smuggle` statements that was not written by you or someone you know. )
