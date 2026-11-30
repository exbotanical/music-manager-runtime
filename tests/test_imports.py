import sys

from music_manager_runtime.processes import ChildRegistry, SubprocessRunner, capture

IMPORT_ALL = """
import importlib, os, pkgutil
import music_manager_runtime as package

for module in pkgutil.iter_modules(package.__path__, f"{package.__name__}."):
    importlib.import_module(module.name)
print(len(os.listdir("/proc/self/task")))
"""


def test_importing_every_module_starts_no_thread() -> None:
    result = capture(
        SubprocessRunner(ChildRegistry()), [sys.executable, "-c", IMPORT_ALL]
    )
    assert (result.returncode, result.stdout.split()) == (0, [b"1"])
