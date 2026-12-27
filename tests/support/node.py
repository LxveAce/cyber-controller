import shutil

import pytest


def require_node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to run this script but was not found on PATH")
    return node
