"""После добавления и удаления вещи капсула снова рисуется с сохранённым полом."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.routers.wardrobe import capsule_add_item_handler, capsule_remove_item_handler


class CapsuleGenderRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def _callback(self, data: str):
        callback = AsyncMock()
        callback.data = data
        callback.from_user.id = 4
        callback.message = AsyncMock()
        return callback

    async def test_add_and_remove_pass_saved_gender(self) -> None:
        capsule = {"id": 3, "name": "Офис", "icon": "💊"}
        items = [{"id": 9, "category": "top", "display_name": "Рубашка"}]
        with patch("bot.routers.wardrobe.add_item_to_capsule", new=AsyncMock(return_value=True)), patch(
            "bot.routers.wardrobe.remove_item_from_capsule", new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.get_capsule_by_id", new=AsyncMock(return_value=capsule),
        ), patch(
            "bot.routers.wardrobe.get_capsule_items", new=AsyncMock(return_value=items),
        ), patch(
            "bot.routers.wardrobe._profile_gender", new=AsyncMock(return_value="male"),
        ), patch(
            "bot.routers.wardrobe._show_capsule", new=AsyncMock(),
        ) as show:
            await capsule_add_item_handler(await self._callback("capsule:additem:3:9"))
            await capsule_remove_item_handler(await self._callback("capsule:rmitem:3:9"))
        self.assertEqual(show.await_count, 2)
        for call in show.await_args_list:
            self.assertEqual(call.kwargs["gender"], "male")


if __name__ == "__main__":
    unittest.main()
