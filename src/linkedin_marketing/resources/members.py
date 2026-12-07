"""Share on LinkedIn: post, repost and delete as the member. EXPERIMENTAL.

Needs the self-serve "Share on LinkedIn" product, whose only scope is
``w_member_social``: create and delete posts on behalf of the authenticated
member (a person, never a page; pages are the ``organizations`` module).
Built from the docs; not yet verified against the live API.

What the docs settle, and what this module therefore does or leaves out:

- Posts go to the versioned ``POST /rest/posts``, which lists
  ``w_member_social`` for member authors, rather than the legacy
  ``/v2/ugcPosts`` the consumer page still shows.
- No scheduling: ``lifecycleState`` accepts only ``PUBLISHED`` on creation,
  so every confirmed post goes live at once.
- Images (single, or 2-20 as a multi-image post) and documents (PDF, PPT(X),
  DOC(X), at most 100 MB and 300 pages) are uploaded first: an
  ``initializeUpload`` action, then a ``PUT`` of the file to the returned
  ``uploadUrl`` with the bearer token. ``w_member_social`` cannot read
  ``/rest/images`` back, so processing is not polled.
- A repost is a post with ``reshareContext.parent``; the docs put no author
  restriction on it, so a member may repost a page's post.
- Comments and reactions are not offered: their pages require
  ``w_member_social_feed``, which this product does not grant.
- Videos are not offered yet (multi-part upload and a finalize step).

The author is the member's ``urn:li:person:{id}``. It comes from
``LINKEDIN_MEMBER_URN`` when set, otherwise from ``/v2/userinfo`` (needs the
``openid profile`` scopes of "Sign In with LinkedIn using OpenID Connect"),
otherwise from ``/rest/adAccountUsers?q=authenticatedUser`` (needs
``r_ads``; LinkedIn calls it analogous to ``/me``).

Commentary uses the "little" text format, so reserved characters are
backslash-escaped by default (see ``organizations.escape_little``).

Docs (LinkedIn-Version 202610):
https://learn.microsoft.com/linkedin/consumer/integrations/self-serve/share-on-linkedin
https://learn.microsoft.com/linkedin/marketing/community-management/shares/posts-api
https://learn.microsoft.com/linkedin/marketing/community-management/shares/post-api-schema
https://learn.microsoft.com/linkedin/marketing/community-management/shares/images-api
https://learn.microsoft.com/linkedin/marketing/community-management/shares/multiimage-post-api
https://learn.microsoft.com/linkedin/marketing/community-management/shares/documents-api
https://learn.microsoft.com/linkedin/marketing/community-management/shares/vector-asset-api
https://learn.microsoft.com/linkedin/marketing/community-management/shares/little-text-format
https://learn.microsoft.com/linkedin/consumer/integrations/self-serve/sign-in-with-linkedin-v2
https://learn.microsoft.com/linkedin/marketing/usecases/foundations/bootstrap
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from linkedin_marketing import restli
from linkedin_marketing.config import PERSON_URN
from linkedin_marketing.errors import (
    ApiError,
    AuthError,
    MemberUrnNotResolvedError,
    WriteRefusedError,
)
from linkedin_marketing.resources.base import Resource, require_choice
from linkedin_marketing.resources.organizations import MAX_POST_CHARS, escape_little
from linkedin_marketing.safety import WritePlan, WriteResult
from linkedin_marketing.transport import Request

USERINFO_BASE = "https://api.linkedin.com/v2"
VISIBILITIES = ("PUBLIC", "CONNECTIONS")
MIN_MULTI_IMAGES = 2
MAX_MULTI_IMAGES = 20
MAX_DOCUMENT_BYTES = 100 * 1024 * 1024
MAX_ALT_TEXT_CHARS = 4086
POST_URN_PREFIXES = ("urn:li:share:", "urn:li:ugcPost:")
TRUSTED_UPLOAD_HOST_SUFFIX = ".linkedin.com"
POST_WARNING = (
    "This publishes a post on the member's own LinkedIn profile, visible to "
    "{audience} immediately. LinkedIn's API cannot schedule posts. Check the "
    "text before confirming."
)
DELETE_WARNING = (
    "This permanently deletes the post from the member's LinkedIn profile. It cannot be undone."
)


@dataclass(frozen=True)
class MediaKind:
    """One uploadable asset type: its endpoint, accepted files and size cap."""

    name: str
    endpoint: str
    urn_field: str
    signatures: dict[str, tuple[bytes, ...]]
    max_bytes: int | None = None


IMAGE = MediaKind(
    "image",
    "/images",
    "image",
    {
        ".jpg": (b"\xff\xd8\xff",),
        ".jpeg": (b"\xff\xd8\xff",),
        ".png": (b"\x89PNG\r\n\x1a\n",),
        ".gif": (b"GIF87a", b"GIF89a"),
    },
)
_ZIP = (b"PK\x03\x04",)
_OLE = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)
DOCUMENT = MediaKind(
    "document",
    "/documents",
    "document",
    {".pdf": (b"%PDF",), ".docx": _ZIP, ".pptx": _ZIP, ".doc": _OLE, ".ppt": _OLE},
    MAX_DOCUMENT_BYTES,
)


@dataclass(frozen=True)
class MediaFile:
    """A local file checked against its kind's rules, ready to upload."""

    kind: MediaKind
    path: Path
    content: bytes = field(repr=False)

    @property
    def placeholder(self) -> str:
        return f"<urn:li:{self.kind.urn_field} from uploading {self.path.name}>"

    def describe(self) -> dict:
        return {"kind": self.kind.name, "file": self.path.name, "bytes": len(self.content)}


