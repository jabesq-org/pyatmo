"""Exercise webhook registration through a stateful local HTTP test server."""

import asyncio

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
import pytest

from pyatmo import WebhookRegistration
from pyatmo.auth import AbstractAsyncAuth
from pyatmo.exceptions import ApiError

URL_A = "https://first.example.org/callback"
URL_B = "https://second.example.org/callback"


class _WireAuth(AbstractAsyncAuth):
    async def async_get_access_token(self) -> str:
        return "test-token"


class _WebhooksServer:
    def __init__(self):
        self.urls = []
        self.methods = []
        self.get_status = 200
        self.post_error = None
        self.simulate_get_race = None
        self.activation_count = 0

    async def handle(self, request):
        """Dispatch an actual HTTP request to the simulated Netatmo endpoint."""
        self.methods.append(request.method)
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.method == "GET":
            return self.handle_get()
        if request.method == "POST":
            return await self.handle_post(request)
        if request.method == "PUT":
            return await self.handle_put(request)
        if request.method == "DELETE":
            self.urls = []
            return web.json_response({"status": "ok"})
        raise AssertionError(request.method)

    def handle_get(self):
        """Return the current registration or the injected listing error."""
        if self.get_status != 200:
            return web.json_response(
                {"error": {"code": "WH500", "message": "listing failed"}},
                status=self.get_status,
            )
        before = list(self.urls)
        if self.simulate_get_race is not None:
            self.urls = [self.simulate_get_race]
            self.simulate_get_race = None
        return web.json_response(
            {"status": "ok", "body": [{"url": url} for url in before]}
        )

    async def handle_post(self, request):
        """Register a URL or return a real-shaped 409 conflict response."""
        if self.post_error:
            return web.json_response(
                {"error": {"code": self.post_error, "message": "rejected"}},
                status=409,
            )
        url = (await request.json())["url"]
        if not url.startswith("https://"):
            return web.json_response(
                {"error": {"code": "WH006", "message": "invalid url"}},
                status=400,
            )
        if self.urls:
            return web.json_response(
                {"error": {"code": "WH009", "message": "webhook limit"}},
                status=409,
            )
        self.urls = [url]
        self.activation_count += 1
        return web.json_response({"status": "ok"})

    async def handle_put(self, request):
        """Replace registered URL objects atomically for this test server."""
        items = await request.json()
        if not isinstance(items, list) or any(
            not x["url"].startswith("https://") for x in items
        ):
            return web.json_response(
                {"error": {"code": "WH006", "message": "invalid url"}},
                status=400,
            )
        self.urls = [item["url"] for item in items]
        self.activation_count += 1
        return web.json_response({"status": "ok"})


@pytest.fixture
async def wire_server():
    stub = _WebhooksServer()
    app = web.Application()
    app.router.add_route("*", "/webhooks/v1", stub.handle)
    async with TestServer(app) as server:
        yield stub, str(server.make_url("/"))


async def test_local_http_registration_same_url_and_explicit_replacement(wire_server):
    """Use real HTTP transport and check every request, not just mocks."""
    server, base_url = wire_server
    async with ClientSession() as session:
        auth = _WireAuth(session, base_url=base_url)
        registered = await auth.async_addwebhook(URL_A)
        assert registered is WebhookRegistration.REGISTERED
        assert server.urls == [URL_A]
        assert server.methods == ["POST"]

        server.methods.clear()
        unchanged = await auth.async_addwebhook(URL_A)
        assert unchanged is WebhookRegistration.ALREADY_REGISTERED
        assert server.urls == [URL_A]
        assert server.methods == ["POST", "GET"]
        assert server.activation_count == 1

        server.methods.clear()
        with pytest.raises(ApiError) as conflict:
            await auth.async_addwebhook(URL_B)
        assert conflict.value.status == 409
        assert conflict.value.code == "WH009"
        assert server.urls == [URL_A]
        assert server.methods == ["POST", "GET"]

        server.methods.clear()
        replaced = await auth.async_addwebhook(URL_B, replace=True)
        assert replaced is WebhookRegistration.REPLACED
        assert server.urls == [URL_B]
        assert server.methods == ["PUT"]
        assert server.activation_count == 2

        server.methods.clear()
        await auth.async_dropwebhook()
        assert server.urls == []
        assert server.methods == ["DELETE"]


async def test_local_http_replace_with_nothing_registered_sends_only_a_put(
    wire_server,
):
    """replace=True on an empty registration registers with a single PUT.

    Measured live on 2026-12-02 (#723): Netatmo answers such a PUT with 200,
    registers the URL and sends an activation, so no POST fallback is needed.
    """
    server, base_url = wire_server
    async with ClientSession() as session:
        auth = _WireAuth(session, base_url=base_url)
        result = await auth.async_addwebhook(URL_A, replace=True)
        assert result is WebhookRegistration.REPLACED
        assert server.urls == [URL_A]
        assert server.methods == ["PUT"]
        assert server.activation_count == 1


