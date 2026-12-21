# ClipForge public-edition verification plan — draft (2026-12-21)

Owner/operator display name: DanishThakur. Support/privacy: coder1help@gmail.com.
Canonical website: https://danisht24-hub.github.io/ClipForge_AI/
This plan is not Google approval, a production readiness assertion, or a release authorization.

## Approved feature boundary
- User-provided local media, local workspaces, on-device editing. No cloud sync or centrally stored video.
- Optional YouTube destination, limited to youtube.upload and youtube.readonly. Do not add youtube.force-ssl; playlist-write permission is excluded.
- No remote audiovisual acquisition in the public edition. RC5 distribution guard and managed workspace marker already block normal ingestion/monitor/backfill entry points; verify the actual package and bypass paths. This is not a security sandbox.
- No credentials, channel history, private installer, personal profiles, or local media in the public export. Do not modify the personal development install to test this release.

## Engineering gates — not yet completed
1. Inventory every API data store and its provenance (publishing queue, upload recovery/session URI, channel identity/config, source registry, schedules, analytics, playlist assignments, application logs, exported/archive and backup copies). Treat mixed provenance conservatively. Separate user-authored job data from data retrieved from Google. Do not substitute derived metrics for YouTube metrics.
2. Add a trusted fetched_at timestamp and authorized-account binding for API-derived rows. Refresh or delete eligible metadata by applicable 30-day limit; do not silently renew timestamps from local edits. Stats stored longer require periodic authorization and object availability checks. Reconcile expiry without permitting duplicate uploads.
3. Implement in-app revoke and delete controls that pause affected jobs, revoke Google tokens immediately when possible, erase all affected API data without deleting other profiles or remote videos, and provide retryable, verifiable deletion results. Account deletion and user deletion request: as soon as possible, within 7 calendar days. In-app revocation: same 7-day target; external revocation/token invalidation: detect and remove per applicable 30-day limit. Handle offline/expired credentials and shared grants without reporting success prematurely. Review old logs/backups and uninstall/reset. No automatic destructive changes to existing developer workspaces.
4. Review release-guard paths, scope validation, consent and publishing authorization. Explicit user control of each publishing action and destination/visibility/schedule. Require adopted policy at first access and renewed acceptance on material changes. Disable any unapproved playlist or derived analytics. Verify update mechanism, licensing and native DPAPI.
5. Test with disposable Windows workspaces and a disposable channel: no-token editing, cross-profile isolation, local media import, denial of remote ingestion, denial of broader scopes, private upload, schedule confirmation, interrupted upload reconciliation, revoke, deletion, token invalidation, retention boundaries, offline restart and mixed-profile records. Test both direct and remote revoke. Avoid real personal profile tests.
6. Do not mark production ready just by changing pipeline/release_readiness.py; all evidence is required. Repeat fresh-machine installation; signing remains deferred; no public installer link.

## Google preparation
- Keep existing personal/testing project isolated. Use a separate production Cloud project and desktop OAuth client. Enable YouTube Data API v3 and declare only two required scopes. No token copying. Check verified domain ownership in Search Console for the actual authorized domain; a GitHub Pages URL alone is not proof.
- Set home, privacy and terms to canonical pages. Confirm support email is monitored, operator identity is accurate and policies are reviewed/adopted after code and tests. Google's branding/data access workflow and current console prompts govern submission.
- Justification draft: youtube.readonly is used to display/validate the authorized channel and confirm publication status; youtube.upload is needed to upload user-selected local clips with explicitly authorized title, visibility and time. Neither justification requests general account management.
- Demo (record only validated software, English, unlisted): open website and policy; show local app and acceptance; sign in via browser with visible app identity and OAuth client ID (not secret); show consent scopes and correct disposable channel; import an owned local recording, create and review clip; explicitly approve a private upload and show its status in YouTube Studio; show scheduling only on test content where appropriate; pause/disconnect; demonstrate complete tested revocation and deletion and that user-owned YouTube videos remain under their control. Mask tokens, passwords, personal channels and unrelated account data. Provide video link only after successful tests.
- Submit for applicable brand/scope verification after all above, not before. Separately check YouTube API audit/quota and production upload rules. No public download until release gates satisfied.

Official references:
- https://developers.google.com/youtube/terms/developer-policies (III.A, III.D, III.E)
- https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification
- https://developers.google.com/youtube/data/guides/authentication
- https://developers.google.com/youtube/data/guides/quota_and_compliance_audits
