# How Belay works inside

## Two processes

```
browser ── web page ── Unix socket ── engine ── Docker, registries, GitHub
           no Docker    fixed list      does the work
```

The web page can name an action, a service and a version. The engine checks all three against what it offers at that moment (`belay/api.py`).
Nothing from the page becomes part of a command, a path or a file.

## One way to update

`hop()` in `belay/hop.py` does every update: stop, back up, pin, start, check, and go back on failure. The fire drill uses the
same function on a copy, so it proves the code that later runs for real.

It writes its progress into the backup folder:

| File | Meaning |
| --- | --- |
| `backup.json` | The backup is complete, so there is a way back |
| `returned` | The data was put back. It never happens twice, because the service may have written since |
| `done` | The new version was healthy. From now on its data counts, and Belay never goes back by itself |

After a power cut, the engine reads these files and finishes the story.

## The copy

`isolate()` in `belay/stack.py` builds the copy from what Docker Compose understands of your project:

- It has a network of its own that leads nowhere, and no published ports.
- Every folder or volume that the service writes is replaced by a copy. What is listed under `ignore` starts empty.
- A service on the host's network gets a private network that has the same addresses.
- It is refused when it is privileged, has devices, strong capabilities, the Docker socket, any other socket, or a place it writes to that you did not list.
- `check_isolated()` looks at the finished plan once more, without trusting the code above it.

The live containers are paused while their data is copied, so that all files belong to the same moment. A database starts from that as it
would after a power cut, which every serious database can do.

## Pins

Belay writes `docker-compose.override.yml` with the exact image, as `name:tag@sha256:…`. Docker Compose reads that file by itself, so `docker compose up`
by hand gives the same version. Your own file stays as it is. If there is already an override file, Belay refuses rather than guesses.

## Choosing the next version

- Patch and minor versions: the newest one that is old enough.
- Major versions: one after the other, first to the end of the current line. The first part of the number that is not zero counts as the major.
- A version that failed is on hold until a newer one is out. A version you skipped or left stays away.
- The same version built again with another checksum counts as an update too. It often brings security fixes.

## The reader

Claude Code gets a folder with the notes, may only read, and answers with a form: go or hold, a summary, and steps. A step can set, rename or remove a variable, or run a command
that you declared. Passwords and variables that decide which program runs are out of its reach. The steps are checked in `belay/agent.py` and
tried on the copy first. If the copy fails, the reader sees the log and gets one more try.

## Tests

`pytest` takes a second. `BELAY_E2E=1 pytest tests/test_e2e.py` needs Docker and about a quarter of an hour. It publishes an app to a
local registry in versions that crash, lose data without a word or rename a setting, and it cuts the power at the worst moments.
