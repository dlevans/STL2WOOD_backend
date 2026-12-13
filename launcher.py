"""STL2WOOD desktop launcher: starts the app on this computer and opens it in the browser.

Run from source:  python launcher.py   (after building the frontend into ./web or ../frontend/dist)
Packaged:         STL2WOOD.exe          (see .github/workflows/release.yml)
Close the window (or press Ctrl+C) to quit.
"""
import os, socket, sys, threading, time, webbrowser

os.environ.setdefault("KEEP_HOURS", "168")       # keep results a week on your own machine
os.environ.setdefault("MAX_UPLOAD_MB", "1000")   # no real upload limit locally
os.environ.setdefault("CORS_ORIGINS", "*")


def free_port(preferred=8000):
    for port in [preferred] + list(range(8001, 8050)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def open_when_ready(url, port):
    for _ in range(300):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)
    webbrowser.open(url)


def main():
    print("Starting STL2WOOD, please wait...", flush=True)
    import uvicorn
    from app import app, DATA

    port = free_port(int(os.environ.get("PORT", "8000")))
    url = f"http://127.0.0.1:{port}"
    print("=" * 60)
    print("  STL2WOOD is running at", url)
    print("  Your files are saved in", DATA)
    print("  Keep this window open while you use it. Close it to quit.")
    print("=" * 60, flush=True)
    if "--no-browser" not in sys.argv:
        threading.Thread(target=open_when_ready, args=(url, port), daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
