"""The web server. It only listens on this computer."""

import json
from pathlib import Path

import aiohttp
from aiohttp import WSMsgType, web

from .session import Session
from .shop import Shop

HERE = Path(__file__).parent
STATIC = HERE / "static"
LOCAL = {"localhost", "127.0.0.1"}


@web.middleware
async def local_only(request, handler):
    """Stop other websites open in the same browser from reading orders or spending on the key."""
    origin = request.headers.get("Origin")
    if request.url.host not in LOCAL or (origin and origin != f"http://{request.host}"):
        raise web.HTTPForbidden(text="Spot only answers its own pages.")
    return await handler(request)


async def security_headers(request, response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-cache"


def make_app(data_dir, key, base_url="https://api.openai.com", ask_after=60, end_after=30, tick=1):
    data_dir.mkdir(parents=True, exist_ok=True)
    shop = Shop(data_dir / "spot.db", HERE / "menu.json")
    app = web.Application(middlewares=[local_only])
    app.on_response_prepare.append(security_headers)
    http = web.AppKey("http", aiohttp.ClientSession)
    pages = {}  # open customer page -> its session

    async def lifespan(app):
        app[http] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        yield
        await app[http].close()
        shop.close()

    async def close_pages(app):
        for ws, session in list(pages.items()):
            await session.close()
            await ws.close()

    app.cleanup_ctx.append(lifespan)
    app.on_shutdown.append(close_pages)

    async def customer(request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)

        async def send(message):
            if not ws.closed:
                try:
                    await ws.send_json(message)
                except ConnectionError:
                    pass

        session = Session(
            shop,
            request.app[http],
            key,
            base_url,
            send,
            data_dir / "conversations.log",
            ask_after,
            end_after,
            tick,
        )
        pages[ws] = session
        try:
            await session.push()
            async for msg in ws:
                if msg.type is not WSMsgType.TEXT:
                    continue
                try:
                    message = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await session.command(message)
        finally:
            pages.pop(ws, None)
            await session.close()
        return ws

    async def orders(request):
        return web.json_response(shop.orders())

    async def set_done(request):
        try:
            done = (await request.json())["done"]
        except (ValueError, KeyError, TypeError):
            done = None
        if not isinstance(done, bool):
            raise web.HTTPBadRequest(text='Send {"done": true} or {"done": false}.')
        if not shop.set_done(int(request.match_info["number"]), done):
            raise web.HTTPNotFound(text="No such order.")
        return web.json_response({"ok": True})

    async def page(request):
        return web.FileResponse(STATIC / ("barista.html" if request.path == "/barista" else "index.html"))

    app.router.add_get("/", page)
    app.router.add_get("/barista", page)
    app.router.add_get("/ws", customer)
    app.router.add_get("/api/orders", orders)
    app.router.add_post(r"/api/orders/{number:\d{1,15}}", set_done)
    app.router.add_static("/static", STATIC)
    return app
