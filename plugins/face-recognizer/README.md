# Face Recognizer

Consent-first local face matching for Eva. People are enrolled only with an explicit
`consent=true`; matching compares a supplied embedding against enrolled vectors by cosine
similarity and names a person only at/above the threshold. Everything else is an anonymous,
redacted `unknown` sighting. No model, no network, embeddings never leave the machine.

## Install

```sh
eva plugins install face-recognizer
eva plugins enable face-recognizer
```

Requires Eva 1.1+; pure Python standard library.

## Tools (toolset `faces`)

| Tool | Purpose |
|---|---|
| `face_enroll` | Enroll a person: `name`, `embeddings` (one or more equal-length vectors), `consent` (must be true), optional `consent_ref`, `notes` |
| `face_match` | Match an `embedding`: optional `camera`, `frame_id`, `threshold`, `record_unknown`, `bbox`, `image_path`, `at`; returns `matched`, `person`, `similarity`, `threshold`, `sighting` |
| `face_people` | `action`: `list` (with sample counts) or `forget` (`person_id`) — deletes vectors and anonymises that person's sightings |
| `face_sightings` | Query sightings by `camera`, `person_id`, `known` (true/false), `since`, `limit` |
| `face_status` | Threshold, people/samples/sightings counts, unknown sightings, DB path |

CLI: `eva faces status | people | enroll | match | sightings`.

## Matching

- Embeddings are JSON float vectors (≤1024 dims), validated finite, and compared with cosine
  similarity. Best score per active consented person wins; a match requires
  `similarity >= threshold`.
- Unknown results carry `unknown: true`, `person: null`, and a sighting with `person_id` null
  and `redacted: true`; no name is returned or stored.
- `forget` deletes the person's rows and samples and sets past sightings to unknown/redacted.

## Settings (`plugins.entries.face-recognizer.settings`)

| Key | Default | Notes |
|---|---|---|
| `match_threshold` | `0.78` | Cosine similarity needed to name a person (0–1) |
| `unknown_redacted` | `true` | Keep unknown sightings anonymous |

## Guardrails

- **Consent is mandatory.** Never enroll someone without recorded consent; store the reference
  in `consent_ref`.
- A lower threshold widens false matches — override only for explicit tests and disclose risk.
- Unknown ≠ suspicious; do not build watchlists of strangers from unknown sightings.
- Biometric embeddings are sensitive: never paste them into chat logs, external services or
  shared notes. Nothing here detects faces from images; embeddings come from a trusted detector.
- Withdrawal of consent → `face_people action=forget` and report what was removed.

## Tests

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/face-recognizer/tests -q
```

## Related

Skills: `face-recognizer-ops`, `vision-pipeline-ops`. Apps: `camera-gateway`, `sentinel-bridge`.
