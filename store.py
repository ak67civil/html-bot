"""Admin storage. Uses MongoDB when MONGO_URI is set, otherwise keeps admins in memory."""
from __future__ import annotations

import logging
from typing import List, Set

log = logging.getLogger(__name__)


class AdminStore:
    def __init__(self, owner_id: int, mongo_uri: str = "", db_name: str = "test_pdf_bot"):
        self.owner_id = owner_id
        self._admins: Set[int] = set()
        self._collection = None
        if mongo_uri:
            try:
                from motor.motor_asyncio import AsyncIOMotorClient
                self._collection = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=8000)[db_name]["admins"]
            except Exception as exc:
                log.error("MongoDB unavailable (%s); admins will not survive a restart", exc)
        else:
            log.warning("MONGO_URI is not set; admins will not survive a restart")

    @property
    def persistent(self) -> bool:
        return self._collection is not None

    async def load(self) -> None:
        if self._collection is None:
            return
        try:
            self._admins = {int(doc["_id"]) async for doc in self._collection.find()}
        except Exception as exc:
            log.error("Could not load admins: %s", exc)

    def is_owner(self, user_id: int) -> bool:
        return user_id == self.owner_id

    def is_allowed(self, user_id: int) -> bool:
        return self.is_owner(user_id) or user_id in self._admins

    def admins(self) -> List[int]:
        return sorted(self._admins)

    async def add(self, user_id: int) -> bool:
        if user_id == self.owner_id or user_id in self._admins:
            return False
        self._admins.add(user_id)
        if self._collection is not None:
            await self._collection.update_one({"_id": user_id}, {"$set": {"_id": user_id}}, upsert=True)
        return True

    async def remove(self, user_id: int) -> bool:
        if user_id not in self._admins:
            return False
        self._admins.discard(user_id)
        if self._collection is not None:
            await self._collection.delete_one({"_id": user_id})
        return True
