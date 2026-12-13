"""Frame Generator API.

  POST /api/models                 upload a model (multipart 'file')     -> model info + preview URL
  GET  /api/models/{id}/preview.stl                                      -> the model as binary STL (source units)
  POST /api/models/{id}/jobs       JSON settings                         -> {job_id}
  GET  /api/jobs/{job_id}                                                -> status / progress / summary
  GET  /api/jobs/{job_id}/files/{name}                                   -> a result file
  GET  /api/options                                                      -> plywood sizes + defaults

Run locally:  uvicorn app:app --reload --port 8000
Jobs run in a background thread; files live under DATA_DIR (default ./data)
and are deleted after KEEP_HOURS.
"""
import json, os, shutil, sys, threading, time, traceback, uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from engine.meshio import load_any
from engine.pipeline import run, DEFAULTS, PLYWOOD

FROZEN = getattr(sys, "frozen", False)   # running from the packaged desktop build (PyInstaller)
_here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
_default_data = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "STL2WOOD") if FROZEN \
    else os.path.join(_here, "data")
DATA = os.path.abspath(os.environ.get("DATA_DIR", _default_data))
KEEP_HOURS = float(os.environ.get("KEEP_HOURS", "24"))
MAX_MB = float(os.environ.get("MAX_UPLOAD_MB", "100"))
WORKERS = int(os.environ.get("WORKERS", "1"))
ALLOWED = {".stl", ".obj", ".ply", ".3mf", ".glb", ".gltf", ".off"}
os.makedirs(DATA, exist_ok=True)

app = FastAPI(title="Frame Generator")
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
                   allow_methods=["*"], allow_headers=["*"])
pool = ThreadPoolExecutor(max_workers=WORKERS)
JOBS = {}
LOCK = threading.Lock()


def _cleanup():
    cutoff = time.time() - KEEP_HOURS * 3600
    for kind in ("models", "jobs"):
        d = os.path.join(DATA, kind)
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if os.path.getmtime(p) < cutoff:
                shutil.rmtree(p, ignore_errors=True)


def _safe_id(x):
    if not x or any(c not in "0123456789abcdef" for c in x) or len(x) != 32:
        raise HTTPException(404, "Not found")
    return x


@app.get("/api/options")
def options():
    return {"plywood": PLYWOOD, "defaults": DEFAULTS}


@app.post("/api/models")
async def upload(file: UploadFile = File(...)):
    _cleanup()
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"Use one of: {', '.join(sorted(ALLOWED))}")
    mid = uuid.uuid4().hex
    d = os.path.join(DATA, "models", mid)
    os.makedirs(d)
    src = os.path.join(d, "source" + ext)
    size = 0
    with open(src, "wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_MB * 1e6:
                shutil.rmtree(d, ignore_errors=True)
                raise HTTPException(413, f"File is over {MAX_MB:g} MB")
            f.write(chunk)
    try:
        m = load_any(src)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, f"Could not read that model: {e}")
    prev = m
    if len(m.faces) > 300000:
        try:
            prev = m.simplify_quadric_decimation(face_count=300000)
        except Exception:
            pass
    prev.export(os.path.join(d, "preview.stl"))
    info = dict(id=mid, name=file.filename, faces=int(len(m.faces)),
                bounds=[[float(v) for v in m.bounds[0]], [float(v) for v in m.bounds[1]]],
                extents=[float(v) for v in m.extents], watertight=bool(m.is_watertight),
                bodies=int(len(m.split(only_watertight=False))) if len(m.faces) < 400000 else None)
    with open(os.path.join(d, "info.json"), "w") as f:
        json.dump(info, f)
    return info


@app.get("/api/models/{mid}/preview.stl")
def preview(mid: str):
    p = os.path.join(DATA, "models", _safe_id(mid), "preview.stl")
    if not os.path.exists(p):
        raise HTTPException(404, "Model not found (uploads are kept for a day)")
    return FileResponse(p, media_type="model/stl")


class JobIn(BaseModel):
    settings: dict
    replace: str | None = None    # a job this one supersedes; it is stopped first


