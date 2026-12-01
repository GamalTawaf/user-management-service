from pydantic import BaseModel, Field

from app.shared.text import Password, Text
from app.users.limits import MAX_EMAIL


class LoginIn(BaseModel):
    email: Text = Field(min_length=3, max_length=MAX_EMAIL)
    password: Password


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
