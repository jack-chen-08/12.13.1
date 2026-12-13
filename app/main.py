"""FastAPI 入口：报价单导出接口 + 预签名下载。

认证用请求头模拟（X-Org-Id / X-User-Id），生产接平台统一登录态；org 隔离在这里完成。
注意：本服务只提供「导出后由业务员自行下载」，没有任何直接发给客户的接口。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from .db import Base, engine, get_db
from .services import doc_stub, export as export_service, storage


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    storage.ensure_dir()
    yield


app = FastAPI(title="SAI Quote Export", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.post("/api/sai/quotes/{quote_id}/export")
def export_quote(
    quote_id: str,
    request: Request,
    format: str = Query("docx", pattern="^(docx|pdf)$"),
    x_org_id: str = Header(default="org-demo"),
    x_user_id: str = Header(default="user-demo"),
    db: Session = Depends(get_db),
):
    """导出报价单正式文件。

    请求体里的任何金额字段都会被忽略 —— 金额唯一来源是 sai_quote_calc（AC3）。
    """
    # 刻意不读 body 里的金额：即便调用方传 {"total_cents": 1}，也进不了载荷
    try:
        result = export_service.export_quote(db, quote_id, format, x_user_id, x_org_id)
    except export_service.ExportError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.as_dict()})
    return {
        "data": {
            "file_sha256": result.file_sha256,
            "download_url": result.download_url,
            "expires_at": result.expires_at,
            "expires_in_seconds": storage.TTL_SECONDS,
            "reused": result.reused,
            "calc_id": result.calc_id,
            "calc_checksum": result.calc_checksum,
        }
    }


@app.get("/api/sai/files/{token}")
def download(token: str):
    path = storage.verify(token)
    if path is None:
        return JSONResponse(status_code=403, content={"detail": {"error_code": "LINK_EXPIRED_OR_INVALID"}})
    return FileResponse(path, filename=path.split("_", 1)[-1])
