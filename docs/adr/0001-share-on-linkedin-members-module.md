# 0001. Add a `members` module for Share on LinkedIn on the versioned Posts API

- **Status:** Proposed
- **Date:** 2026-12-07
- **Deciders:** Ben Atkinson
- **Feature / area:** members (Share on LinkedIn)
- **Builds on:** none — first ADR for members
- **Supersedes / Superseded by:** none

## What problem were we trying to solve?

The app was approved for the self-serve Share on LinkedIn product, which grants
one scope, `w_member_social`: create and delete posts as the authenticated
member. The library could only post as a company page (`organizations`). We
wanted member posts (text, link, image, several images, a PDF carousel), reposts
and deletes, with the same safety as every other write: dry run by default,
read-only refusal, audit log, errors surfaced to the model.

Fixed constraints: no live write calls while building; the library must stay
library-first with a thin MCP layer; LinkedIn issues one token per consent, so
adding a scope means re-consenting to all of them.

## What did we try?

### Attempt 1 — Follow the consumer page: `/v2/ugcPosts` and `/v2/assets` (rejected up front)

The Share on LinkedIn page still documents the legacy UGC and Assets APIs. The
Posts API page says `/rest/posts` replaces `ugcPosts`, lists `w_member_social`
for member authors, and the Images, Documents and MultiImage pages list it too.
The rest of the library is versioned (`LinkedIn-Version`), and the Assets API
is marked for deprecation. Rejected in favour of the versioned APIs.

### Attempt 2 — Include comments and reactions (rejected up front)

The Posts page summarises `w_member_social` as "post, comment, and like", but
the Comments and Reactions pages require `w_member_social_feed`, a different
scope this product does not grant. The brief was to add them only if clearly
supported, so they were left out.

### Attempt 3 — Require `/v2/userinfo` for the author URN (rejected as the only path)

Posts need `author: urn:li:person:{id}`. `/v2/userinfo` returns it as `sub`, but
needs `openid profile` from the separate Sign In with LinkedIn using OpenID
Connect product, which the app may not have. LinkedIn's "User Access" page calls
`/rest/adAccountUsers?q=authenticatedUser` analogous to `/me`, and the app
already has `r_ads`. So the lookup order is: `LINKEDIN_MEMBER_URN`, then
userinfo, then adAccountUsers, then a `MemberUrnNotResolvedError` naming each
attempt.

### Attempt 4 — One `WritePlan` per post, uploads inside (chosen, with a pre-check)

A media post is three or more requests (initializeUpload, PUT file, POST post),
but `Guard.execute` handles one request. Each step is its own audited plan. To
avoid uploading files and then being refused by read-only mode, the confirmed
path calls a new `Guard.require_writable` before the first upload. The dry run
shows the final post body with placeholders where the uploaded URNs will go,
plus the list of files that would be uploaded.

## What did we land on, and why?

A `members` module (`client.members`, MCP tools `li_get_member_urn`,
`li_create_member_post`, `li_repost_as_member`, `li_delete_member_post`) on the
versioned Posts, Images and Documents APIs. It validates files locally
(extension and signature, document size, image count) and refuses to send the
bearer token to any upload URL outside `https://*.linkedin.com`. The deciding
reasons: it matches the APIs LinkedIn maintains, it reuses the existing safety
layer unchanged for every request that leaves the machine, and it needs no new
LinkedIn product beyond the one approved.

```mermaid
flowchart TD
    A["<b>create_post / repost</b><br/>fn: resources/members.py · Members._publish<br/>validate text, visibility, files"]
    A --> B["<b>Resolve author</b><br/>fn: Members.whoami<br/>env → /v2/userinfo → adAccountUsers"]
    B -->|confirm=False| C["<b>Dry run</b><br/>post body with upload placeholders"]
    B -->|confirm=True| D["<b>Guard.require_writable</b><br/>refuse read-only before any upload"]
    D --> E["<b>Per file</b><br/>POST /images or /documents?action=initializeUpload<br/>PUT uploadUrl (linkedin.com only)"]
    E --> F["<b>POST /rest/posts</b><br/>Guard.execute, audited"]
```

## What does this cost us?

- The library gains its first delete (a member's own post). The "no deletes"
  promise in the README, `safety.py` and CONTRIBUTING was narrowed to say so.
- Built from the docs only; experimental until a live post, upload, repost and
  delete have been run. Unverified points are listed in the README's "Known
  gaps".
- No scheduling: LinkedIn accepts only `lifecycleState: PUBLISHED` on create.
- Image processing is not polled, because `w_member_social` cannot read
  `/rest/images`; a failed processing step would leave an invisible post.
- Videos are not supported yet (multi-part upload plus finalize).
- Users must re-consent with every existing scope plus `w_member_social`.
