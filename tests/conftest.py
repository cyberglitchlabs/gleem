"""Test setup."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))


@pytest.fixture(autouse=True)
def setup(enable_custom_integrations, socket_enabled):
    """Load the integration from this repository and allow local sockets."""
    import custom_components

    ours = str(ROOT / "custom_components")
    if ours not in custom_components.__path__:
        custom_components.__path__.insert(0, ours)
