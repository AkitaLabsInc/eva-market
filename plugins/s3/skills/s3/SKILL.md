---
name: s3
description: "Back up files and directory trees to any S3-compatible store (AWS S3, Cloudflare R2, MinIO, ...) and restore, list or safely remove remote objects. Use when the user asks to push a backup to a bucket, pull a restore, list objects under a prefix, or delete remote objects."
---

# S3 backup

Use the `s3_push`, `s3_pull`, `s3_ls` and `s3_rm` tools, or the equivalent
`eva s3 push`, `eva s3 pull`, `eva s3 ls` and `eva s3 rm` commands.

Configure the plugin's declared settings: `S3_BACKUP_BUCKET`,
`S3_BACKUP_ACCESS_KEY` and `S3_BACKUP_SECRET_KEY` are required;
`S3_BACKUP_ENDPOINT` is only for non-AWS stores (omit it for AWS S3) and
`S3_BACKUP_REGION` defaults to `us-east-1` for signing. Set them with
`eva plugins config s3` or in the profile's environment file — never put
credentials in rules, tool arguments, or repository files.
`S3_BACKUP_RULES` optionally points at a rules file and defaults to
`<profile home>/s3-backup.rules.yaml`.

Example rule:

```yaml
project-build:
  prefix: backups/project/{date}
  source: ~/my-project
```

Pass `rule: project-build` (or `--rule project-build`) to fill in values
you omitted; explicit arguments win. Placeholders `{date}`, `{ts}`,
`{year}`, `{month}` and `{day}` expand in UTC.

Safety rules:

- `s3_push` skips existing objects unless `force=true` (`--force`). A file
  goes to the exact remote key; a directory goes under the remote prefix.
- `s3_pull` checks every destination before writing anything: absolute
  keys, `..` segments and symlink escapes outside the destination are
  refused, and Eva's write policy is consulted per file. One refused path
  aborts the whole restore.
- `s3_rm` always needs `confirm=true` (`--confirm`); a prefix also needs
  `recursive=true` (`--recursive`). Only call it when the user explicitly
  asked to delete that object or prefix.
- Successful calls return JSON with `ok: true`. A `ToolError` names the
  missing setting or refused path — report it plainly rather than retrying
  with guessed credentials or paths.
