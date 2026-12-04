from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Prompt & Info RS" (drDarsoBot_context.md §7, prototype wireframe/prototype/prompt.html).
router = APIRouter(prefix="/prompt", tags=["prompts"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="prompts/index.html", context={"user": user})
