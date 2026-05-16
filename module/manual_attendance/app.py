from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

if __package__ in (None, ""):
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

from src.manual_attendance.service import create_manual_attendance_service
from src.manual_attendance.templates import MANUAL_ATTENDANCE_HTML


class RegisterRequest(BaseModel):
    full_name: str


def create_app(service=None, backend: str = "auto", recognizer: str = "ghostface") -> FastAPI:
    app = FastAPI(title="HR Robot Manual Attendance")
    app.state.manual_service = service
    app.state.manual_backend = backend
    app.state.manual_recognizer = recognizer

    @app.on_event("startup")
    def startup():
        if app.state.manual_service is None:
            app.state.manual_service = create_manual_attendance_service(
                backend=app.state.manual_backend,
                recognizer=app.state.manual_recognizer,
            )
        app.state.manual_service.start_preview()

    @app.on_event("shutdown")
    def shutdown():
        service = app.state.manual_service
        if service is not None:
            service.close()

    @app.get("/", response_class=HTMLResponse)
    def index():
        return str(MANUAL_ATTENDANCE_HTML)

    @app.get("/api/state")
    def state():
        return app.state.manual_service.get_state()

    @app.get("/api/preview.jpg")
    def preview():
        jpeg = app.state.manual_service.preview_jpeg()
        if jpeg is None:
            return Response(status_code=503)
        return Response(content=jpeg, media_type="image/jpeg")

    @app.get("/api/members")
    def get_members():
        from src.database.models import session_scope
        from src.database.repository import FaceRepository
        repo = FaceRepository()
        with session_scope() as session:
            members = repo.list_members(session)
            results = []
            for m in members:
                results.append({"id": m.id, "name": m.full_name, "images_count": len(m.embeddings)})
            return {"success": True, "members": results}

    @app.post("/api/preview/refresh")
    def refresh_preview():
        return {"success": app.state.manual_service.refresh_preview_frame()}

    @app.post("/api/capture")
    def capture():
        return app.state.manual_service.capture()

    @app.post("/api/reset")
    def reset():
        return app.state.manual_service.reset()

    @app.post("/api/register")
    def register(payload: RegisterRequest):
        return JSONResponse(app.state.manual_service.register(payload.full_name))

    @app.post("/api/register/start")
    def register_start(payload: RegisterRequest):
        return JSONResponse(app.state.manual_service.start_registration(payload.full_name))

    @app.post("/api/register/scan")
    def register_scan():
        return JSONResponse(app.state.manual_service.registration_scan())

    @app.post("/api/register/complete")
    def register_complete():
        return JSONResponse(app.state.manual_service.complete_registration())

    @app.post("/api/register/cancel")
    def register_cancel():
        return JSONResponse(app.state.manual_service.cancel_registration())

    @app.post("/api/check-in")
    def check_in():
        return JSONResponse(app.state.manual_service.check_in())

    @app.post("/api/check-out")
    def check_out():
        return JSONResponse(app.state.manual_service.check_out())

    return app


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Run manual one-frame attendance capture UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--backend", choices=["auto", "onnx", "rknn"], default="auto")
    parser.add_argument("--recognizer", choices=["ghostface", "arcface"], default="ghostface")
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--access-log", action="store_true", help="Enable uvicorn HTTP access logs")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    url = f"http://{args.host}:{args.port}"
    print(f"Manual Attendance UI: {url}")
    print(f"Backend: {args.backend}")
    print(f"Recognizer: {args.recognizer}")
    print("Default: only print URL. Safer for RK3588S/SSH/service mode.")
    print("To auto-open browser, run with: --open-browser")

    if args.open_browser:
        threading.Thread(target=_open_browser_later, args=(url,), daemon=True).start()

    uvicorn.run(
        create_app(backend=args.backend, recognizer=args.recognizer),
        host=args.host,
        port=args.port,
        access_log=args.access_log,
    )


def _open_browser_later(url: str) -> None:
    time.sleep(1.0)
    webbrowser.open(url)


if __name__ == "__main__":
    main()
