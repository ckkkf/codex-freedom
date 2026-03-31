"""
Codex2API 服务管理 API 路由
"""

from typing import List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ....database import crud
from ....database.session import get_db
from ....core.upload.codex2api_upload import test_codex2api_connection, batch_upload_to_codex2api

router = APIRouter()


# ============== Pydantic Models ==============

class Codex2ApiServiceCreate(BaseModel):
    name: str
    api_url: str
    api_key: str
    enabled: bool = True
    priority: int = 0


class Codex2ApiServiceUpdate(BaseModel):
    name: Optional[str] = None
    api_url: Optional[str] = None
    api_key: Optional[str] = None
    enabled: Optional[bool] = None
    priority: Optional[int] = None


class Codex2ApiServiceResponse(BaseModel):
    id: int
    name: str
    api_url: str
    has_key: bool
    enabled: bool
    priority: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    class Config:
        from_attributes = True


class Codex2ApiTestRequest(BaseModel):
    api_url: Optional[str] = None
    api_key: Optional[str] = None


class Codex2ApiUploadRequest(BaseModel):
    account_ids: List[int]
    service_id: Optional[int] = None


def _to_response(svc) -> Codex2ApiServiceResponse:
    return Codex2ApiServiceResponse(
        id=svc.id,
        name=svc.name,
        api_url=svc.api_url,
        has_key=bool(svc.api_key),
        enabled=svc.enabled,
        priority=svc.priority,
        created_at=svc.created_at.isoformat() if svc.created_at else None,
        updated_at=svc.updated_at.isoformat() if svc.updated_at else None,
    )


# ============== API Endpoints ==============

@router.get("", response_model=List[Codex2ApiServiceResponse])
async def list_codex2api_services(enabled: Optional[bool] = None):
    """获取 Codex2API 服务列表"""
    with get_db() as db:
        services = crud.get_codex2api_services(db, enabled=enabled)
        return [_to_response(s) for s in services]


@router.post("", response_model=Codex2ApiServiceResponse)
async def create_codex2api_service(request: Codex2ApiServiceCreate):
    """创建 Codex2API 服务配置"""
    with get_db() as db:
        svc = crud.create_codex2api_service(
            db,
            name=request.name,
            api_url=request.api_url,
            api_key=request.api_key,
            enabled=request.enabled,
            priority=request.priority,
        )
        return _to_response(svc)


@router.get("/{service_id}", response_model=Codex2ApiServiceResponse)
async def get_codex2api_service(service_id: int):
    """获取单个 Codex2API 服务配置"""
    with get_db() as db:
        svc = crud.get_codex2api_service_by_id(db, service_id)
        if not svc:
            raise HTTPException(status_code=404, detail="服务不存在")
        return _to_response(svc)


@router.patch("/{service_id}", response_model=Codex2ApiServiceResponse)
async def update_codex2api_service(service_id: int, request: Codex2ApiServiceUpdate):
    """更新 Codex2API 服务配置"""
    with get_db() as db:
        update_data = {k: v for k, v in request.model_dump().items() if v is not None}
        svc = crud.update_codex2api_service(db, service_id, **update_data)
        if not svc:
            raise HTTPException(status_code=404, detail="服务不存在")
        return _to_response(svc)


@router.delete("/{service_id}")
async def delete_codex2api_service(service_id: int):
    """删除 Codex2API 服务配置"""
    with get_db() as db:
        ok = crud.delete_codex2api_service(db, service_id)
        if not ok:
            raise HTTPException(status_code=404, detail="服务不存在")
        return {"success": True}


@router.post("/test-connection")
async def test_codex2api_service_connection(request: Codex2ApiTestRequest):
    """测试 Codex2API 连接（用于添加前验证）"""
    if not request.api_url or not request.api_key:
        raise HTTPException(status_code=400, detail="api_url 和 api_key 不能为空")
    success, message = test_codex2api_connection(request.api_url, request.api_key)
    return {"success": success, "message": message}


@router.post("/{service_id}/test-connection")
async def test_codex2api_service_by_id(service_id: int):
    """测试已保存的 Codex2API 服务连接"""
    with get_db() as db:
        svc = crud.get_codex2api_service_by_id(db, service_id)
        if not svc:
            raise HTTPException(status_code=404, detail="服务不存在")
        success, message = test_codex2api_connection(svc.api_url, svc.api_key)
        return {"success": success, "message": message}


@router.post("/upload")
async def upload_to_codex2api(request: Codex2ApiUploadRequest):
    """上传账号到 Codex2API 平台"""
    if not request.account_ids:
        raise HTTPException(status_code=400, detail="account_ids 不能为空")

    api_url = None
    api_key = None

    if request.service_id:
        with get_db() as db:
            svc = crud.get_codex2api_service_by_id(db, request.service_id)
            if not svc:
                raise HTTPException(status_code=404, detail="服务不存在")
            if not svc.enabled:
                raise HTTPException(status_code=400, detail="服务已禁用")
            api_url = svc.api_url
            api_key = svc.api_key
    else:
        # 使用第一个启用的服务
        with get_db() as db:
            services = crud.get_codex2api_services(db, enabled=True)
            if not services:
                raise HTTPException(status_code=400, detail="没有可用的 Codex2API 服务")
            svc = services[0]
            api_url = svc.api_url
            api_key = svc.api_key

    results = batch_upload_to_codex2api(
        account_ids=request.account_ids,
        api_url=api_url,
        api_key=api_key,
    )
    return results
