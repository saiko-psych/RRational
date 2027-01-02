"""PyInstaller recipe for the standalone Inspector.

Usage: uv run pyinstaller inspector.spec --noconfirm --clean
Output: dist/RRational-Inspector/ (macOS: dist/RRational-Inspector.app)

Check the result with: RRational-Inspector --self-test
"""

import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

NAME = "RRational-Inspector"
ASSETS = "src/rrational/inspector/assets"

a = Analysis(
    ["src/rrational/inspector/__main__.py"],
    pathex=["src"],
    datas=[
        *collect_data_files("rrational", includes=["inspector/assets/*"]),
        *collect_data_files("neurokit2"),
        # The About dialog and the reports read the versions from here
        *copy_metadata("rrational"),
        *copy_metadata("neurokit2"),
    ],
    # Many modules are imported only when a function needs them
    hiddenimports=[
        *collect_submodules("rrational.inspector"),
        *collect_submodules("rrational.analysis"),
        *collect_submodules("rrational.cleaning"),
        *collect_submodules("rrational.io"),
        *collect_submodules("rrational.prep"),
    ],
    # Only used by the Streamlit app; pyarrow alone is 130 MB
    excludes=["streamlit", "pyarrow", "tkinter", "PyQt5", "PyQt6"],
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name=NAME,
    console=False,
    icon=None if sys.platform == "linux" else f"{ASSETS}/icon.ico",
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if sys.platform == "darwin":
    from importlib.metadata import version

    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=f"{ASSETS}/icon.ico",
        bundle_identifier="io.github.saiko-psych.rrational-inspector",
        version=version("rrational"),
    )