@dataclass(frozen=True)
class PostContent:
    """What goes in a post besides its text: at most one kind of attachment."""

    link_url: str | None = None
    link_title: str | None = None
    link_description: str | None = None
    thumbnail: MediaFile | None = None
    images: tuple[MediaFile, ...] = ()
    alt_texts: tuple[str, ...] = ()
    document: MediaFile | None = None
    document_title: str | None = None
    reshare_of: str | None = None

    @property
    def uploads(self) -> list[MediaFile]:
        """Every file to upload, in the order its URN is used."""
        files = [self.thumbnail, *self.images, self.document]
        return [media for media in files if media is not None]

    @property
    def kind(self) -> str:
        if self.reshare_of:
            return "repost"
        if self.document:
            return "document"
        if len(self.images) > 1:
            return "multi_image"
        if self.images:
            return "image"
        return "article" if self.link_url else "text"

    def to_api(self, urns: dict[Path, str]) -> dict:
        """The post's ``content`` object, with each upload's URN from ``urns``."""
        if self.document:
            title = self.document_title or self.document.path.name
            return {"media": {"title": title, "id": urns[self.document.path]}}
        if len(self.images) > 1:
            return {"multiImage": {"images": self._image_entries(urns)}}
        if self.images:
            return {"media": self._image_entries(urns)[0]}
        if self.link_url:
            return {"article": self._article(urns)}
        return {}

    def _image_entries(self, urns: dict[Path, str]) -> list[dict]:
        entries = []
        for index, image in enumerate(self.images):
            entry = {"id": urns[image.path]}
            if index < len(self.alt_texts) and self.alt_texts[index]:
                entry["altText"] = self.alt_texts[index]
            entries.append(entry)
        return entries

    def _article(self, urns: dict[Path, str]) -> dict:
        article = {"source": self.link_url, "title": self.link_title or self.link_url}
        if self.link_description:
            article["description"] = self.link_description
        if self.thumbnail:
            article["thumbnail"] = urns[self.thumbnail.path]
        return article


