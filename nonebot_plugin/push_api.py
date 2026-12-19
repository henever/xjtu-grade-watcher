"""Minimal NoneBot2 OneBot v11 HTTP push bridge plugin.

Exposes Bearer-authenticated `POST /send_private_msg` and `POST /send_group_msg`
on NoneBot2's existing FastAPI server so external services (like xjtu-grade-watcher)
can push QQ messages through NoneBot's live reverse-WS NapCat/OneBot connection
without exposing an extra HTTP server on the QQ protocol client.
"""

from __future__ import annotations

import hmac
import os

import nonebot
from fastapi import FastAPI, Header, HTTPException
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot
from pydantic import BaseModel


class PrivateMsgRequest(BaseModel):
    user_id: int
    message: str


class GroupMsgRequest(BaseModel):
    group_id: int
    message: str


def _verify_token(authorization: str | None) -> None:
    expected = (os.environ.get("ONEBOT_ACCESS_TOKEN") or "").strip()
    if not expected:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    provided = authorization[len("Bearer ") :].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Invalid Bearer token")


def _get_onebot() -> OneBotV11Bot:
    for bot in nonebot.get_bots().values():
        if isinstance(bot, OneBotV11Bot):
            return bot
    raise HTTPException(status_code=503, detail="No OneBot v11 bot connected")


app = nonebot.get_app()
if isinstance(app, FastAPI):

    @app.post("/send_private_msg")
    async def send_private_msg(
        req: PrivateMsgRequest,
        authorization: str | None = Header(default=None),
    ) -> dict:
        _verify_token(authorization)
        bot = _get_onebot()
        data = await bot.send_private_msg(user_id=req.user_id, message=req.message)
        return {"status": "ok", "retcode": 0, "data": data}

    @app.post("/send_group_msg")
    async def send_group_msg(
        req: GroupMsgRequest,
        authorization: str | None = Header(default=None),
    ) -> dict:
        _verify_token(authorization)
        bot = _get_onebot()
        data = await bot.send_group_msg(group_id=req.group_id, message=req.message)
        return {"status": "ok", "retcode": 0, "data": data}
