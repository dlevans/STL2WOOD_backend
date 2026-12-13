# PyInstaller spec for the STL2WOOD desktop build.
# Build:  (copy the built frontend, frontend/dist, to ./web first)
#         pyinstaller stl2wood.spec --noconfirm      -> dist/STL2WOOD/STL2WOOD.exe
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hiddenimports = [("web", "web")], [], []
for pkg in ("trimesh", "ezdxf", "reportlab", "shapely", "fast_simplification", "rtree", "networkx", "manifold3d", "mapbox_earcut"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h
hiddenimports += collect_submodules("uvicorn") + ["multipart", "python_multipart", "lxml.etree", "PIL.Image"]

a = Analysis(["launcher.py"], pathex=["."], datas=datas, binaries=binaries, hiddenimports=hiddenimports,
             excludes=["tkinter", "matplotlib", "IPython", "pytest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="STL2WOOD", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="STL2WOOD", upx=False)
