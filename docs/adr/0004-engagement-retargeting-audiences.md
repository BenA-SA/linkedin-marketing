# 0004. Engagement retargeting audiences: segment per source type, rules checked live in the dry run

- **Status:** Proposed
- **Date:** 2026-12-12
- **Deciders:** Ben Atkinson
- **Feature / area:** audiences (Matched Audiences)
- **Builds on:** none — first ADR for audiences
- **Supersedes / Superseded by:** none

## What problem were we trying to solve?

A three-stage LinkedIn funnel (get seen → lead magnet → book a call) needs
retargeting audiences: people who opened a lead form, engaged with a sponsored
image or document post, or visited the company page. The `audiences` module
could only create streaming (`DIRECT_API`) segments and push contacts or
companies into them. So every retargeting audience had to be built by hand in
Campaign Manager.

## What did we try?

### Attempt 1: Build them in Campaign Manager (❌ rejected)

This works, but it's manual, it can't be reviewed as a dry run, and it doesn't
show up in the audit log the other writes go to.

### Attempt 2: Reuse `create_segment` and stream members (❌ not possible)

Engagement audiences aren't filled by streaming. LinkedIn fills them from
**engagement rules** (`POST /dmpSegments/{id}/engagementRules`). Each rule is a
source (a `sponsoredCampaign`, or an `organization` for company pages), a
trigger (`VIEW_FORM`, `ENGAGEMENT`, `CLICK` …) and a look-back window. The
segment's `sourcePlatform` must be the engagement source type, not
`DIRECT_API`.

### Attempt 3: Hard-code the source types and triggers from the docs (❌ rejected)

The docs and the live API disagree:

- The docs list `LINKEDIN_WEBSITE_RETARGETING`, but the live API returns
  `WEBSITE` and rejects the documented name.
- The docs give 30–365 day look-backs, but the live API gives 7–365 (14–180
  for website visits).
- The docs mention a `SUBMITTED` trigger, but the live API uses
  `LEAD_FORM_SUBMIT`.

A hard-coded table would already be wrong.

### Attempt 4: Read the live types in the dry run (✅ chosen)

- `GET /dmpEngagementSourceTypes` and
  `/dmpEngagementSourceTypes/{type}/dmpEngagementTriggers` give the source
  types, their status, the look-back range and the triggers.
- `create_engagement_segment` refuses an inactive or unknown type.
- `add_engagement_rules` takes the type from the segment. It refuses an
  inactive trigger, a look-back outside the live range, campaigns outside the
  segment's account, an organization outside the allow-list, and the wrong
  kind of source for the type.
- LinkedIn requires every rule in a segment to share the trigger and the
  window. The dry run reads the segment's existing rules: it refuses a
  conflicting trigger or window (`conflicts_with_existing_rules`) and skips
  sources that are already present (`already_in_segment` if none are left).

## What did we land on, and why?

Attempt 4: two writes, both behind `Guard.execute`, plus two reads. The live
check was run on 12 Dec 2026 against a segment Campaign Manager had built
("Lead form submitters"). It reads back as `sourcePlatform: LEAD_GEN_FORMS`
with `sponsoredCampaign` sources and `LEAD_FORM_SUBMIT` / 365-day rules, which
is exactly the shape this code writes. A dry run adding `VIEW_FORM` to it was
refused as conflicting, which is what LinkedIn would have done on the
confirmed call.

**Not covered:** website-visitor audiences. The docs route those through ad
page sets (`adPageSets` → `adSegments` → `adSegmentSources`), while the live
API also lists a `WEBSITE` engagement type whose source URN isn't documented.
Left for a follow-up once one of the two is confirmed.

## Consequences

- Each dry run makes a few extra GETs (source types, triggers, existing rules,
  campaigns).
- Creating and adding rules are separate calls. LinkedIn needs about 5 seconds
  between them, and the MCP tool descriptions say so.
- Segments still can't be deleted through the package, matching the module's
  existing rule.
