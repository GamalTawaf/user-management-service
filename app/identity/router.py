from fastapi import APIRouter, Request

from app.identity.schemas_auth import LoginIn, TokenOut
from app.identity.service import login as login_svc
from app.rate_limit.login import limit_login
from app.shared.deps import DbSession
from app.shared.errors import OPENAPI_ERROR_RESPONSES

router = APIRouter(tags=["auth"], responses=OPENAPI_ERROR_RESPONSES)


@router.post("/v1/auth/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: DbSession) -> TokenOut:
    limit_login(request, body.email)
    token = login_svc(db, email=body.email, password=body.password)
    return TokenOut(access_token=token)
