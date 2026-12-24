# Settings

Everything is in one file, `belay.yml`. `belay config` checks it, together with each compose file. Restart the engine after a change.

## The whole server

| Setting | Meaning | Default |
| --- | --- | --- |
| `box` | Name of the server, in the page and in messages | this server |
| `state` | Folder for the database and the copies | `/var/lib/belay` |
| `backups` | Folder for the backups | `backups` in the state folder |
| `socket` | Where the engine listens | `run/engine.sock` in the state folder |
| `schedule.time` | When updates start | `"10:30"` |
| `schedule.days` | On which days | every day |
| `schedule.wait_days` | Days between a release and its installation | 3 |
| `schedule.quiet` | Hours in which nothing starts, as `"02:00-06:00"` | none |
| `schedule.check_hours` | Hours between two looks for new versions | 6 |
| `github_token_file` | File with a GitHub token, for more than 60 questions an hour. It needs no permissions | none |
| `helper_image` | Small image with tar and curl, for copies, backups and checks | `curlimages/curl` |

## Messages

Under `notify`, any of these: `ntfy: {url, token_file}`, `telegram: {token_file, chat}`, `webhook: {url}`. The webhook gets `{"text": "…"}`.

## The reader

Under `agent`, for [Claude Code](https://claude.com/claude-code) on the same machine as the engine:

| Setting | Meaning | Default |
| --- | --- | --- |
| `command` | Path of the program | `claude` |
| `model` | Which model reads | `sonnet` |
| `max_usd` | Limit for one reading | 1 |
| `env_file` | File with its login, as `CLAUDE_CODE_OAUTH_TOKEN=…` or `ANTHROPIC_API_KEY=…` | none |

It gets the release notes and the names of your variables, never their values. It cannot run anything.

## One service

| Setting | Meaning |
| --- | --- |
| `title`, `about`, `group`, `link` | How it looks in the page |
| `mode` | `auto`: by itself. `manual` (default): when you press the button. `watch`: only show versions |
| `dir`, `file` | Folder of the compose project, and the file if it has an unusual name |
| `update` | The compose services that carry the version, updated together |
| `with` | Compose services that are stopped and started with them, such as the database |
| `data` | Everything they write: folders, or `volume:name`. `none` if nothing |
| `ignore` | What they write but may be lost, such as a cache. `target:/path` names a place inside the container |
| `check` | `url` that must answer, and optionally `status`, `contains`, `host` (the Host header), `log_fail` (a pattern that must not appear in the log) |
| `counts` | Numbers that may not fall: `in` (service), `run` (command that prints a number), `what` (in words) |
| `tag` | How versions look in the registry, for example `"{v}-alpine"` |
| `only` | Pattern for the versions that are wanted, for example `'^17\.'` |
| `major` | How many parts of the number make a major version: `2` for `2026.12.1`. By default the first part that is not zero |
| `majors` | `ask`: major versions always wait for you |
| `github` | `owner/repository` with the release notes |
| `commands` | Commands a migration may need, by name. The reader can only choose from these |
| `wait_days`, `keep` | Own waiting time; number of backups to keep (3) |
| `ready_seconds`, `stable_seconds` | How long it may take to start (600), and how long it is watched after that (60) |

A watched service needs `current`, which tells what runs: `{container: name}`, `{container: name, run: [command]}`, `{url: …}` or
`{command: […]}`, each with an optional `match` pattern. It needs `image`, `github` or `npm` for the newest version, and `why` tells the reader of the page why it is only watched.
