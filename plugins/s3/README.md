# S3 Backup for Eva

An Eva plugin that moves files between a local machine and an
S3-compatible bucket: upload a file or a whole directory tree, restore an
object or prefix, list what is stored under a prefix, and delete objects
only under explicit confirmation.

| Tool | What it does |
|---|---|
| `s3_push` | Upload a file or directory tree; existing keys are skipped unless `force=true` |
| `s3_pull` | Download an exact key or a prefix into a local directory; every destination path is validated first |
| `s3_ls` | List objects under a prefix, following continuation tokens |
| `s3_rm` | Delete one exact key, or a whole prefix with `recursive=true`; always requires `confirm=true` |

Tool names are snake_case because Eva's SDK derives them from Python
function names. The CLI keeps the short verb form: `eva s3 push|pull|ls|rm`.

## Install

```bash
eva plugins install s3 --enable
eva plugins config s3
```

The settings editor offers every `S3_BACKUP_*` variable declared in
`plugin.yaml`; the same values can live in the profile's `.env`.

## Configuration

| Variable | Required | Meaning |
|---|---|---|
| `S3_BACKUP_BUCKET` | yes | Bucket that receives backups and restores |
| `S3_BACKUP_ACCESS_KEY` | yes | Access key for the store |
| `S3_BACKUP_SECRET_KEY` | yes | Secret key for the store |
| `S3_BACKUP_ENDPOINT` | non-AWS stores | Custom endpoint URL; omit for AWS S3 |
| `S3_BACKUP_REGION` | optional | Region used when signing requests; defaults to `us-east-1` |
| `S3_BACKUP_RULES` | optional | Rules file path; default `<profile home>/s3-backup.rules.yaml` |

The tools are offered once a bucket is configured. A call made without
the bucket or either key returns a tool error naming exactly the missing
variables. Credentials are never logged and are masked in error text
(together with anything Eva's redaction service recognises).

Addressing: with an endpoint set, objects are addressed path-style
(`<endpoint>/<bucket>/<key>`); without one, the virtual-hosted AWS form
(`https://<bucket>.s3.<region>.amazonaws.com/<key>`) is used.

## Quick start

```bash
eva s3 push ./build builds/latest            # upload a tree
eva s3 push ./build builds/latest --force    # overwrite existing keys
eva s3 pull builds/latest ./restored         # download a prefix
eva s3 ls builds/                            # list under a prefix
eva s3 rm builds/old.tar.gz --confirm        # delete one object
eva s3 rm builds/old --confirm --recursive   # delete a whole prefix
```

`push` and `pull` also take `--local` (alias `--dst`) and `--remote`
(alias `--src`); `ls`/`rm` take `--remote`/`--src` for the prefix. Values
given explicitly override anything a rule supplies. The CLI prints the
same JSON report as the tools and exits non-zero on failure.

## Named rules

Reusable targets live in `<profile home>/s3-backup.rules.yaml` (or the
path in `S3_BACKUP_RULES`):

```yaml
daily-backup:
  prefix: backups/my-project/{date}
  source: ~/my-project

run-output:
  prefix: builds/{date}
  source: ~/build
```

- `prefix` (required) — remote key prefix; `{date}`, `{ts}`, `{year}`,
  `{month}` and `{day}` expand in UTC.
- `source` (optional) — default local path; relative (or `~`) only, no
  `..` segments.

Wrapping the entries in a top-level `rules:` mapping works too. The file
is read with a small built-in parser for exactly this block shape — no
YAML package is involved — and it never stores credentials.

```bash
eva s3 push --rule daily-backup
eva s3 push --rule daily-backup --force
eva s3 ls   --rule run-output
```

## How requests are made

There is no S3 client library. Each request is signed locally with an
AWS Signature Version 4 signer written against the algorithm
specification (canonical request, string to sign, HMAC key chain — all
`hmac`/`hashlib` from the standard library) and sent through Eva's HTTP
service, so Eva's network policy applies to every call. The REST surface
used is ListObjectsV2 (paged by continuation token), PUT, GET and DELETE
on single objects.

One consequence of going through Eva's HTTP service: request and
response bodies are held in memory there, so very large objects are
bounded by that service's limits rather than streamed.

## Safety

- **push** skips keys that already exist unless `force=true`. Each file
  is checked against Eva's read policy before it is read; a refused or
  failed file produces a tool error naming the first failed key with the
  uploaded/skipped/failed counts — files that already uploaded stay in
  the bucket. When not forcing, the upload first asks for the key with a
  conditional (`If-None-Match: *`) write; a store that cannot honour the
  condition is retried unconditionally only if the key still does not
  exist.
- **pull** validates every destination before writing anything: absolute
  keys, `..` segments, symlink resolution and containment inside the
  destination directory, plus Eva's write policy per file
  (`services.policy.check_write`). One refused path aborts the restore
  with the destination untouched.
- **rm** requires `confirm=true`; a prefix additionally requires
  `recursive=true`, and a key that is actually a prefix of other objects
  is refused without it.

## Plugin disclosure

- Network: only the S3 endpoint you configure, reached through Eva's
  HTTP service with SigV4-signed requests using your
  `S3_BACKUP_ACCESS_KEY` / `S3_BACKUP_SECRET_KEY`.
- Local files: reads the files/directories you name on push (after Eva's
  read policy) and writes files named on pull (after `check_write`).
- Remote effects: creates the objects you push and deletes the
  objects/prefixes you confirm on `rm`.
- Files read: the rules file named by `S3_BACKUP_RULES` (or the profile
  default). No credential files are read or written.
- No subprocesses, no telemetry, no other network targets, and no
  third-party Python dependencies.

## Development

Offline tests drive the plugin through the SDK `TestHost` against an
in-memory fake S3 HTTP endpoint (no network, no real credentials). From
an Eva checkout:

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/s3/tests -q
eva plugins manifest /srv/eva-market/plugins/s3 --check
eva plugins validate /srv/eva-market/plugins/s3 --require-sdk
```

## License

MIT — see [LICENSE](LICENSE). Copyright © 2027 Akita Labs.
