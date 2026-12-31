# git-review for Eva Desktop

**Review the whole change in one scroll, next to the chat.** git-review is a review pane for
Eva Desktop. Every changed file is stacked in one continuous diff, so you can read the agent's
last turn, your uncommitted or staged work, the whole branch, or any range of commits the way you
read a pull request — in unified or split layout, with syntax colours. Then it turns the lines you
care about into `@line:` citations for your next message, and lets you stage, discard, commit,
push and open the pull request without leaving the pane.

The package ships both halves of the feature in one install:

- **`desktop/plugin.js`** — the Eva Desktop pane (Eva copies it into the app's
  `desktop-plugins/git-review/` when the package is installed locally).
- **`__init__.py` + `git_review/`** — the Python backend and the `git_review_select` agent tool,
  using the Eva plugin SDK.
- **`dashboard/plugin_api.py`** — the HTTP routes the pane polls, mounted by Eva at
  `/api/plugins/git-review`.

Adapted from [mister-ideas/git-review](https://github.com/mister-ideas/git-review) (MIT); see
[License](#license).

## Install

Requires Eva `>=1.1.0` with Desktop, and `git` on your `PATH`. PR lookup and creation also need
`gh` (GitHub) or `glab` (GitLab) installed and authenticated.

Install from the Eva Market catalog (when listed), or from the `AkitaLabsInc/eva-market` repo:

```sh
eva plugins install git-review --enable
```

Then:

1. Enable **git-review** under **Capabilities → Plugins** (the Desktop half is opt-in until you
   flip its switch), or run `eva plugins enable git-review` for the agent half.
2. Restart the backend (or quit and reopen Eva Desktop) so the plugin's routes mount.
3. Open the pane from the command palette (**Toggle git review**), with <kbd>⌘⌥G</kbd> /
   <kbd>Ctrl+Alt+G</kbd> (rebindable under keyboard shortcuts), from the changed-files count in
   the status bar, or by toggling **Git review** in the right dock.

To remove it: `eva plugins remove git-review`.

## What it shows

Six scopes cover the ways you review work. The first control in the toolbar picks one.

| Scope | What it shows | How it is computed |
|---|---|---|
| **Last agent turn** | Everything the agent changed in this repository during its latest turn: committed and uncommitted edits, terminal edits, new files. | When you send a message, the plugin records a snapshot of the working tree, even while the pane is closed. The turn is the diff from that snapshot to the working tree now. |
| **Uncommitted** | All work not yet committed: staged, unstaged and new files. | The working-tree diff against `HEAD`, plus new files. |
| **Staged** | Only what is in the index. | `git diff --cached`. |
| **Unstaged** | Working-tree edits not yet staged, and new files. | `git diff` on the working tree, plus new files. |
| **Branch** | The net change of your branch since it left the default branch: what its pull request will show. | `git diff <merge-base> HEAD`. The branch menu picks another branch to compare against. |
| **Commits** | The commits your branch added since it left the base (`origin/main`, for example). | Commit range since the merge base. Pick a subset, or browse one commit at a time. |

Edits you left uncommitted before the turn are part of the snapshot, so they do not show as the
agent's. An untracked file the agent edits shows only the agent's lines. When a snapshot cannot be
recorded (untracked files above 64 MiB in total, or a snapshot already pruned), the turn falls back
to comparing against the commit the turn started from, and earlier uncommitted edits then show too.

New files that are not staged yet appear in Uncommitted and Unstaged with their content. Turn
**Show new files** off in the display menu to hide them.

### Commits

- The list starts with every commit your branch added, all selected. **Select all** selects the
  whole list again after you have narrowed it, and **Load older commits** fetches more history, up
  to 250 commits per load.
- **Browse commit by commit** steps through one commit at a time with the Newer and Older buttons.
  **All commits** returns to the full selection.
- The branch menu lists your local and remote branches. Pick one to show only the commits since it.
- A shallow clone has only the history it fetched, and the pane says so. To see the full history,
  run `git -C <repository> fetch --unshallow`.

### Stage, discard, commit, push, pull request

In the Uncommitted, Staged and Unstaged scopes, each file header carries its actions, always on
screen:

- **Stage** and **Unstage** follow where the file's changes are. A file with changes on both sides
  offers both, and Uncommitted marks it **partly staged**.
- **Discard changes** restores the file to `HEAD`, staged and unstaged edits included. On a new
  file it becomes **Delete new file**. Both ask first, in Desktop's own confirmation dialog. A
  renamed file gets both of its names back.
- The same actions, plus **Copy path** and **Reveal in file manager**, are on the right-click menu
  of every file in the tree.

Under the diff, the commit box:

- **Commit** commits what is staged. With nothing staged it stages everything first, the way VS
  Code and Eva Desktop's own Review pane do. <kbd>⌘</kbd>/<kbd>Ctrl</kbd>+<kbd>Enter</kbd>
  commits.
- The arrow next to it offers **Commit & push**, and makes either one the default.
- **Generate commit message** drafts the message with Eva's own `commit_message` template, on the
  focused chat's model, from exactly what the commit will contain and in the style of your recent
  subjects. Press again for a different draft, or to stop.
- **Push** appears when the branch has commits to push, with their count. A branch without an
  upstream is published to `origin`.
- **Create pull request** pushes and runs `gh pr create --fill` (or `glab mr create --fill` on
  GitLab), then opens the result. If the branch already has one, the button opens it.
- **Stage all**, **Unstage all**, **Discard all changes…** and **Ask Eva to commit and open a PR**
  are in the ⋯ menu.

The Last agent turn, Branch and Commits scopes stay read-only: they describe history, not the
index. To keep the whole pane read-only, turn on `read_only` in the settings.

Repository programs are off by default. A commit made here skips the repository's hooks, and a
write is refused, with the reason, when the repository's own `.git/config` names a program git
would run for it: a filter driver, a signing program, an SSH command or a credential helper. Turn
on `run_repo_programs` to run git exactly as a terminal would. Your global and system git
configuration, such as git-lfs or a credential manager, applies either way.

### Layouts, folding, files and citations

- **Unified** stacks every changed file; **Split** puts old and new side by side.
- **Syntax colours** mark keywords, strings, numbers, calls, types and comments in about thirty
  languages (59 file extensions), using the theme's own hues. Turn colours off in the display menu.
- Unchanged runs are folded. Every change keeps three lines of context on each side; expand a bar
  to reveal up to 20 lines at a time, or all of them.
- A file tree shows each file's status and churn; search covers file paths and the changed lines
  themselves; the **Deleted files** and **Test files** filters hide noise.
- Click a line, then another, and choose **Cite in message** (or drag the selected lines into the
  composer). The pane writes `@line:path:start-end` into the draft and never sends it.

### The agent can drive the pane

The agent tool `git_review_select` (toolset `git`) points the pane at a repository and scope. For
example, when you ask "show me what changed in the parser", the agent can open the right view for
you. It takes:

| Argument | Meaning |
|---|---|
| `repo` | Absolute path to the git worktree to show. Omit to use the current working directory. |
| `scope` | `uncommitted` (default), `staged`, `unstaged`, `branch` or `commits`. |
| `ref` | Ref for the commits scope: comma-separated shas. |
| `base` | Optional base ref: the commits scope lists only `base..HEAD` history; the branch scope compares against it. |
| `path` | Optional file path to filter the diff to. |
| `ignore_ws` | Ignore whitespace-only differences. |

The tool validates the request before the pane applies it. A request with `path` shows a
**File: README.md ×** chip in the toolbar; click it to see every file again. With several
profiles on one gateway, the request reaches the pane of the profile you are chatting in.

### Pull and merge requests

If `gh` (GitHub) or `glab` (GitLab) is installed and authenticated, and the checked-out branch has
open pull/merge request, the toolbar shows a button that opens it. The commit box creates one
when there is none (see above); without the CLI, creating one reports that `gh` or `glab` is
missing.

## Settings

The pane follows the focused chat's workspace automatically. To offer other repositories, open
**Settings → Plugins → git-review** (or set them with `eva config set`):

| Setting | Meaning |
|---|---|
| `repos` | Newline-separated absolute repository paths. |
| `roots` | Newline-separated absolute directories to scan for worktrees (two levels deep, at most 256 directories). |
| `read_only` | Hide stage, discard, commit, push and PR, and refuse them in the backend. Off by default. |
| `run_repo_programs` | Let writes run hooks, filter drivers, signing and SSH programs that a repository's own config names. Off by default. |

Settings live under `plugins.entries.git-review.settings`. None of them are secrets. For example:

```sh
eva config set --force plugins.entries.git-review.settings.repos "$HOME/code"
```

## Privacy and disclosure

- **Shell commands, reading.** To show changes the backend runs `git` as a subprocess: `rev-parse`,
  `status`, `diff`, `log`, `show`, `cat-file`, `ls-files`, `for-each-ref`, `branch`, `remote`,
  `merge-base`, `rev-list`, `config` (to read the repository's own program settings) and
  `hash-object` (without `-w`, to compute the empty tree). For the Last agent turn snapshot it also
  runs `add -A` and `write-tree` with `GIT_INDEX_FILE` and `GIT_OBJECT_DIRECTORY` pointed at the
  plugin's own data directory, so the repository's index and object database are never written.
  External diff and textconv drivers are disabled, and every call overrides `core.fsmonitor`,
  `core.hooksPath` and `log.showSignature`. It also blanks the clean, smudge and process filter
  drivers that the repository itself defines, so a checkout cannot make the pane run its programs.
  Filters from your global and system git configuration, such as git-lfs, are left alone. Every
  call has a timeout and an output cap.
- **Shell commands, writing.** Only when you press a button: `add`, `reset`/`restore`/`rm --cached`
  (unstage), `restore --source=HEAD` plus deleting the named new files (discard, after you
  confirm), `commit`, `push`, and `gh pr create` / `glab mr create`. Unless `run_repo_programs` is
  on, these run with hooks off and `core.fsmonitor` off, and are refused when the repository's own
  config names a program they would run. Paths are passed as literal pathspecs. `read_only` refuses
  all of them in the backend.
- **Network.** For the pull or merge request lookup, the backend runs your local `gh pr list` or
  `glab mr list` for the checked-out branch; for **Push** and **Create pull request**, `git push`
  and `gh`/`glab` contact your remote with your existing login. `gh` and `glab` get only your
  `GH_*`, `GITHUB*`, `GLAB_*` and `GITLAB_*` environment, with prompts disabled. **Generate commit
  message** sends the diff of what you are about to commit, and your ten latest commit subjects, to
  the model of the focused chat through Eva, the same request Eva Desktop's own Review pane makes.
  The plugin itself contacts nothing else.
- **Reads outside its own data.**
  - Files and history inside authorized repositories: the focused workspace, configured
    `repos`/`roots`, and the latest agent selection.
  - The serving profile's settings (for the plugin settings and `terminal.cwd`) and session
    working directories (`sessions.cwd` in the profile's `state.db`, opened read-only), through
    the Eva plugin SDK so recent chat workspaces appear without configuration.
  - A caller-supplied path never grants access to a repository.
- **Discovery scope.** Repositories are found by scanning, at most two levels deep, the focused
  workspace and the working directories of recent chats, plus any configured `repos`/`roots`. A
  scan visits at most 256 directories and returns at most 128 repositories. It never follows
  symlinks and skips hidden directories, so credential and config directories are never entered. A
  filesystem root is never scanned, and a home directory is scanned only when it is the declared
  workspace.
- **Plugin data.** The plugin's profile data directory (`plugin-data/git-review` under the Eva
  profile home, via the SDK's `services.data_dir`) holds `select.sqlite3` (agent selection
  requests) and `turn-snapshots/` (Last agent turn snapshots: a copy of the working tree's tracked
  and untracked (not ignored) files, as git objects, taken when you send a message; the newest 16
  are kept, none older than three days). Desktop plugin storage holds display settings and turn
  baselines. Your repositories change only through the write actions above.
- **Background activity.** While the pane is open it polls the local backend: every 3 seconds for
  agent selections, every 5 seconds for the diff on live scopes, and every 15 seconds for the
  branch's push state. The status-bar count polls `git status` for the focused workspace every 15
  seconds while Desktop is visible. When you send a message, the plugin records the turn's
  snapshot (git hashes only files that changed since the previous one). There are no background
  processes.
- **Credentials and telemetry.** None. The plugin stores no credentials and reports no usage.
- **Sensitive code.** Diffs stay in the pane. The only way code reaches the chat is a citation or
  drag that you make yourself.

## Limits

- Diffs above 8 MiB are refused with a note rather than silently truncated.
- The commit list fetches up to 250 commits per request. **Load older commits** fetches more.
- Each unchanged-line expansion reads at most 5,000 lines.
- Untracked files in a turn diff are capped at 200.
- Display state is per workspace and profile, not per chat.
- Syntax colours come from a line tokenizer, not a grammar: a block comment or a multi-line string
  is coloured only on the lines that show its delimiters.
- Writes act on the whole file. Staging or discarding single hunks or lines is not supported.
- A turn snapshot records untracked files up to 64 MiB in total. Above that, Last agent turn
  compares against the commit the turn started from.

## Development

```sh
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /path/to/git-review/tests -q
/usr/pkg/bin/node --check /path/to/git-review/desktop/plugin.js
eva plugins manifest /path/to/git-review
eva plugins validate /path/to/git-review --require-sdk
eva plugins doctor /path/to/git-review
```

The Python tests run the real SDK router, the `TestHost` tool surface and real `git` subprocesses
against temporary repositories (no network).

## License

MIT. See [LICENSE](LICENSE).

Adapted from [mister-ideas/git-review](https://github.com/mister-ideas/git-review), Copyright (c)
2026 mister-ideas, MIT licensed; this Eva conversion keeps the original license and copyright.
