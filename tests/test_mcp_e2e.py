"""Tests de bout en bout : un vrai client MCP parle au serveur en Streamable HTTP."""

import json

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from tests.conftest import next_monday

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def client_for(url, token):
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=10)
    return Client(streamable_http_client(url, http_client=http))


def payload(result):
    return json.loads(result.content[0].text)


async def test_lists_tools_with_annotations(live_server, make_token):
    async with client_for(live_server, make_token()) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == {"list_appointments", "list_available_slots", "book_appointment",
                          "reschedule_appointment", "cancel_appointment"}
    assert tools["cancel_appointment"].annotations.destructive_hint is True
    assert "tenant_id" not in json.dumps(tools["book_appointment"].input_schema)  # jamais exposé au LLM


@pytest.mark.parametrize("bad_token", [
    "pas-un-jwt",
    dict(exp_delta=-10),                    # expiré
    dict(secret="autre-secret-de-32-caracteres-minimum!"),  # mauvaise signature
    dict(aud="http://autre-serveur/mcp"),   # mauvaise audience
    dict(tenant=None),                      # pas de tenant_id
])
async def test_rejects_invalid_tokens(live_server, make_token, bad_token):
    token = bad_token if isinstance(bad_token, str) else make_token(**bad_token)
    async with httpx2.AsyncClient() as http:
        r = await http.post(live_server, headers={"Authorization": f"Bearer {token}"},
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


async def test_booking_flow_and_tenant_isolation(live_server, make_token):
    start = next_monday(11).isoformat(timespec="minutes")
    async with client_for(live_server, make_token(tenant="cabinet-a")) as a:
        booked = payload(await a.call_tool("book_appointment", {"client_name": "Alice", "start": start}))
        appt_id = booked["id"]

    async with client_for(live_server, make_token(tenant="cabinet-b")) as b:
        res = await b.call_tool("reschedule_appointment",
                                {"appointment_id": appt_id, "new_start": next_monday(15).isoformat()})
        assert res.is_error and "APPOINTMENT_NOT_FOUND" in res.content[0].text
        day = next_monday().date().isoformat()
        listing = payload(await b.call_tool("list_appointments",
                                            {"date_from": f"{day}T00:00", "date_to": f"{day}T23:59"}))
        assert listing["total"] == 0


async def test_read_only_token_cannot_write(live_server, make_token):
    async with client_for(live_server, make_token(scopes="calendar:read")) as c:
        res = await c.call_tool("book_appointment",
                                {"client_name": "Bob", "start": next_monday(12).isoformat(timespec="minutes")})
    assert res.is_error and "FORBIDDEN" in res.content[0].text


async def test_cancel_requires_confirmation(live_server, make_token):
    async with client_for(live_server, make_token(tenant="cabinet-c")) as c:
        appt = payload(await c.call_tool("book_appointment",
                                         {"client_name": "Chloé", "start": next_monday(16).isoformat(timespec="minutes")}))
        preview = payload(await c.call_tool("cancel_appointment", {"appointment_id": appt["id"]}))
        assert preview["status"] == "confirmation_required"
        done = payload(await c.call_tool("cancel_appointment", {"appointment_id": appt["id"], "confirm": True}))
        assert done["appointment"]["status"] == "cancelled"


async def test_rate_limit_blocks_mass_actions(live_server, make_token):
    monday = next_monday(9)
    async with client_for(live_server, make_token(tenant="cabinet-d", sub="bot")) as c:
        results = []
        for i in range(7):  # limite configurée à 5 écritures / minute dans les tests
            start = monday.replace(hour=9 + i).isoformat(timespec="minutes")
            results.append(await c.call_tool("book_appointment", {"client_name": f"C{i}", "start": start}))
    assert [r.is_error for r in results] == [False] * 5 + [True] * 2
    assert "RATE_LIMITED" in results[-1].content[0].text
