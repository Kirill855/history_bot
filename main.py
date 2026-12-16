import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiohttp import web

from config import BOT_TOKEN
from db import init_db
from handlers import router as game_router
from admin import router as admin_router
from multiplayer import router as mp_router

logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

dp.include_router(admin_router)
dp.include_router(mp_router)
dp.include_router(game_router)

# ---------- HTTP health endpoint для Render / UptimeRobot ----------

async def health(request):
    return web.Response(text="ok")

async def start_http_server():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"HTTP health server started on :{port}")

# ---------- Запуск ----------

async def main():
    init_db()
    await start_http_server()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())