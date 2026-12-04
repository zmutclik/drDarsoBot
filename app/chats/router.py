from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Live Chats" (drDarsoBot_context.md §7, prototype wireframe/prototype/live-chats.html).
router = APIRouter(prefix="/live-chats", tags=["chats"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="chats/index.html", context={"user": user})
