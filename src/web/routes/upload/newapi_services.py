"""NewAPI service management routes."""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ....core.upload.newapi_upload import batch_upload_to_newapi, test_newapi_connection
from ....database import crud
from ....database.session import get_db

router = APIRouter()


class NewApiServiceCreate(BaseModel):
    name: str
    api_url: str
    api_key: str
    config: Dict[str, Any] = {}
    enabled: bool = True
    priority: int = 0


class NewApiServiceUpdate(BaseModel):
    name: Optional[str] = None
    api_url: Optional[str] = None
    api_key: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None
    priority: Optional[int] = None


class NewApiServiceResponse(BaseModel):
    id: int
    name: str
    api_url: str
    target_type: str = "newapi"
    has_key: bool
    config: Dict[str, Any] = {}
    enabled: bool
    priority: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    class Config:
        from_attributes = True


class NewApiTestRequest(BaseModel):
    api_url: Optional[str] = None
    api_key: Optional[str] = None
    config: Dict[str, Any] = {}


class NewApiUploadRequest(BaseModel):
    account_ids: List[int]
    service_id: Optional[int] = None
    concurrency: int = 3
    priority: int = 50


def _default_newapi_config() -> Dict[str, Any]:
    return {
        "new_api_user": "1",
        "channel_type": 57,
        "channel_group": "default",
        "channel_groups": ["default"],
        "channel_mode": "single",
        "channel_name_prefix": "",
        "channel_priority": 0,
        "channel_weight": 0,
        "channel_auto_ban": 1,
        "channel_multi_key_mode": "random",
        "channel_models": (
            "gpt-5,gpt-5-codex,gpt-5-codex-mini,gpt-5.1,gpt-5.1-codex,"
            "gpt-5.1-codex-max,gpt-5.1-codex-mini,gpt-5.2,gpt-5.2-codex,"
            "gpt-5.3-codex,gpt-5.4"
        ),
    }


def _parse_config(raw: Any) -> Dict[str, Any]:
    config = _default_newapi_config()
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    if isinstance(raw, dict):
        config.update({k: v for k, v in raw.items() if v is not None})
    groups = config.get("channel_groups")
    if isinstance(groups, str):
        config["channel_groups"] = [s.strip() for s in groups.split(",") if s.strip()]
    if not config.get("channel_groups"):
        fallback_group = str(config.get("channel_group") or "default").strip() or "default"
        config["channel_groups"] = [fallback_group]
    config["channel_group"] = str(config.get("channel_group") or config["channel_groups"][0] or "default")
    return config


def _to_response(svc) -> NewApiServiceResponse:
    return NewApiServiceResponse(
        id=svc.id,
        name=svc.name,
        api_url=svc.api_url,
        target_type="newapi",
        has_key=bool(svc.api_key),
        config=_parse_config(getattr(svc, "config_json", "{}")),
        enabled=svc.enabled,
        priority=svc.priority,
        created_at=svc.created_at.isoformat() if svc.created_at else None,
        updated_at=svc.updated_at.isoformat() if svc.updated_at else None,
    )


@router.get("", response_model=List[NewApiServiceResponse])
async def list_newapi_services(enabled: Optional[bool] = None):
    with get_db() as db:
        services = crud.get_sub2api_services(db, enabled=enabled, target_type="newapi")
        return [_to_response(s) for s in services]


@router.post("", response_model=NewApiServiceResponse)
async def create_newapi_service(request: NewApiServiceCreate):
    with get_db() as db:
        svc = crud.create_sub2api_service(
            db,
            name=request.name,
            api_url=request.api_url,
            api_key=request.api_key,
            target_type="newapi",
            config_json=json.dumps(_parse_config(request.config), ensure_ascii=False),
            enabled=request.enabled,
            priority=request.priority,
        )
        return _to_response(svc)


@router.get("/{service_id}", response_model=NewApiServiceResponse)
async def get_newapi_service(service_id: int):
    with get_db() as db:
        svc = crud.get_sub2api_service_by_id(db, service_id)
        if not svc or str(getattr(svc, "target_type", "")).lower() != "newapi":
            raise HTTPException(status_code=404, detail="NewAPI 服务不存在")
        return _to_response(svc)


@router.patch("/{service_id}", response_model=NewApiServiceResponse)
async def update_newapi_service(service_id: int, request: NewApiServiceUpdate):
    with get_db() as db:
        svc = crud.get_sub2api_service_by_id(db, service_id)
        if not svc or str(getattr(svc, "target_type", "")).lower() != "newapi":
            raise HTTPException(status_code=404, detail="NewAPI 服务不存在")

        update_data = {}
        if request.name is not None:
            update_data["name"] = request.name
        if request.api_url is not None:
            update_data["api_url"] = request.api_url
        if request.api_key:
            update_data["api_key"] = request.api_key
        if request.config is not None:
            update_data["config_json"] = json.dumps(_parse_config(request.config), ensure_ascii=False)
        if request.enabled is not None:
            update_data["enabled"] = request.enabled
        if request.priority is not None:
            update_data["priority"] = request.priority

        svc = crud.update_sub2api_service(db, service_id, **update_data)
        return _to_response(svc)


@router.delete("/{service_id}")
async def delete_newapi_service(service_id: int):
    with get_db() as db:
        svc = crud.get_sub2api_service_by_id(db, service_id)
        if not svc or str(getattr(svc, "target_type", "")).lower() != "newapi":
            raise HTTPException(status_code=404, detail="NewAPI 服务不存在")
        crud.delete_sub2api_service(db, service_id)
        return {"success": True, "message": f"NewAPI 服务 {svc.name} 已删除"}


@router.post("/{service_id}/test")
async def test_newapi_service(service_id: int):
    with get_db() as db:
        svc = crud.get_sub2api_service_by_id(db, service_id)
        if not svc or str(getattr(svc, "target_type", "")).lower() != "newapi":
            raise HTTPException(status_code=404, detail="NewAPI 服务不存在")
        success, message = test_newapi_connection(
            svc.api_url,
            svc.api_key,
            _parse_config(getattr(svc, "config_json", "{}")),
        )
        return {"success": success, "message": message}


@router.post("/test-connection")
async def test_newapi_connection_direct(request: NewApiTestRequest):
    if not request.api_url or not request.api_key:
        raise HTTPException(status_code=400, detail="api_url 和 api_key 不能为空")
    success, message = test_newapi_connection(request.api_url, request.api_key, _parse_config(request.config))
    return {"success": success, "message": message}


@router.post("/upload")
async def upload_accounts_to_newapi(request: NewApiUploadRequest):
    if not request.account_ids:
        raise HTTPException(status_code=400, detail="账号 ID 列表不能为空")

    with get_db() as db:
        if request.service_id:
            svc = crud.get_sub2api_service_by_id(db, request.service_id)
            if not svc or str(getattr(svc, "target_type", "")).lower() != "newapi":
                raise HTTPException(status_code=404, detail="NewAPI 服务不存在")
        else:
            svcs = crud.get_sub2api_services(db, enabled=True, target_type="newapi")
            svc = svcs[0] if svcs else None

        if not svc:
            raise HTTPException(status_code=400, detail="未找到可用的 NewAPI 服务")

        api_url = svc.api_url
        api_key = svc.api_key

    return batch_upload_to_newapi(
        request.account_ids,
        api_url,
        api_key,
        _parse_config(getattr(svc, "config_json", "{}")),
    )
