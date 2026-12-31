# S3 Backup for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin for any
S3-compatible object store (AWS S3, Cloudflare R2, MinIO, ...). It backs up
files and directory trees, restores them, lists objects under a prefix, and
deletes objects or prefixes safely.

Adapted from [`lagoon-labs/hermes-s3-plugin`](https://github.com/lagoon-labs/hermes-s3-plugin)
by Tane Piper (MIT) to Eva's Python plugin SDK.

| Tool | What it does |
|---|---|
| `s3_push` | Upload a file or directory tree to the bucket; skips existing keys unless `force=true` |
| `s3_pull` | Download an exact key or a prefix to a local directory; validates every path first |
| `s3_ls` | List objects under a prefix (follows continuation tokens) |
| `s3_rm` | Delete an exact key, or a prefix with `recursive=true`; requires `confirm=true` |

The upstream tools were named `s3-push`, `s3-pull`, `s3-ls` and `s3-rm`. Eva's
SDK derives a tool's name from its Python function name, and Python identifiers
cannot contain hyphens, so this port uses `s3_push`, `s3_pull`, `s3_ls` and
`s3_rm` with the same arguments and behaviour. Everything else keeps its old
name, including the `eva s3` CLI and the bundled `s3` skill.

## Install

From the Eva Market catalog:

```bash
eva plugins install s3 --enable
```

Then configure the plugin (the settings editor includes every `S3_BACKUP_*`
variable declared in `plugin.yaml`):

```bash
eva plugins config s3
```

Or set the variables in the profile's `.env` / process environment directly.

## Configuration

| Variable | Required | Meaning |
|---|---|---|
| `S3_BACKUP_BUCKET` | yes | Bucket that receives backups and restores |
| `S3_BACKUP_ACCESS_KEY` | yes | Access key for the S3-compatible store |
| `S3_BACKUP_SECRET_KEY` | yes | Secret key for the S3-compatible store |
| `S3_BACKUP_ENDPOINT` | for R2, MinIO, ... | Custom endpoint URL; omit for AWS S3 |
| `S3_BACKUP_REGION` | optional | Provider region; boto3's own resolution is used when unset |
| `S3_BACKUP_RULES` | optional | YAML rules file; default `<profile home>/s3-backup.rules.yaml` |

The tools list only when `boto3` is installed and `S3_BACKUP_BUCKET` is set.
A missing bucket, access key or secret key is reported as a tool error naming
the missing variables; credentials are never logged and are masked in every
error message. The upstream code required endpoint and region too even though
its README said the endpoint was optional for AWS; this port requires only the
bucket and the two keys, and passes the endpoint/region to boto3 when set.

## Quick start

```bash
# Upload a file or directory to the bucket
eva s3 push ./build builds/latest

# Upload, overwriting existing objects
eva s3 push ./build builds/latest --force

# Download a prefix to a local directory
eva s3 pull builds/latest ./restored

# List objects under a prefix
eva s3 ls builds/

# Delete an exact object (--confirm is required)
eva s3 rm builds/old.tar.gz --confirm

# Delete every object under a prefix (--confirm and --recursive are required)
eva s3 rm builds/old --confirm --recursive
```

`eva s3 push` / `pull` also accept named flags: `--local` (alias `--dst`) and
`--remote` (alias `--src`). Explicit values override values from a rule. The CLI
prints the same JSON report as the tools and exits non-zero on failure.

## Named rules

Define reusable targets in `<profile home>/s3-backup.rules.yaml` (or the path
named by `S3_BACKUP_RULES`):

```yaml
daily-backup:
  prefix: backups/my-project/{date}
  source: ~/my-project

run-output:
  prefix: builds/{date}
  source: ~/build
```

Fields:

- `prefix` *(required)* — remote key prefix; supports `{date}`, `{ts}`,
  `{year}`, `{month}`, and `{day}` placeholders (UTC).
- `source` *(optional)* — default local path; relative paths (or `~`) only, no
  `..`. Explicit tool/CLI arguments override the rule's value.

A top-level `rules:` mapping wrapping the named entries is also accepted. The
rules file never stores credentials.

```bash
eva s3 push --rule daily-backup
eva s3 push --rule daily-backup --force
eva s3 ls   --rule run-output
```

## Safety

- **push** skips objects that already exist unless `force=true`. It reads local
  files only after Eva's read policy allows them; a denied or failed file
  returns a tool error naming the first failed key with the uploaded/skipped/
  failed counts (files that already uploaded stay in the bucket).
- **pull** validates every destination path (absolute keys, `..` segments,
  symlink resolution and containment inside the destination directory) and
  asks Eva's write policy with `services.policy.check_write` for every file
  before writing anything. A refused path aborts the restore with a tool error
  and leaves the destination untouched.
- **rm** requires `confirm=true`; deleting a prefix additionally requires
  `recursive=true`. A key that is a prefix of other objects is refused without
  `recursive=true`.
- **Credentials**: read from the declared `S3_BACKUP_*` secrets/exports, passed
  only to the boto3 client, never logged, and masked in every error message
  (along with Eva's `services.redaction` patterns).
- **boto3** and **PyYAML** are imported lazily; a missing package produces a
  clear tool error instead of a plugin that fails to load.

## Plugin disclosure

- Talks to the S3-compatible endpoint you configure through boto3 using your
  configured `S3_BACKUP_ACCESS_KEY` / `S3_BACKUP_SECRET_KEY`. The only network
  target is that endpoint (plus the provider's normal boto3 requests).
- Reads local files/directories you name for `s3_push` (after Eva's read
  policy) and writes local files for `s3_pull` (after `check_write`).
- Creates objects you name on push and deletes objects/prefixes you name on rm
  (`confirm=true` always; `recursive=true` for prefixes).
- Reads the rules YAML you configure (`S3_BACKUP_RULES` or the profile path).
- No telemetry, no other network targets, no subprocesses, no credential files.

## Development

Offline tests use the SDK `TestHost` + `FakeServices` with a fake boto3 client
(no network, no real credentials). Run them from an Eva checkout:

```bash
uv run --with pytest --with boto3 --with pyyaml --no-project python -m pytest /srv/eva-market/plugins/s3/tests -q
eva plugins manifest /srv/eva-market/plugins/s3 --check
eva plugins validate /srv/eva-market/plugins/s3 --require-sdk
eva plugins doctor /srv/eva-market/plugins/s3
```

`pyproject.toml` declares `boto3` and `pyyaml`; both install on NetBSD from
pure wheels/source (`uv pip install boto3 pyyaml` verified on Python 3.14).
`eva plugins doctor` may report `Unsatisfied Python requirements` for boto3 or
pyyaml when they are not in Eva's runtime venv — that is the runtime
environment, not a plugin defect; installing the plugin normally installs them.

## License

MIT — see [LICENSE](LICENSE). Original copyright © 2026 Tane Piper; Eva port by
Akita Labs. Adapted from `lagoon-labs/hermes-s3-plugin` (MIT).
