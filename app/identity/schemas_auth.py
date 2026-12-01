from pydantic import BaseModel

from app.shared.text import Email, Password


class LoginIn(BaseModel):
    email: Email
    password: Password


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
