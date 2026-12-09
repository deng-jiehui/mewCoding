"""本地评测 API 与静态控制台；默认不创建远程模型 Provider。"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .service import EvaluationService


class ImportRequest(BaseModel):
    path: str


class ReviewRequest(BaseModel):
    solved: bool | None
    reviewer: str
    reason: str


class RoleRequest(BaseModel):
    role: str


def create_app(root: Path) -> FastAPI:
    service = EvaluationService(root)

    @asynccontextmanager
    async def lifespan(app):
        service.recover()
        yield

    app = FastAPI(title="MewCode 学习控制台", lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        return JSONResponse(
            {"detail": "记录不存在：" + str(exc)}, status_code=404
        )

    @app.exception_handler(FileNotFoundError)
    async def missing_file(request, exc):
        return JSONResponse(
            {"detail": "已登记的原文件当前不存在"}, status_code=404
        )

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RuntimeError)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "root": str(service.store.root),
            "remote_calls_on_read": False,
        }

    @app.post("/api/imports")
    def import_history(request: ImportRequest):
        return service.import_batch(Path(request.path))

    @app.get("/api/batches")
    def batches():
        return [
            {
                k: v
                for k, v in b.items()
                if k
                not in {
                    "snapshot",
                    "cases",
                    "manifest",
                    "config",
                }
            }
            for b in service.batches()
        ]

    @app.get("/api/batches/{batch_id}")
    def batch(batch_id: str):
        return service.batch(batch_id)

    @app.post("/api/batches/{batch_id}/learning-role")
    def learning_role(batch_id: str, request: RoleRequest):
        service.set_learning_role(batch_id, request.role)
        return {"role": request.role}

    @app.get("/api/runs/{run_id}")
    def result(run_id: str):
        return service.result(run_id)

    @app.get("/api/runs/{run_id}/timeline")
    def timeline(
        run_id: str, after: int = 0, limit: int = 50, stream: str = "requests"
    ):
        return service.timeline(
            run_id, after=after, limit=limit, stream=stream
        )

    @app.get("/api/runs/{run_id}/calls/{call_id}")
    def call(run_id: str, call_id: int):
        return service.call(run_id, call_id)

    @app.get("/api/runs/{run_id}/diff")
    def diff(run_id: str):
        return service.diff(run_id)

    @app.get("/api/runs/{run_id}/learning-feedback")
    def feedback(run_id: str, assessment_revision: int | None = None):
        return service.learning_feedback(
            run_id, assessment_revision=assessment_revision,
        )

    @app.post("/api/batches/{batch_id}/learning-sync")
    def sync_learning(batch_id: str):
        return service.learning.sync_batch(batch_id)

    @app.get("/api/learning/jobs")
    def learning_jobs(batch_id: str | None = None, status: str | None = None):
        return service.learning.list_jobs(batch_id=batch_id, status=status)

    @app.get("/api/learning/jobs/{job_id}")
    def learning_job(job_id: str):
        return service.learning.detail(job_id)

    @app.get("/api/learning/jobs/{job_id}/input")
    def learning_input(job_id: str):
        from mewcode.evolution.analysis import prepare_input

        return prepare_input(service.learning, job_id)

    @app.post("/api/runs/{run_id}/assessments")
    def review(run_id: str, request: ReviewRequest):
        return service.assess(run_id, **request.model_dump())

    @app.get("/api/artifacts/{artifact_id}")
    def artifact(artifact_id: str, offset: int = 0, limit: int = 65536):
        return service.artifact(artifact_id, offset=offset, limit=limit)

    @app.get("/api/artifacts/{artifact_id}/download")
    def download(artifact_id: str):
        item = service.store.artifact(artifact_id)
        return FileResponse(item["path"], filename=Path(item["name"]).name)

    static = Path(__file__).with_name("web")
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/")
    def index():
        return FileResponse(static / "index.html")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path.cwd() / ".mewcode/evaluation"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--import", dest="imports", type=Path, action="append", default=[]
    )
    args = parser.parse_args()
    app = create_app(args.root)
    for path in args.imports:
        app.state.service.import_batch(path)
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
