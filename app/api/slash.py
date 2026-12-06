"""Slash commands API (P-38): command metadata for UI autocomplete."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.slash import get_slash_registry

router = APIRouter(prefix="/slash", tags=["slash"])


class SlashCommandInfo(BaseModel):
    """Public metadata for one registered slash command."""

    name: str
    usage: str
    description: str
    read_only: bool


@router.get("/commands", response_model=list[SlashCommandInfo])
async def list_commands() -> list[SlashCommandInfo]:
    """Return the registered commands; clients never build presets themselves."""
    return [
        SlashCommandInfo(
            name=item["name"],
            usage=item["usage"],
            description=item["description"],
            read_only=item["read_only"],
        )
        for item in get_slash_registry().describe()
    ]
