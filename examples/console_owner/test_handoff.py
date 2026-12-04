"""Run with pytest against a local Git checkout containing the released Meta bundle."""

import asyncio
import hmac
import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response
from handoff import Binding, OwnerHandoffs
from playwright.async_api import async_playwright, expect

META = Path(os.getenv("META_SOURCE", "../meerkat"))
PIN = "36533a7c8a5f7d12875c1fe512daf56a5332fe44"


@pytest.fixture
def host():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
    clock = [time.time()]
    jobs = []
    live = [True]
    driver = {}
    sessions = {secrets.token_hex(20): (name, "studio") for name in ("owner", "other")}

    async def authenticate(request):
        return sessions.get(request.cookies.get("fixture_session"))

    async def verify(candidate):
        if candidate != binding or not live[0] or clock[0] >= candidate.expires:
            return False
        return await driver["verify"]() if driver else True

    async def deliver(candidate, username, secret):
        if not await verify(candidate):
            raise ValueError()
        if driver:
            await driver["fill"](secret)
        jobs.append((candidate.job, candidate.lease, "filled"))

    service = OwnerHandoffs(origin, authenticate, verify, deliver, lambda: clock[0])
    binding = Binding(
        "owner",
        "studio",
        "job-7",
        "artist",
        "r1",
        origin,
        "lease-1",
        "obs-2",
        False,
        clock[0] + 120,
    )
    service.register(binding)
    app = FastAPI()
    app.include_router(service.router)

    @app.get("/console")
    @app.get("/console/assets/{asset}")
    def bundle(asset: str = "index.html"):
        mime = {
            "index.html": "text/html",
            "console-app.js": "text/javascript",
            "console-app.css": "text/css",
        }
        if asset not in mime:
            return Response(status_code=404)
        content = subprocess.check_output(
            ["git", "-C", META, "show", f"{PIN}:meta/crates/meerkat-meta/console-dist/{asset}"]
        )
        return Response(content, media_type=mime[asset])

    @app.get("/owner/panel.js")
    async def panel():
        return Response(
            Path(__file__).with_name("panel.js").read_bytes(), media_type="text/javascript"
        )

    @app.get("/console/experience")
    async def experience(request: Request):
        scope = await authenticate(request)
        if not scope:
            return Response(status_code=401)
        return {
            "contract_version": "0.5.0",
            "runtime_id": "fixture",
            "storage_scope": scope[0],
            "console_config": {"panel_modules": ["/owner/panel.js"]},
            "console_policy": {},
            "agent_sidebar": {"live_snapshot": {"agents": []}},
            "activity_feed": {"filter_presets": [], "active_preset_id": "all"},
        }

    @app.get("/console/modules")
    async def modules():
        return {"modules": []}

    @app.post("/console/rpc")
    async def rpc(request: Request):
        data = await request.json()
        return {
            "jsonrpc": "2.0",
            "id": data.get("id"),
            "result": {"methods": [], "version": "fixture"},
        }

    @app.get("/fixture/login")
    async def login():
        return Response(
            '<form method="post" action="/fixture/done"><input type="password" '
            'name="password" aria-label="Fixture password"><button>Sign in</button></form>',
            media_type="text/html",
        )

    @app.post("/fixture/done")
    async def done(request: Request):
        if not hmac.compare_digest(await request.body(), driver["expected_form"]):
            return Response(status_code=403)
        return Response("Fixture signed in", media_type="text/html")

    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error", ws="none"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        yield origin, list(sessions), clock, jobs, live, driver
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


async def test_scope_replay_and_stale_binding(host):
    origin, (owner, other), _clock, jobs, live, _driver = host
    async with httpx.AsyncClient(base_url=origin, headers={"origin": origin}) as client:
        path = "/owner/sign-in"
        client.cookies.set("fixture_session", owner)
        item = (await client.get(path)).json()["requests"][0]
        body = {
            "id": item["id"],
            "ticket": item["ticket"],
            "username": None,
            "secret": secrets.token_hex(16),
        }
        client.cookies.set("fixture_session", other)
        assert (await client.get(path)).json()["requests"] == []
        assert (await client.post(path, json=body)).status_code == 404
        client.cookies.set("fixture_session", owner)
        assert (
            await client.post(path, json=body, headers={"origin": "https://foreign.example"})
        ).status_code == 403
        live[0] = False
        assert (await client.post(path, json=body)).status_code == 409
        live[0] = True
        assert (await client.post(path, json=body)).json() == {"phase": "delivered"}
        assert (await client.post(path, json=body)).status_code == 409
        assert jobs == [("job-7", "lease-1", "filled")]


