# Test fixture provenance

**No live Zoom credentials exist on this host.** Every file here is a **documented-shape**
fixture: JSON/WebVTT written by hand to match the public Zoom API documentation and sample
responses, with placeholder IDs, URLs, names and tokens (values such as
`placeholder-account-id`, `FAKE-ZOOM-ACCESS-TOKEN-PLACEHOLDER-NOT-REAL`,
`host@example.com`, `*.zoom.us/rec/download/placeholder-*`). Nothing here was captured from a
real Zoom account, and the tests are 100% offline.

| File | Endpoint / purpose | Documentation source |
| --- | --- | --- |
| `oauth_token.json` | `POST https://zoom.us/oauth/token?grant_type=account_credentials&account_id=...` (200) | Zoom Server-to-Server OAuth docs: <https://developers.zoom.us/docs/internal-apps/s2s-oauth/> (keys `access_token`, `token_type`, `expires_in`, `scope`, `api_url`). |
| `oauth_error_invalid_client.json` | OAuth token endpoint error (401) | Zoom OAuth error shape `{"reason": "...", "error": "invalid_client"}`: <https://developers.zoom.us/docs/integrations/oauth/> |
| `meetings_list.json` | `GET https://api.zoom.us/v2/users/me/meetings?type=upcoming` (200), 3 meetings | Zoom Meetings API "List a user's meetings": <https://developers.zoom.us/docs/api/meetings> (keys `next_page_token`, `page_count`, `page_number`, `page_size`, `total_records`, `meetings[]` with `uuid`, `id`, `host_id`, `topic`, `type`, `start_time`, `duration`, `timezone`, `agenda`, `created_at`, `join_url`). |
| `meetings_list_page1.json`, `meetings_list_page2.json` | Paginated list meetings (`next_page_token`) | Same endpoint, pagination docs: <https://developers.zoom.us/docs/api/pagination> |
| `meeting_create_response.json` | `POST https://api.zoom.us/v2/users/me/meetings` (201) | Zoom Meetings API "Create a meeting" response example (`id`, `uuid`, `host_id`, `topic`, `type`, `start_time`, `duration`, `timezone`, `created_at`, `join_url`, `start_url`, `password`, `settings`). |
| `recordings_list.json` | `GET https://api.zoom.us/v2/users/me/recordings?from=...&to=...` (200), 2 meetings / 5 files | Zoom Cloud Recording API "List all recordings" / "Get user's recordings": <https://developers.zoom.us/docs/api/meetings> (Cloud Recording tag) — `from`, `to`, `page_count`, `page_number`, `page_size`, `total_records`, `next_page_token`, `meetings[]` with `uuid`, `id`, `account_id`, `host_id`, `topic`, `type`, `start_time`, `duration`, `total_size`, `recording_count`, `share_url`, `recording_files[]` with `id`, `meeting_id`, `recording_start`, `recording_end`, `file_type`, `file_extension`, `file_size`, `play_url`, `download_url`, `status`, `recording_type`. Transcript files use `file_type: "TRANSCRIPT"`, `file_extension: "VTT"`, `recording_type: "audio_transcript"`. |
| `recordings_list_processing.json` | Recordings list where the transcript file has `status: "processing"` | Same endpoint; `status` values documented as `completed` / `processing`. |
| `recording_detail.json` | `GET https://api.zoom.us/v2/meetings/{meetingId}/recordings` (200) with a completed TRANSCRIPT file | Zoom Cloud Recording API "Get meeting recordings": <https://developers.zoom.us/docs/api/meetings> |
| `recording_detail_no_transcript.json` | Same endpoint, MP4 only | Same endpoint. |
| `recording_detail_processing.json` | Same endpoint, transcript `status: "processing"` | Same endpoint. |
| `recording_detail_missing_url.json` | Same endpoint, on-premise style transcript with `file_path` instead of `download_url` | Zoom docs note: `download_url` is not returned for Zoom on-premise accounts (they return `file_path` instead). |
| `transcript.vtt` | Downloaded WebVTT transcript body (with `WEBVTT`, `NOTE`, cue ids, multi-line cue, `<v Speaker>` voice tag, `&amp;` entity) | Zoom cloud recording transcripts are WebVTT (`file_type: TRANSCRIPT`, `file_extension: VTT`); VTT syntax is W3C WebVTT. Placeholder spoken text. |
| `participants_report.json` | `GET https://api.zoom.us/v2/report/meetings/{meetingId}/participants` (200), 3 participants | Zoom Reports API "Get a meeting's participant reports": <https://developers.zoom.us/docs/api/reports> — `next_page_token`, `page_count`, `page_size`, `total_records`, `participants[]` with `id`, `user_id`, `name`, `user_email`, `join_time`, `leave_time`, `duration` (seconds), `registrant_id`, `status`, `participant_user_id`. External guests may have empty `id`/`user_id`/`user_email`. |
| `participants_page1.json`, `participants_page2.json` | Paginated participants report (`next_page_token`) | Same endpoint, `page_size` up to 300. |
| `error_401.json` | 401 invalid access token (`{"code": 124, "message": "Invalid access token."}`) | Zoom API error shape `{"code", "message"}`: <https://developers.zoom.us/docs/api/using-zoom-apis> |
| `error_404.json` | 404 meeting not found (`code: 3001`) | Zoom Meetings API error examples. |
| `error_429.json` | 429 rate limit | Zoom API rate limits: <https://developers.zoom.us/docs/api/rate-limits/> |
| `error_400.json` | 400 invalid parameter | Zoom Meetings API error examples. |

Endpoint URL patterns asserted by the tests (documented, not live-verified):

- Token: `POST https://zoom.us/oauth/token?grant_type=account_credentials&account_id=<id>`
  with `Authorization: Basic base64(client_id:client_secret)`.
- Meetings list: `GET https://api.zoom.us/v2/users/me/meetings?type=<scheduled|live|upcoming|upcoming_meetings|previous_meetings>&page_size=<n>[&next_page_token=<t>]`
- Create meeting: `POST https://api.zoom.us/v2/users/me/meetings` (`type: 2`, `start_time` UTC `yyyy-MM-ddTHH:mm:ssZ`).
- Update: `PATCH https://api.zoom.us/v2/meetings/{meetingId}` → 204.
- Delete: `DELETE https://api.zoom.us/v2/meetings/{meetingId}` → 204.
- Recordings: `GET https://api.zoom.us/v2/users/me/recordings?from=YYYY-MM-DD&to=YYYY-MM-DD&page_size=<n>[&next_page_token=<t>]` (Zoom limits the range to one month).
- Recording detail: `GET https://api.zoom.us/v2/meetings/{meetingId}/recordings` (meeting UUIDs with special characters are double URL-encoded).
- Transcript download: `GET <recording_files[].download_url>` with `Authorization: Bearer <token>`, following `302` redirects (Zoom documents that `download_url` may redirect; `curl --location`).
- Participants report: `GET https://api.zoom.us/v2/report/meetings/{meetingId}/participants?page_size=<n>[&next_page_token=<t>]`.
