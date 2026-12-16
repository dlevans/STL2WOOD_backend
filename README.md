# STL2WOOD

Turn a 3D model (STL, OBJ, 3MF, PLY, GLB) into a plywood waffle frame: stations and ribs with
slots, splice plates, lightening holes, parts nested on sheets, full-size PDFs, DXFs, a parts list
and a 3D viewer. Everything runs on your own computer.

This repo is the app's engine and server. The page is in
[STL2WOOD_frontend](https://github.com/dlevans/STL2WOOD_frontend).

## Windows: download and run

1. Download **[STL2WOOD.exe](https://github.com/dlevans/STL2WOOD_backend/releases/latest/download/STL2WOOD.exe)**.
2. Double-click it. After a few seconds the app opens in your browser.
3. Keep the black window open while you use it. Close it to quit.

Nothing to install: the one file contains the whole app.

Windows may say "Windows protected your PC" because the app is not signed: click **More info > Run anyway**.

## Run from source (Windows, macOS, Linux)

You need [Python 3.12](https://www.python.org/downloads/), [Node.js 20+](https://nodejs.org/) and [Git](https://git-scm.com/).

**macOS / Linux** (Terminal):

    git clone https://github.com/dlevans/STL2WOOD_backend
    git clone https://github.com/dlevans/STL2WOOD_frontend
    cd STL2WOOD_frontend
    npm ci && npm run build
    cp -r dist ../STL2WOOD_backend/web
    cd ../STL2WOOD_backend
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    python launcher.py

**Windows** (PowerShell):

    git clone https://github.com/dlevans/STL2WOOD_backend
    git clone https://github.com/dlevans/STL2WOOD_frontend
    cd STL2WOOD_frontend
    npm ci; npm run build
    Copy-Item -Recurse dist ..\STL2WOOD_backend\web
    cd ..\STL2WOOD_backend
    python -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    python launcher.py

The app opens in your browser at http://127.0.0.1:8000 (or the next free port). Press Ctrl+C in
the terminal to quit. To start it again later, open the `STL2WOOD_backend` folder, activate the
venv (second-to-last step above) and run `python launcher.py`.

Results are saved in `STL2WOOD_backend/data` from source, or `%LOCALAPPDATA%\STL2WOOD` with the
Windows download. They are deleted after 7 days, so download the files you want to keep.

## Command line (no browser)

With the venv active:

    python cli.py model.stl out_dir --up +z --forward +y --dimension length --target 120 --plywood 1/2 --stations 16 --ribs 12

## Tips

- Big models use a lot of memory and can take several minutes.
- Thin angled slabs (engine pylons, fins, struts) are cut as flat parts in their own plane, with
  tabs that slot into stations (`engine/fins.py`); turn this off with "Pylons & fins as flat parts".
- Other features thinner than about 3x the plywood can come out as slivers or get skipped; the page
  lists what was left out. "Add stations and ribs where needed" adds tighter local plates there.
- Uploads are limited to 512 MB by default; set `MAX_UPLOAD_MB` to change it.