async def test_expired(host):
    origin, (owner, _), clock, jobs, _live, _driver = host
    async with httpx.AsyncClient(
        base_url=origin, cookies={"fixture_session": owner}, headers={"origin": origin}
    ) as c:
        card = (await c.get("/owner/sign-in")).json()["requests"][0]
        clock[0] += 125
        assert (await c.get("/owner/sign-in")).json()["requests"] == []
        response = await c.post(
            "/owner/sign-in",
            json={
                "id": card["id"],
                "ticket": card["ticket"],
                "username": None,
                "secret": secrets.token_hex(16),
            },
        )
        assert response.status_code == 409
        assert not jobs


async def test_concurrent_submit_and_lost_acknowledgement(host):
    origin, (owner, _), _, jobs, _, driver = host
    attempts = []

    async def verify():
        await asyncio.sleep(0.01)
        return True

    async def lost_ack(_value):
        attempts.append(True)
        raise ConnectionError()

    driver.update(verify=verify, fill=lost_ack)
    async with httpx.AsyncClient(
        base_url=origin, cookies={"fixture_session": owner}, headers={"origin": origin}
    ) as client:
        path = "/owner/sign-in"
        card = (await client.get(path)).json()["requests"][0]
        body = {
            "id": card["id"],
            "ticket": card["ticket"],
            "username": None,
            "secret": secrets.token_hex(16),
        }
        replies = await asyncio.gather(client.post(path, json=body), client.post(path, json=body))
        assert [reply.status_code for reply in replies] == [409, 409]
        status = (await client.get(path)).json()["requests"][0]
        assert status["phase"] == "unknown" and "ticket" not in status
        assert (await client.post(path, json=body)).status_code == 409
        assert attempts == [True] and jobs == []


@pytest.mark.browser
async def test_stock_console_phone(host):
    origin, (owner, other), _, jobs, _live, driver = host
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        guest = await browser.new_page()
        await guest.goto(origin + "/fixture/login")
        loop = asyncio.get_running_loop()
        value = secrets.token_hex(16)

        async def verify_guest():
            return (
                guest.url == origin + "/fixture/login"
                and await guest.get_by_label("Fixture password").is_visible()
            )

        async def fill_guest(secret):
            if not await verify_guest() or secret != value:
                raise ValueError()
            await guest.get_by_label("Fixture password").fill(secret)

        async def on_guest(coro):
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))

        driver.update(
            expected_form=b"password=" + value.encode(),
            verify=lambda: on_guest(verify_guest()),
            fill=lambda secret: on_guest(fill_guest(secret)),
        )

        async def continue_fixture_job():
            async with asyncio.timeout(20):
                while ("job-7", "lease-1", "filled") not in jobs:
                    await asyncio.sleep(0.02)
            await guest.get_by_role("button", name="Sign in").click()
            await expect(guest.get_by_text("Fixture signed in")).to_be_visible()

        continuation = asyncio.create_task(continue_fixture_job())
        owner_context = await browser.new_context(viewport={"width": 390, "height": 844})
        page = await owner_context.new_page()
        await page.context.add_cookies(
            [
                {
                    "name": "fixture_session",
                    "value": owner,
                    "url": origin,
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
            ]
        )
        outsider = await browser.new_page(viewport={"width": 390, "height": 844})
        await outsider.context.add_cookies(
            [
                {
                    "name": "fixture_session",
                    "value": other,
                    "url": origin,
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
            ]
        )
        await outsider.goto(origin + "/console")
        await outsider.get_by_test_id("nav-custom-panel:computer/owner-signin").click()
        await expect(outsider.get_by_text("No pending sign-in requests.")).to_be_visible()
        await page.goto(origin + "/console")
        nav = page.get_by_test_id("nav-custom-panel:computer/owner-signin")
        await nav.click(timeout=5000)
        await expect(page.get_by_role("heading", name=origin)).to_be_visible()
        if capture := os.getenv("CONSOLE_OWNER_CAPTURE"):
            await page.screenshot(path=capture)
        # Disconnect this tab entirely, then reopen from the same authenticated browser.

        reopened = await owner_context.new_page()
        await page.close()
        page = reopened
        await page.goto(origin + "/console")
        if not await page.get_by_text("Job job-7").count():
            await page.get_by_test_id("nav-custom-panel:computer/owner-signin").click()
        await expect(page.get_by_text("Job job-7")).to_be_visible()
        await page.get_by_label("Password or code").fill(value)
        await page.get_by_role("button", name="Send once").click()
        await expect(page.get_by_text("Delivered", exact=True)).to_be_visible()
        await page.reload()
        await expect(page.get_by_text("delivered", exact=True)).to_be_visible()
        assert await page.get_by_label("Password or code").count() == 0
        assert jobs == [("job-7", "lease-1", "filled")]
        # The fixture job receives only status and continues in its original browser tab.
        await continuation
        await browser.close()