class Members(Resource):
    """The ``members`` module: the authenticated member's own posts."""

    def __init__(self, transport, guard):
        super().__init__(transport, guard)
        self._resolved: dict[str, str] = {}

    def whoami(self) -> dict:
        """The member's person URN and where it came from.

        Order: ``LINKEDIN_MEMBER_URN``, ``/v2/userinfo`` (``openid profile``),
        ``/rest/adAccountUsers?q=authenticatedUser`` (``r_ads``). A lookup
        that fails with ``AuthError`` or ``ApiError`` (missing scope, 4xx/5xx,
        LinkedIn unreachable) moves on to the next; a ``RateLimitError``
        propagates. The answer is cached for the client's lifetime.
        """
        if self._resolved:
            return dict(self._resolved)
        if self._settings.member_urn:
            return self._remember(self._settings.member_urn, "LINKEDIN_MEMBER_URN")
        attempts: dict[str, str] = {}
        for source, lookup in (
            ("userinfo", self._urn_from_userinfo),
            ("adAccountUsers", self._urn_from_ad_account_users),
        ):
            try:
                urn = lookup()
            except (AuthError, ApiError) as exc:
                attempts[source] = f"{type(exc).__name__} HTTP {exc.status_code}"
                continue
            if urn:
                return self._remember(urn, source)
            attempts[source] = "no person URN in the response"
        raise MemberUrnNotResolvedError(attempts)

    def person_urn(self) -> str:
        """The member's ``urn:li:person:{id}`` (see ``whoami``)."""
        return self.whoami()["person_urn"]

    def create_post(
        self,
        text: str,
        visibility: str = "PUBLIC",
        link_url: str | None = None,
        link_title: str | None = None,
        link_description: str | None = None,
        link_thumbnail: str | Path | None = None,
        images: Sequence[str | Path] = (),
        image_alt_texts: Sequence[str] = (),
        document: str | Path | None = None,
        document_title: str | None = None,
        escape: bool = True,
        confirm: bool = False,
    ) -> WriteResult:
        """Publish a post as the member. Dry run by default.

        Give at most one attachment: a link (``link_url``, optional title,
        description and local thumbnail image), one image or 2-20 images
        (local JPG/PNG/GIF paths), or one document (local PDF, PPT(X) or
        DOC(X)). Files are checked before anything is sent and uploaded only
        on a confirmed, writable call. The dry run shows the post body with
        placeholders where the uploaded URNs will go. The new post URN comes
        back as ``created_id``.
        """
        action = "create_member_post"
        has_attachment = [bool(link_url), bool(images), document is not None]
        if sum(has_attachment) > 1:
            raise WriteRefusedError(
                "invalid_input",
                action,
                "give at most one of link_url, images or document",
                field="content",
            )
        if link_thumbnail is not None and not link_url:
            raise WriteRefusedError(
                "invalid_input", action, "link_thumbnail needs link_url", field="link_thumbnail"
            )
        content = PostContent(
            link_url=_checked_link(link_url, action),
            link_title=link_title,
            link_description=link_description,
            thumbnail=_load(IMAGE, link_thumbnail, action) if link_thumbnail else None,
            images=_load_images(images, image_alt_texts, action),
            alt_texts=tuple(image_alt_texts),
            document=_load(DOCUMENT, document, action) if document is not None else None,
            document_title=document_title,
        )
        return self._publish(action, text, visibility, content, escape, confirm)

    def repost(
        self,
        post_urn: str,
        text: str,
        visibility: str = "PUBLIC",
        escape: bool = True,
        confirm: bool = False,
    ) -> WriteResult:
        """Repost a post (for example a page's) with the member's commentary.

        Sent as ``reshareContext.parent``. LinkedIn refuses it when the
        original author disabled resharing. Dry run by default.
        """
        action = "repost_as_member"
        content = PostContent(reshare_of=_checked_post_urn(post_urn, action))
        return self._publish(action, text, visibility, content, escape, confirm)

    def delete_post(self, post_urn: str, confirm: bool = False) -> WriteResult:
        """Delete one of the member's posts: ``DELETE /rest/posts/{urn}``. Dry run by default.

        LinkedIn only lets the member delete posts they authored, and treats
        a repeated delete as success (204).
        """
        action = "delete_member_post"
        urn = _checked_post_urn(post_urn, action)
        plan = WritePlan(
            action=action,
            request=Request(
                "DELETE", f"/posts/{restli.encode(urn)}", headers={"X-RestLi-Method": "DELETE"}
            ),
            target={"post_urn": urn},
            warning=DELETE_WARNING,
        )
        return self._guard.execute(plan, confirm)

    def _publish(
        self,
        action: str,
        text: str,
        visibility: str,
        content: PostContent,
        escape: bool,
        confirm: bool,
    ) -> WriteResult:
        commentary = _commentary(text, escape, action)
        audience = require_choice(visibility, VISIBILITIES, action, "visibility")
        author = self.person_urn()
        warning = POST_WARNING.format(
            audience="anyone on LinkedIn" if audience == "PUBLIC" else "the member's connections"
        )
        summary = {
            "characters": len(commentary),
            "content_type": content.kind,
            "visibility": audience,
            "uploads": [media.describe() for media in content.uploads],
        }
        if not confirm:
            placeholders = {media.path: media.placeholder for media in content.uploads}
            body = _post_body(author, commentary, audience, content, placeholders)
            plan = _post_plan(action, author, body, summary, warning)
            return self._guard.execute(plan, confirm=False)
        self._guard.require_writable(action, author=author)
        urns = {media.path: self._upload(media, author) for media in content.uploads}
        summary["uploaded"] = list(urns.values())
        body = _post_body(author, commentary, audience, content, urns)
        return self._guard.execute(_post_plan(action, author, body, summary, warning), True)

    def _upload(self, media: MediaFile, owner: str) -> str:
        """Initialize the upload, ``PUT`` the file, and return the asset URN."""
        kind = media.kind
        init_endpoint = f"{kind.endpoint}?action=initializeUpload"
        initialized = self._guard.execute(
            WritePlan(
                action=f"initialize_{kind.name}_upload",
                request=Request(
                    "POST",
                    kind.endpoint,
                    (("action", "initializeUpload"),),
                    json={"initializeUploadRequest": {"owner": owner}},
                ),
                target={"author": owner},
                summary=media.describe(),
            ),
            confirm=True,
        )
        value = initialized.response.get("value") or {}
        upload_url = value.get("uploadUrl") or ""
        urn = value.get(kind.urn_field) or ""
        if not upload_url or not urn:
            raise ApiError(init_endpoint, initialized.status_code, "no uploadUrl or asset URN")
        self._guard.execute(
            WritePlan(
                action=f"upload_{kind.name}_file",
                request=_upload_request(upload_url, media),
                target={"author": owner, "asset": urn},
                summary=media.describe(),
            ),
            confirm=True,
        )
        return urn

    def _remember(self, urn: str, source: str) -> dict:
        self._resolved = {"person_urn": urn, "source": source}
        return dict(self._resolved)

    def _urn_from_userinfo(self) -> str:
        request = Request("GET", "/userinfo", base_url=USERINFO_BASE, versioned=False)
        subject = self._transport.send(request).body.get("sub") or ""
        return restli.urn("person", subject) if subject else ""

    def _urn_from_ad_account_users(self) -> str:
        body = self._transport.get("/adAccountUsers", (("q", "authenticatedUser"),))
        for row in body.get("elements", []):
            user = row.get("user") or ""
            if PERSON_URN.fullmatch(user):
                return user
        return ""


