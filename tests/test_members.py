"""Share on LinkedIn (``members``): member URN lookup, post shapes, uploads, safety.

Every request is mocked; the upload URLs, URNs and files are placeholders.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from conftest import ACCOUNT_ID, make_settings, route
from test_mcp_and_cli import call, read_only_hint, tool_names

from linkedin_marketing import LinkedInClient, MemberUrnNotResolvedError
from linkedin_marketing.config import API_ROOT, Settings
from linkedin_marketing.errors import (
    ApiError,
    AuthError,
    ConfigError,
    ModuleDisabledError,
    RateLimitError,
    WriteRefusedError,
)
from linkedin_marketing.mcp.server import build_server
from linkedin_marketing.resources import members as members_module

MEMBER = "urn:li:person:AbC123xYz"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
UPLOAD_HOST = "https://www.linkedin.com"
IMAGE_URN = "urn:li:image:C4E10AQFoyyAjHPMQuQ"
SECOND_IMAGE_URN = "urn:li:image:C4E10AQG7uz0yPJh588"
DOCUMENT_URN = "urn:li:document:D5510AQHXjcP8QBYD9A"
POST_URN = "urn:li:share:6844785523593134080"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
PDF = b"%PDF-1.7\n" + b"\x00" * 16


def upload_url(asset: str) -> str:
    return f"{UPLOAD_HOST}/dms-uploads/{asset}/uploaded-image/0?ca=vector&cn=uploads&ut=SIGNED"


def write_file(tmp_path, name: str, content: bytes):
    path = tmp_path / name
    path.write_bytes(content)
    return path


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path, member_urn=MEMBER)


@pytest.fixture
def client(settings, api):
    with LinkedInClient(settings, httpx.Client()) as wired:
        yield wired


def mock_upload(api, endpoint: str, field: str, urn: str):
    """Mock one initializeUpload and its PUT; return both routes."""
    asset = urn.rpartition(":")[2]
    initialize = api.route(
        method="POST",
        url__startswith=f"{API_ROOT}{endpoint}",
        params={"action": "initializeUpload"},
    ).mock(
        return_value=httpx.Response(
            200, json={"value": {"uploadUrl": upload_url(asset), field: urn}}
        )
    )
    put = api.put(url__startswith=f"{UPLOAD_HOST}/dms-uploads/{asset}/").mock(
        return_value=httpx.Response(201)
    )
    return initialize, put


def mock_post(api, status: int = 201, **response):
    return api.route(method="POST", url=f"{API_ROOT}/posts").mock(
        return_value=httpx.Response(status, headers={"x-restli-id": POST_URN}, **response)
    )


def sent_json(route_mock, index: int = -1) -> dict:
    return json.loads(route_mock.calls[index].request.content)


class TestMemberUrn:
    def test_env_urn_needs_no_request(self, client, api):
        assert client.members.whoami() == {
            "person_urn": MEMBER,
            "source": "LINKEDIN_MEMBER_URN",
        }

    def test_malformed_env_urn_is_a_config_error(self):
        with pytest.raises(ConfigError, match="LINKEDIN_MEMBER_URN"):
            Settings.from_env({"LINKEDIN_MEMBER_URN": "urn:li:organization:1"})

    def test_userinfo_is_unversioned_and_cached(self, tmp_path, api):
        userinfo = api.get(USERINFO_URL).mock(
            return_value=httpx.Response(200, json={"sub": "AbC123xYz", "name": "Example"})
        )
        with LinkedInClient(make_settings(tmp_path), httpx.Client()) as wired:
            assert wired.members.person_urn() == MEMBER
            assert wired.members.whoami()["source"] == "userinfo"
        assert userinfo.call_count == 1
        headers = userinfo.calls[0].request.headers
        assert "linkedin-version" not in headers
        assert headers["authorization"].startswith("Bearer ")

    def test_falls_back_to_authenticated_ad_account_user(self, tmp_path, api):
        api.get(USERINFO_URL).mock(return_value=httpx.Response(403, json={"status": 403}))
        users = route(
            api,
            "GET",
            "/adAccountUsers",
            json={
                "elements": [
                    {
                        "account": f"urn:li:sponsoredAccount:{ACCOUNT_ID}",
                        "user": MEMBER,
                        "role": "VIEWER",
                    }
                ]
            },
        )
        with LinkedInClient(make_settings(tmp_path), httpx.Client()) as wired:
            assert wired.members.whoami() == {"person_urn": MEMBER, "source": "adAccountUsers"}
        assert users.calls[0].request.url.query.decode() == "q=authenticatedUser"

    def test_non_auth_userinfo_failure_still_falls_back(self, tmp_path, api):
        api.get(USERINFO_URL).mock(return_value=httpx.Response(404, json={}))
        route(api, "GET", "/adAccountUsers", json={"elements": [{"user": MEMBER}]})
        with LinkedInClient(make_settings(tmp_path), httpx.Client()) as wired:
            assert wired.members.whoami()["source"] == "adAccountUsers"

    def test_unresolved_names_every_attempt(self, tmp_path, api):
        api.get(USERINFO_URL).mock(return_value=httpx.Response(403, json={}))
        route(api, "GET", "/adAccountUsers", status=403)
        with (
            LinkedInClient(make_settings(tmp_path), httpx.Client()) as wired,
            pytest.raises(MemberUrnNotResolvedError) as caught,
        ):
            wired.members.create_post("Hello")
        assert set(caught.value.attempts) == {"userinfo", "adAccountUsers"}
        assert "LINKEDIN_MEMBER_URN" in str(caught.value)


class TestPostShapes:
    def test_text_post_dry_run_escapes_and_sends_nothing(self, client, api):
        post = mock_post(api)
        result = client.members.create_post(
            "Q4 results (draft) #data @team", visibility="connections"
        )
        assert result.dry_run is True
        assert not post.called
        body = result.request["json"]
        assert body == {
            "author": MEMBER,
            "commentary": "Q4 results \\(draft\\) \\#data \\@team",
            "visibility": "CONNECTIONS",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        assert result.request["url"] == f"{API_ROOT}/posts"
        assert result.request["headers"]["LinkedIn-Version"] == client.settings.api_version
        assert "connections" in result.warning
        assert "cannot schedule" in result.warning

    def test_escape_false_keeps_little_markup(self, client):
        result = client.members.create_post(
            "Thanks @[Example Ltd](urn:li:organization:5)", escape=False
        )
        assert result.request["json"]["commentary"] == (
            "Thanks @[Example Ltd](urn:li:organization:5)"
        )

    def test_article_with_thumbnail_dry_run_uses_placeholder(self, client, api, tmp_path):
        thumb = write_file(tmp_path, "thumb.png", PNG)
        result = client.members.create_post(
            "Read this",
            link_url="https://example.com/guide",
            link_title="The guide",
            link_description="Short description",
            link_thumbnail=thumb,
        )
        article = result.request["json"]["content"]["article"]
        assert article == {
            "source": "https://example.com/guide",
            "title": "The guide",
            "description": "Short description",
            "thumbnail": "<urn:li:image from uploading thumb.png>",
        }
        assert result.summary["uploads"] == [{"kind": "image", "file": "thumb.png", "bytes": 24}]
        assert result.summary["content_type"] == "article"

    def test_confirmed_single_image_uploads_then_posts(self, client, api, tmp_path, settings):
        image = write_file(tmp_path, "chart.png", PNG)
        initialize, put = mock_upload(api, "/images", "image", IMAGE_URN)
        post = mock_post(api)
        result = client.members.create_post(
            "Chart", images=[image], image_alt_texts=["Bar chart"], confirm=True
        )
        assert sent_json(initialize) == {"initializeUploadRequest": {"owner": MEMBER}}
        upload = put.calls[0].request
        assert upload.content == PNG
        assert upload.url.query.decode() == "ca=vector&cn=uploads&ut=SIGNED"
        assert upload.headers["authorization"].startswith("Bearer ")
        assert upload.headers["content-type"] == "application/octet-stream"
        assert "linkedin-version" not in upload.headers
        assert sent_json(post)["content"] == {"media": {"id": IMAGE_URN, "altText": "Bar chart"}}
        assert result.dry_run is False
        assert result.created_id == POST_URN
        assert result.summary["uploaded"] == [IMAGE_URN]
        audit = settings.audit_log_path.read_text()
        assert "upload_image_file" in audit
        assert "SIGNED" not in audit
        assert "Chart" not in audit

    def test_confirmed_multi_image_keeps_order(self, client, api, tmp_path):
        first = write_file(tmp_path, "one.png", PNG)
        second = write_file(tmp_path, "two.jpg", JPEG)
        api.route(
            method="POST",
            url__startswith=f"{API_ROOT}/images",
            params={"action": "initializeUpload"},
        ).mock(
            side_effect=[
                httpx.Response(
                    200, json={"value": {"uploadUrl": upload_url("A"), "image": IMAGE_URN}}
                ),
                httpx.Response(
                    200, json={"value": {"uploadUrl": upload_url("B"), "image": SECOND_IMAGE_URN}}
                ),
            ]
        )
        api.put(url__startswith=f"{UPLOAD_HOST}/dms-uploads/").mock(
            return_value=httpx.Response(201)
        )
        post = mock_post(api)
        client.members.create_post("Two", images=[first, second], confirm=True)
        assert sent_json(post)["content"] == {
            "multiImage": {"images": [{"id": IMAGE_URN}, {"id": SECOND_IMAGE_URN}]}
        }

    def test_confirmed_document_post(self, client, api, tmp_path):
        deck = write_file(tmp_path, "deck.pdf", PDF)
        initialize, put = mock_upload(api, "/documents", "document", DOCUMENT_URN)
        post = mock_post(api)
        client.members.create_post("Slides", document=deck, document_title="Q4 deck", confirm=True)
        assert initialize.called
        assert put.calls[0].request.content == PDF
        assert sent_json(post)["content"] == {"media": {"title": "Q4 deck", "id": DOCUMENT_URN}}

    def test_dry_run_with_files_uploads_nothing(self, client, api, tmp_path):
        deck = write_file(tmp_path, "deck.pdf", PDF)
        initialize, put = mock_upload(api, "/documents", "document", DOCUMENT_URN)
        result = client.members.create_post("Slides", document=deck)
        assert not initialize.called
        assert not put.called
        assert result.request["json"]["content"]["media"] == {
            "title": "deck.pdf",
            "id": "<urn:li:document from uploading deck.pdf>",
        }

    def test_repost_body(self, client):
        result = client.members.repost(POST_URN, "Worth a read")
        body = result.request["json"]
        assert body["reshareContext"] == {"parent": POST_URN}
        assert "content" not in body
        assert result.summary["content_type"] == "repost"

    def test_delete_dry_run_then_confirmed(self, client, api, settings):
        encoded = "urn%3Ali%3Ashare%3A6844785523593134080"
        delete = api.delete(f"{API_ROOT}/posts/{encoded}").mock(return_value=httpx.Response(204))
        dry = client.members.delete_post(POST_URN)
        assert dry.dry_run is True
        assert not delete.called
        assert dry.request["method"] == "DELETE"
        assert dry.request["headers"]["X-RestLi-Method"] == "DELETE"
        assert "permanently" in dry.warning
        done = client.members.delete_post(POST_URN, confirm=True)
        assert done.status_code == 204
        assert delete.calls[0].request.headers["x-restli-method"] == "DELETE"
        assert '"post_urn": "urn:li:share:6844785523593134080"' in (
            settings.audit_log_path.read_text()
        )


class TestSafetyAndValidation:
    def test_read_only_refuses_before_any_upload(self, tmp_path, api):
        image = write_file(tmp_path, "chart.png", PNG)
        initialize, _ = mock_upload(api, "/images", "image", IMAGE_URN)
        settings = make_settings(tmp_path, member_urn=MEMBER, read_only=True)
        with (
            LinkedInClient(settings, httpx.Client()) as wired,
            pytest.raises(WriteRefusedError) as caught,
        ):
            wired.members.create_post("Chart", images=[image], confirm=True)
        assert caught.value.reason == "read_only_mode"
        assert not initialize.called

    def test_read_only_refuses_delete(self, tmp_path, api):
        settings = make_settings(tmp_path, member_urn=MEMBER, read_only=True)
        with (
            LinkedInClient(settings, httpx.Client()) as wired,
            pytest.raises(WriteRefusedError, match="LINKEDIN_READ_ONLY"),
        ):
            wired.members.delete_post(POST_URN, confirm=True)

    def test_module_must_be_enabled(self, tmp_path, api):
        settings = make_settings(tmp_path, modules=("ads",))
        with LinkedInClient(settings, httpx.Client()) as wired, pytest.raises(ModuleDisabledError):
            _ = wired.members

    @pytest.mark.parametrize(
        ("kwargs", "reason"),
        [
            ({"text": "   "}, "invalid_input"),
            ({"text": "#" * 1501}, "invalid_input"),
            ({"text": "Hi", "visibility": "LOGGED_IN"}, "invalid_input"),
            ({"text": "Hi", "link_url": "ftp://example.com"}, "invalid_input"),
            ({"text": "Hi", "link_url": "https://e.com", "document": "x.pdf"}, "invalid_input"),
            ({"text": "Hi", "images": ["missing.png"]}, "file_not_found"),
        ],
    )
    def test_invalid_input_refused(self, client, api, kwargs, reason):
        post = mock_post(api)
        with pytest.raises(WriteRefusedError) as caught:
            client.members.create_post(**kwargs)
        assert caught.value.reason == reason
        assert not post.called

    def test_text_limit_counts_escapes(self, client):
        assert client.members.create_post("a" * 3000).summary["characters"] == 3000
        with pytest.raises(WriteRefusedError, match="as sent"):
            client.members.create_post("a" * 2999 + "#")

    def test_file_checks(self, client, tmp_path):
        fake_png = write_file(tmp_path, "fake.png", b"not an image")
        with pytest.raises(WriteRefusedError) as caught:
            client.members.create_post("Hi", images=[fake_png])
        assert caught.value.reason == "unsupported_file_type"
        webp = write_file(tmp_path, "photo.webp", b"RIFF")
        with pytest.raises(WriteRefusedError, match=r"\.gif, \.jpeg, \.jpg, \.png"):
            client.members.create_post("Hi", images=[webp])
        png = write_file(tmp_path, "ok.png", PNG)
        with pytest.raises(WriteRefusedError, match="2-20 images"):
            client.members.create_post("Hi", images=[png] * 21)
        with pytest.raises(WriteRefusedError, match="listed twice"):
            client.members.create_post("Hi", images=[png, png])
        with pytest.raises(WriteRefusedError, match="needs link_url"):
            client.members.create_post("Hi", link_thumbnail=png)

    def test_document_size_cap(self, client, tmp_path):
        big = tmp_path / "big.pdf"
        with big.open("wb") as handle:
            handle.write(b"%PDF")
            handle.truncate(members_module.MAX_DOCUMENT_BYTES + 1)
        with pytest.raises(WriteRefusedError) as caught:
            client.members.create_post("Hi", document=big)
        assert caught.value.reason == "file_too_large"

    @pytest.mark.parametrize("urn", ["urn:li:organization:5", "urn:li:share:", "12345"])
    def test_post_urn_checked(self, client, urn):
        with pytest.raises(WriteRefusedError, match="post_urn"):
            client.members.repost(urn, "Hi")
        with pytest.raises(WriteRefusedError, match="post_urn"):
            client.members.delete_post(urn)

    def test_untrusted_upload_url_never_gets_the_token(self, client, api, tmp_path):
        image = write_file(tmp_path, "chart.png", PNG)
        route(
            api,
            "POST",
            "/images",
            json={"value": {"uploadUrl": "https://evil.example/upload", "image": IMAGE_URN}},
        )
        stray = api.put(url__startswith="https://evil.example/").mock(
            return_value=httpx.Response(201)
        )
        post = mock_post(api)
        with pytest.raises(WriteRefusedError) as caught:
            client.members.create_post("Chart", images=[image], confirm=True)
        assert caught.value.reason == "untrusted_upload_url"
        assert not stray.called
        assert not post.called

    def test_initialize_without_upload_url_is_an_api_error(self, client, api, tmp_path):
        image = write_file(tmp_path, "chart.png", PNG)
        route(api, "POST", "/images", json={"value": {}})
        with pytest.raises(ApiError, match="no uploadUrl"):
            client.members.create_post("Chart", images=[image], confirm=True)

    def test_forbidden_post_maps_to_auth_error_and_is_audited(self, client, api, settings):
        mock_post(api, status=403, json={"message": "ACCESS_DENIED", "status": 403})
        with pytest.raises(AuthError) as caught:
            client.members.create_post("Hello", confirm=True)
        assert caught.value.status_code == 403
        assert caught.value.api_message == "ACCESS_DENIED"
        assert '"event": "linkedin.write.failed"' in settings.audit_log_path.read_text()

    def test_rate_limited_post(self, client, api):
        mock_post(api, status=429, json={"message": "Too many requests"})
        with pytest.raises(RateLimitError):
            client.members.create_post("Hello", confirm=True)


class TestMcpTools:
    def test_registered_only_with_module(self, tmp_path):
        without = tool_names(build_server(make_settings(tmp_path, modules=("ads",)), lambda: None))
        assert not any("member" in name for name in without)
        with_members = tool_names(
            build_server(make_settings(tmp_path, modules=("members",)), lambda: None)
        )
        assert with_members == {
            "li_get_member_urn",
            "li_create_member_post",
            "li_repost_as_member",
            "li_delete_member_post",
        }

    def test_write_tools_annotated(self, tmp_path):
        server = build_server(make_settings(tmp_path, modules=("members",)), lambda: None)
        tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        for name in ("li_create_member_post", "li_repost_as_member", "li_delete_member_post"):
            assert read_only_hint(tools[name]) is False
            assert "DRY RUN" in tools[name].description
            assert tools[name].description.startswith("[EXPERIMENTAL")
        assert read_only_hint(tools["li_get_member_urn"]) is True

    def test_create_tool_dry_runs_through_library(self, tmp_path, api):
        settings = make_settings(tmp_path, member_urn=MEMBER)
        image = write_file(tmp_path, "chart.png", PNG)
        initialize, _ = mock_upload(api, "/images", "image", IMAGE_URN)
        post = mock_post(api)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        payload = call(
            server,
            "li_create_member_post",
            {"text": "Chart", "image_paths": [str(image)], "visibility": "CONNECTIONS"},
        )
        assert payload["dry_run"] is True
        assert payload["request"]["json"]["visibility"] == "CONNECTIONS"
        assert not initialize.called
        assert not post.called
