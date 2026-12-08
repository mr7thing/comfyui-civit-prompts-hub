"""Offline check for the /cph -> /cph/ redirect.

The bare /cph used to fall through to ComfyUI static file handler and come
back as an empty chunked 404, which iOS Safari reports as "invalid
response" instead of a missing page. The plugin now answers it with a
redirect to the real panel URL.

This check builds the real route table of the plugin and drives it over
HTTP: no ComfyUI, no browser, nothing written to disk.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_panel_redirect.py
"""

import importlib
import sys
import types
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

PKG_DIR = Path(__file__).parent

failures = []


def check(ok, message):
    print(("PASS  " if ok else "FAIL  ") + message)
    if not ok:
        failures.append(message)


def load_routes():
    """Import the route module without running the package __init__.

    __init__ pulls in the ComfyUI nodes, which need a running ComfyUI.
    The route module is enough here. The scheduler is stubbed so that its
    timer never starts and never talks to Civitai.
    """
    scheduler = types.ModuleType("cph.scheduler")

    class _AutoFetch:
        def start(self):
            return False

    scheduler.auto_fetch = _AutoFetch()

    package = types.ModuleType("cph")
    package.__path__ = [str(PKG_DIR)]
    package.scheduler = scheduler
    sys.modules["cph"] = package
    sys.modules["cph.scheduler"] = scheduler
    return importlib.import_module("cph.routes")


routes = load_routes()

# A stand-in for ComfyUI PromptServer: it hands out the route table of a
# throwaway application, which is all register() needs.
app = web.Application()
# ComfyUI keeps its routes in a RouteTableDef, so the plugin registers
# into one too: routes.get("/cph/")(handler) is that style.
route_table = web.RouteTableDef()
server_module = types.ModuleType("server")


class _Server:
    def __init__(self):
        self.routes = route_table


class PromptServer:
    pass


# ComfyUI keeps the running server in a plain class attribute.
PromptServer.instance = _Server()


server_module.PromptServer = PromptServer
sys.modules["server"] = server_module

routes.register()

# The routes go into the application only after they are registered.
app.add_routes(route_table)


async def drive():
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        response = await client.get("/cph", allow_redirects=False)
        check(response.status in (301, 302),
              f"/cph answers with a redirect (got {response.status})")
        location = response.headers.get("Location", "")
        check(location.endswith("/cph/"),
              f"/cph points at the panel (Location: {location!r})")

        response = await client.get("/cph/", allow_redirects=False)
        check(response.status == 200, f"/cph/ still serves the panel (got {response.status})")
        check("text/html" in response.headers.get("Content-Type", ""),
              "the panel is served as html")

        response = await client.get("/cph/panel.js", allow_redirects=False)
        check(response.status == 200, "the catch-all still serves the panel script")

        response = await client.get("/cph/nope.txt", allow_redirects=False)
        check(response.status == 404, "the catch-all still refuses unknown files")

        response = await client.get("/cph", allow_redirects=True)
        check(response.status == 200,
              "a browser that follows the redirect lands on the panel")
    finally:
        await client.close()


import asyncio

asyncio.run(drive())

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
