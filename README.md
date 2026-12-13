# STL2WOOD backend

FastAPI service that turns a 3D model (STL, OBJ, 3MF, PLY, GLB) into a plywood waffle frame:
stations and ribs with slots, splice plates, lightening holes, nested sheets, PDFs, DXFs and a parts list.
Frontend: https://github.com/dlevans/STL2WOOD_frontend

## Download and run (Windows)

1. Go to [Releases](https://github.com/dlevans/STL2WOOD_backend/releases/latest) and download `STL2WOOD-windows.zip`.
2. Unzip it and double-click `STL2WOOD.exe`. The app opens in your browser and runs entirely on your computer.
3. Keep the black window open while you use it; close it to quit.

Windows may say "Windows protected your PC" because the app is not signed: click **More info > Run anyway**.
Results are saved in `%LOCALAPPDATA%\STL2WOOD` and kept for 7 days.

### Mac / Linux (from source)

Needs Python 3.12 and Node 20+:

    git clone https://github.com/dlevans/STL2WOOD_backend && git clone https://github.com/dlevans/STL2WOOD_frontend
    cd STL2WOOD_frontend && npm ci && npm run build && cp -r dist ../STL2WOOD_backend/web
    cd ../STL2WOOD_backend && pip install -r requirements.txt && python launcher.py

### Making a new release

Push a version tag; GitHub Actions builds the EXE and attaches it to a release:

    git tag v1.0.1 && git push origin v1.0.1

To build it yourself: copy the built frontend to `web/`, then `pip install pyinstaller` and `pyinstaller stl2wood.spec`.

## Run for development

    pip install -r requirements.txt
    uvicorn app:app --reload --port 8000

Command line: `python cli.py model.stl out_dir --up +z --forward +y --dimension length --target 120 --plywood 1/2 --stations 16 --ribs 12`

## Deploy on Render

New > Blueprint > this repo (uses `render.yaml`), or New > Web Service with
build `pip install -r requirements.txt` and start `uvicorn app:app --host 0.0.0.0 --port $PORT`.

Environment: `CORS_ORIGINS` (frontend URL, comma-separated, default `*`), `KEEP_HOURS` (24),
`MAX_UPLOAD_MB` (60), `WORKERS` (1), `DATA_DIR` (./data).
Render's disk is wiped on restart, so results are temporary; the free instance has 512 MB RAM and
sleeps when idle, so big models may need a paid instance.
