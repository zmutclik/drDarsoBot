from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Coba Bot" (drDarsoBot_context.md §7, prototype wireframe/prototype/coba-bot.html).
router = APIRouter(prefix="/coba-bot", tags=["simulations"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="simulations/index.html", context={"user": user})