async def test_local_http_failures_do_not_destroy_registration(wire_server):
    """Test malformed payloads, GET failures, and unrelated conflicts over HTTP."""
    server, base_url = wire_server
    async with ClientSession() as session:
        auth = _WireAuth(session, base_url=base_url)
        await auth.async_addwebhook(URL_A)
        server.methods.clear()

        with pytest.raises(ApiError) as bad_url:
            await auth.async_addwebhook("not a valid url", replace=True)
        assert bad_url.value.code == "WH006"
        assert server.urls == [URL_A]
        assert server.methods == ["PUT"]

        server.methods.clear()
        server.get_status = 503
        with pytest.raises(ApiError) as failed_listing:
            await auth.async_addwebhook(URL_A)
        assert failed_listing.value.status == 503
        assert server.methods == ["POST", "GET"]
        assert server.urls == [URL_A]
        server.get_status = 200

        server.methods.clear()
        server.post_error = "WH004"
        with pytest.raises(ApiError) as other_conflict:
            await auth.async_addwebhook(URL_B)
        assert other_conflict.value.code == "WH004"
        assert server.methods == ["POST"]
        assert server.urls == [URL_A]


async def test_local_http_stale_get_never_overwrites_another_client(wire_server):
    """If a rival takes over during GET, there must not be a following PUT."""
    server, base_url = wire_server
    async with ClientSession() as session:
        auth = _WireAuth(session, base_url=base_url)
        await auth.async_addwebhook(URL_A)
        server.methods.clear()
        server.simulate_get_race = URL_B
        await auth.async_addwebhook(URL_A)
        assert server.urls == [URL_B]
        assert server.methods == ["POST", "GET"]


async def test_local_http_concurrent_clients_cannot_both_take_over(wire_server):
    """Two competing registrations leave exactly one winner, no destructive PUT."""
    server, base_url = wire_server
    async with ClientSession() as session:
        auth_a = _WireAuth(session, base_url=base_url)
        auth_b = _WireAuth(session, base_url=base_url)
        results = await asyncio.gather(
            auth_a.async_addwebhook(URL_A),
            auth_b.async_addwebhook(URL_B),
            return_exceptions=True,
        )
        assert sum(r is WebhookRegistration.REGISTERED for r in results) == 1
        errors = [r for r in results if isinstance(r, ApiError)]
        assert len(errors) == 1
        assert errors[0].status == 409
        assert server.urls in ([URL_A], [URL_B])
        assert server.activation_count == 1
        assert "PUT" not in server.methods
        assert "DELETE" not in server.methods


async def test_local_http_simultaneous_same_url_only_activates_once(wire_server):
    """Two clients registering an identical URL do not replace each other."""
    server, base_url = wire_server
    async with ClientSession() as session:
        first = _WireAuth(session, base_url=base_url)
        second = _WireAuth(session, base_url=base_url)
        result = await asyncio.gather(
            first.async_addwebhook(URL_A),
            second.async_addwebhook(URL_A),
        )
        assert set(result) == {
            WebhookRegistration.REGISTERED,
            WebhookRegistration.ALREADY_REGISTERED,
        }
        assert server.urls == [URL_A]
        assert server.activation_count == 1
        assert server.methods.count("POST") == 2
        assert server.methods.count("GET") == 1
        assert "PUT" not in server.methods
        assert "DELETE" not in server.methods


async def test_local_http_repeated_competing_registration_never_overwrites(
    wire_server,
):
    """Repeated competing real HTTP requests cannot force a URL takeover."""
    server, base_url = wire_server
    async with ClientSession() as session:
        first = _WireAuth(session, base_url=base_url)
        second = _WireAuth(session, base_url=base_url)
        for _ in range(12):
            server.urls = []
            server.methods.clear()
            server.activation_count = 0
            results = await asyncio.gather(
                first.async_addwebhook(URL_A),
                second.async_addwebhook(URL_B),
                return_exceptions=True,
            )
            assert sum(r is WebhookRegistration.REGISTERED for r in results) == 1
            assert sum(isinstance(r, ApiError) for r in results) == 1
            assert server.urls in ([URL_A], [URL_B])
            assert server.activation_count == 1
            assert server.methods.count("POST") == 2
            assert server.methods.count("GET") == 1
            assert "PUT" not in server.methods
            assert "DELETE" not in server.methods
