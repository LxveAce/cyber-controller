"""Updates replace the installation tree. Keep passwords and vault data under
~/.cyber-controller so an update cannot erase them.
"""

from pathlib import Path

import pytest

from src.core.storage import paths
from src.security import physical_key, secure_store, vault, web_auth

HOME_STORE = (Path.home() / ".cyber-controller").resolve()

STORE_ROOTS = [
    (vault, vault._dir),
    (secure_store, secure_store.container_dir),
    (web_auth, paths.root),
    (physical_key, lambda: physical_key._config_path().parent),
]

_IDS = [mod.__name__.rsplit(".", 1)[-1] for mod, _ in STORE_ROOTS]


@pytest.mark.parametrize("module, getter", STORE_ROOTS, ids=_IDS)
def test_store_root_lives_under_home(module, getter):
    root = getter()
    assert isinstance(root, Path), f"{module.__name__} is not a Path"
    resolved = root.resolve()
    assert HOME_STORE in (resolved, *resolved.parents), (
        f"{module.__name__} = {resolved} is not under {HOME_STORE}; "
        "secrets must live in home so updates can't touch them"
    )


def test_stores_sit_outside_the_install_tree():
    import src

    install_tree = Path(src.__file__).resolve().parent.parent
    for module, getter in STORE_ROOTS:
        root = getter().resolve()
        assert install_tree not in (root, *root.parents), (
            f"{module.__name__} = {root} is inside the install tree "
            f"{install_tree}; an update would erase saved passwords"
        )