def _cancel(job_id):
    with LOCK:
        j = JOBS.get(job_id)
        if j and j["status"] in ("queued", "running"):
            j["cancel"] = True
            if j["status"] == "queued":
                j.update(status="cancelled", stage="Stopped")
            else:
                j["stage"] = "Stopping..."
            return True
    return False


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str):
    """Stop one job (queued or running)."""
    return {"stopped": _cancel(_safe_id(job_id))}


@app.post("/api/jobs/cancel-all")
def cancel_all():
    """Clear the queue: stop every queued and running job."""
    with LOCK:
        ids = [k for k, j in JOBS.items() if j["status"] in ("queued", "running")]
    return {"stopped": sum(_cancel(k) for k in ids)}


@app.get("/api/models/{mid}")
def model_info(mid: str):
    p = os.path.join(DATA, "models", _safe_id(mid), "info.json")
    if not os.path.exists(p):
        raise HTTPException(404, "Model not found (uploads are kept for a day)")
    return json.load(open(p))


class Cancelled(Exception):
    pass


def _work(job_id, src, settings, out, title):
    def progress(frac, msg):
        with LOCK:
            if JOBS[job_id].get("cancel"):
                raise Cancelled()
            JOBS[job_id].update(progress=round(frac, 3), stage=msg)
    with LOCK:
        if JOBS[job_id].get("cancel"):
            JOBS[job_id].update(status="cancelled", stage="Stopped")
            return
        JOBS[job_id].update(status="running", started=time.time())
    log_lines = []
    try:
        summary = run(src, settings, out, progress=progress, log=log_lines.append, title=title)
        with LOCK:
            JOBS[job_id].update(status="done", progress=1.0, stage="Done", summary=summary, log=log_lines)
    except Cancelled:
        with LOCK:
            JOBS[job_id].update(status="cancelled", stage="Stopped")
        shutil.rmtree(out, ignore_errors=True)
        return
    except Exception as e:
        traceback.print_exc()
        with LOCK:
            JOBS[job_id].update(status="error", error=str(e), log=log_lines)
    with open(os.path.join(out, "job.json"), "w") as f:
        json.dump({k: v for k, v in JOBS[job_id].items()}, f, default=str)


@app.post("/api/models/{mid}/jobs")
def start(mid: str, body: JobIn):
    d = os.path.join(DATA, "models", _safe_id(mid))
    if not os.path.isdir(d):
        raise HTTPException(404, "Model not found (uploads are kept for a day) - upload it again")
    src = next(os.path.join(d, n) for n in os.listdir(d) if n.startswith("source"))
    info = json.load(open(os.path.join(d, "info.json")))
    if body.replace:
        _cancel(_safe_id(body.replace))
    job_id = uuid.uuid4().hex
    out = os.path.join(DATA, "jobs", job_id)
    os.makedirs(out)
    with LOCK:
        queued = sum(1 for j in JOBS.values() if j["status"] in ("queued", "running") and not j.get("cancel"))
        JOBS[job_id] = dict(id=job_id, model=mid, status="queued", progress=0.0,
                            stage=f"Waiting for {queued} job(s) ahead" if queued else "Starting", created=time.time())
    pool.submit(_work, job_id, src, body.settings, out, f"Frame for {info['name']}")
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def status(job_id: str):
    _safe_id(job_id)
    with LOCK:
        j = JOBS.get(job_id)
    if j is None:
        p = os.path.join(DATA, "jobs", job_id, "job.json")
        if os.path.exists(p):
            return json.load(open(p))
        raise HTTPException(404, "Job not found")
    return j


@app.get("/api/jobs/{job_id}/files/{name}")
def file(job_id: str, name: str):
    _safe_id(job_id)
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(404, "Not found")
    p = os.path.join(DATA, "jobs", job_id, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "Not found")
    return FileResponse(p, filename=name if not name.endswith(".json") else None)


# serve the built frontend when it is next to us (desktop build / single-service deploys / local use)
_dist = next((d for d in (os.environ.get("STATIC_DIR"), os.path.join(_here, "web"),
                          os.path.join(_here, "..", "frontend", "dist")) if d and os.path.isdir(d)), None)
if _dist:
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