def _commentary(text: str, escape: bool, action: str) -> str:
    """The text as sent: escaped "little" text, 1-3000 characters after escaping."""
    commentary = escape_little(text) if escape else text
    if not text.strip() or len(commentary) > MAX_POST_CHARS:
        raise WriteRefusedError(
            "invalid_input",
            action,
            f"text must be 1-{MAX_POST_CHARS} characters as sent (escaping adds a "
            f"backslash per reserved character); it is {len(commentary)}",
            field="text",
            length=len(commentary),
        )
    return commentary


def _post_body(
    author: str, commentary: str, visibility: str, content: PostContent, urns: dict[Path, str]
) -> dict:
    body: dict = {
        "author": author,
        "commentary": commentary,
        "visibility": visibility,
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    attachment = content.to_api(urns)
    if attachment:
        body["content"] = attachment
    if content.reshare_of:
        body["reshareContext"] = {"parent": content.reshare_of}
    return body


def _post_plan(action: str, author: str, body: dict, summary: dict, warning: str) -> WritePlan:
    return WritePlan(
        action=action,
        request=Request("POST", "/posts", json=body),
        target={"author": author},
        summary=summary,
        warning=warning,
    )


def _upload_request(upload_url: str, media: MediaFile) -> Request:
    """``PUT`` the file to ``upload_url``, refusing any host but LinkedIn's.

    The upload carries the member's bearer token (the Images and Documents
    docs require it), so it must never go anywhere else. The URL's query is
    kept verbatim but out of ``path``, so the audit log does not record the
    upload signature.
    """
    parts = urlsplit(upload_url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host.endswith(TRUSTED_UPLOAD_HOST_SUFFIX):
        raise WriteRefusedError(
            "untrusted_upload_url",
            f"upload_{media.kind.name}_file",
            f"LinkedIn returned an upload URL on {host or 'no host'}; refusing to send the token",
            host=host,
        )
    query = tuple(_query_pair(pair) for pair in parts.query.split("&") if pair)
    return Request(
        "PUT",
        parts.path,
        query,
        headers={"Content-Type": "application/octet-stream"},
        content=media.content,
        base_url=f"https://{parts.netloc}",
        versioned=False,
    )


def _query_pair(pair: str) -> tuple[str, str]:
    """``name=value`` split once, both left encoded exactly as LinkedIn sent them."""
    name, _, value = pair.partition("=")
    return name, value


def _load_images(
    paths: Sequence[str | Path], alt_texts: Sequence[str], action: str
) -> tuple[MediaFile, ...]:
    if len(paths) > MAX_MULTI_IMAGES:
        raise WriteRefusedError(
            "invalid_input",
            action,
            f"a multi-image post takes {MIN_MULTI_IMAGES}-{MAX_MULTI_IMAGES} images, "
            f"not {len(paths)}",
            field="images",
            count=len(paths),
        )
    if len(alt_texts) > len(paths):
        raise WriteRefusedError(
            "invalid_input", action, "more image_alt_texts than images", field="image_alt_texts"
        )
    if any(len(alt_text) > MAX_ALT_TEXT_CHARS for alt_text in alt_texts):
        raise WriteRefusedError(
            "invalid_input",
            action,
            f"alt text is at most {MAX_ALT_TEXT_CHARS} characters",
            field="image_alt_texts",
        )
    images = tuple(_load(IMAGE, path, action) for path in paths)
    if len({image.path for image in images}) != len(images):
        raise WriteRefusedError("invalid_input", action, "an image is listed twice", field="images")
    return images


def _load(kind: MediaKind, raw_path: str | Path, action: str) -> MediaFile:
    """Read a local file, refusing a missing, oversized or mistyped one."""
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        raise WriteRefusedError(
            "file_not_found", action, f"no file at {path}", field=kind.name, file=path.name
        )
    suffix = path.suffix.lower()
    signatures = kind.signatures.get(suffix)
    if signatures is None:
        allowed = ", ".join(sorted(kind.signatures))
        raise WriteRefusedError(
            "unsupported_file_type",
            action,
            f"a {kind.name} must be one of {allowed}, not {path.name}",
            field=kind.name,
            file=path.name,
        )
    size = path.stat().st_size
    if kind.max_bytes is not None and size > kind.max_bytes:
        raise WriteRefusedError(
            "file_too_large",
            action,
            f"{path.name} is {size} bytes; a {kind.name} may be at most {kind.max_bytes}",
            field=kind.name,
            file=path.name,
            size=size,
        )
    content = path.read_bytes()
    if not content.startswith(signatures):
        raise WriteRefusedError(
            "unsupported_file_type",
            action,
            f"{path.name} does not look like a {suffix} file",
            field=kind.name,
            file=path.name,
        )
    return MediaFile(kind, path, content)


def _checked_link(link_url: str | None, action: str) -> str | None:
    if link_url is None:
        return None
    if urlsplit(link_url).scheme not in ("http", "https"):
        raise WriteRefusedError(
            "invalid_input", action, "link_url must be an http(s) URL", field="link_url"
        )
    return link_url


def _checked_post_urn(post_urn: str, action: str) -> str:
    urn = str(post_urn).strip()
    if not urn.startswith(POST_URN_PREFIXES) or not urn.rpartition(":")[2]:
        raise WriteRefusedError(
            "invalid_input",
            action,
            "post_urn must be a urn:li:share:<id> or urn:li:ugcPost:<id>",
            field="post_urn",
        )
    return urn
