from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_container, require_auth

router = APIRouter(prefix="/api/events", tags=["events"], dependencies=[Depends(require_auth)])


@router.get("")
def list_events(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    event_type: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    events = get_container(request).db.list_events(limit=limit, event_type=event_type)
    return {"events": events}
