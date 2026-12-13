# STL2WOOD backend

FastAPI service that turns a 3D model (STL, OBJ, 3MF, PLY, GLB) into a plywood waffle frame:
stations and ribs with slots, splice plates, lightening holes, nested sheets, PDFs, DXFs and a parts list.
Frontend: https://github.com/dlevans/STL2WOOD_frontend

## Run locally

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
