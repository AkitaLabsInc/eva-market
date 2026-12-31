---
name: s3
description: "Back up files and directory trees to any S3-compatible store (AWS S3, Cloudflare R2, MinIO, ...) and restore, list or safely remove remote objects. Use when the user asks to push a backup to a bucket, pull a restore, list objects under a prefix, or delete remote objects."
---

# S3 backup

Use the `s3_push`, `s3_pull`, `s3_ls` and `s3_rm` tools, or the equivalent
`eva s3 push`, `eva s3 pull`, `eva s3 ls` and `eva s3 rm` commands.

Set `S3_BACKUP_ENDPOINT`, `S3_BACKUP_REGION`, and `S3_BACKUP_BUCKET`, plus
`S3_BACKUP_ACCESS_KEY` and `S3_BACKUP_SECRET_KEY`. They are declared secrets of
this plugin: set them with `eva plugins config s3` or in the profile's
environment file; never put credentials in rules, tool arguments, or repository
files. `S3_BACKUP_ENDPOINT` can be omitted for AWS S3; `S3_BACKUP_REGION` is
optional when boto3 can resolve one. `S3_BACKUP_RULES` optionally points to a
YAML rules file and defaults to `<profile home>/s3-backup.rules.yaml`.

Example rule:

```yaml
project-build:
  prefix: backups/project/{date}
  source: ~/my-project
```

Use `rule: project-build` (or `--rule project-build`) to supply omitted values.
Explicit arguments override the rule. Supported placeholders are `{date}`,
`{ts}`, `{year}`, `{month}`, and `{day}` (UTC).

Safety rules:

- `s3_push` skips existing objects unless `force=true` (`--force`). A file is
  stored at the remote key; a directory is stored under the remote prefix.
- `s3_pull` validates every destination path before writing: absolute keys,
  `..` segments and symlink escapes outside the destination are refused, and
  Eva's write policy is checked for each file. A denied path aborts the restore
  before anything is written.
- `s3_rm` always needs `confirm=true` (`--confirm`); deleting a prefix also
  needs `recursive=true` (`--recursive`). Only call it when the user explicitly
  asked to delete that object or prefix.
- All tools return JSON with `ok: true` on success. A `ToolError` names the
  missing setting or the refused path; report it plainly instead of retrying
  with guessed credentials or paths.

The tools were called `s3-push`, `s3-pull`, `s3-ls` and `s3-rm` upstream;
Eva's SDK tool names come from Python function names, so they are snake_case
here. The CLI is unchanged in shape: `eva s3 push|pull|ls|rm`.
