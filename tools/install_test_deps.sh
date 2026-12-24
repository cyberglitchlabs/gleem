#!/bin/sh
# Installs the test requirements into the active environment. Extra arguments go to uv.
set -e
cd "$(dirname "$0")/.."
uv pip install "$@" -r requirements_test.txt
# Home Assistant does not pin its indirect libraries as dependencies, so newer ones that it
# cannot use get installed. Go back to the versions that this release was built with.
constraints=$(python -c "import homeassistant; print(homeassistant.__path__[0])")/package_constraints.txt
uv pip install "$@" -r requirements_test.txt -c "$constraints"
