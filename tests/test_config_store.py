import asyncio
import io
import json
import zipfile

import httpx
import pytest

from volttron_installer.manage_instances import config_store

INSTANCE = {
    "name": "test",
    "web_bind_address": "https://example.test",
    "web_admin_user": "operator",
    "web_admin_pass": "test-only",
}


def _mock_config_api(monkeypatch, listed):
    calls = []
    client = httpx.AsyncClient

    def handler(request):
        calls.append(request)
        if request.url.path == "/authenticate":
            assert request.method == "POST"
            return httpx.Response(200, json={"access_token": "test-only"})
        assert request.headers["Authorization"] == "BEARER test-only"
        prefix = "/vui/platforms/test/agents/platform.driver/configs"
        assert request.url.path == prefix or request.url.path.startswith(prefix + "/")
        if request.method == "GET" and request.url.path == prefix:
            return httpx.Response(200, json=listed)
        if request.method == "GET":
            assert request.headers["Accept"] == "text/plain"
            return httpx.Response(200, text="point,value\nexample,1\n", headers={"Config-Type": "csv"})
        return httpx.Response(201 if request.method == "POST" else 204)

    monkeypatch.setattr(
        config_store.httpx, "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )
    return calls


def test_create_refuses_to_overwrite_existing_config_even_under_different_case(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"links": {"Points.csv": "unused"}})

    with pytest.raises(config_store.ConfigStoreError, match="already exists"):
        asyncio.run(config_store.save_config(INSTANCE, "platform.driver", " /POINTS.csv/ ", "updated", "text/csv", False))

    assert [request.method for request in calls] == ["POST", "GET"]


def test_explicit_overwrite_uses_put_with_config_body(monkeypatch):
    calls = _mock_config_api(monkeypatch, [])

    asyncio.run(config_store.save_config(INSTANCE, "platform.driver", "config", "{}", "application/json", True))

    assert [request.method for request in calls] == ["POST", "PUT"]
    assert calls[-1].url.path.endswith("/configs/config")
    assert calls[-1].headers["Content-Type"] == "application/json"
    assert calls[-1].content == b"{}"


def test_new_config_fails_closed_on_unexpected_list_response(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"error": "update in progress"})

    with pytest.raises(config_store.ConfigStoreError, match="invalid config list"):
        asyncio.run(config_store.save_config(INSTANCE, "platform.driver", "config", "{}", "application/json", False))

    assert [request.method for request in calls] == ["POST", "GET"]


def test_create_passes_the_config_name_and_plain_csv_body(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"links": {}})

    asyncio.run(config_store.save_config(
        INSTANCE, "platform.driver", "devices/site/building/unit", "point,value\n", "text/csv", False,
    ))

    assert [request.method for request in calls] == ["POST", "GET", "POST"]
    assert calls[-1].url.params["config-name"] == "devices/site/building/unit"
    assert calls[-1].headers["Content-Type"] == "text/csv"
    assert calls[-1].content == b"point,value\n"


def test_read_preserves_raw_text_and_config_type(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"links": {}})

    body, content_type = asyncio.run(config_store.get_config(INSTANCE, "platform.driver", "site/points.csv"))

    assert calls[-1].url.raw_path.endswith(b"/configs/site%2Fpoints.csv")
    assert (body, content_type) == ("point,value\nexample,1\n", "text/csv")


def test_delete_one_and_delete_store_use_dedicated_endpoints(monkeypatch):
    calls = _mock_config_api(monkeypatch, {"links": {}})

    asyncio.run(config_store.delete_config(INSTANCE, "platform.driver", "site/points.csv"))
    asyncio.run(config_store.delete_all_configs(INSTANCE, "platform.driver"))

    assert [request.method for request in calls] == ["POST", "DELETE", "POST", "DELETE"]
    assert calls[1].url.raw_path.endswith(b"/configs/site%2Fpoints.csv")
    assert calls[3].url.path.endswith("/configs")
    assert calls[3].url.params["all"] == "true"


def test_import_loads_registry_before_device_even_from_old_bundle():
    from volttron_installer.manage_instances.config_store_page import _uploaded_config_entries

    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("unit.config", '{"registry_config": "config://points.csv"}')
        archive.writestr("points.csv", "Volttron Point Name\nExample\n")
        archive.writestr("unit_README.txt", "Example bundle")

    entries = _uploaded_config_entries("legacy.zip", bundle.getvalue(), "platform.driver")
    assert [name for name, _, _ in entries] == ["points.csv", "devices/unit"]
