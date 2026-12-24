# Belay

Belay updates your Docker Compose services by itself, and takes an update back when it goes wrong.

Before it touches a service, it tries the new version on a copy, with a copy of your data and no way out to the
network. Then it makes a backup, installs the version, and checks that the service really works. If anything is off, the old version and its data
come back, and you get a message. In climbing, the belay is the rope that holds you when you fall.

![The first page: what comes next, and when](docs/home.png)

## What you see

- The version that runs, the next one, and the day and time it goes in.
- What changes, what breaks, and the migration steps, taken from the release notes.
- Buttons for "Update now", "Skip this version", "Pause" and "Go back".
- Every update so far, with a report that you can read line by line.

| One service | On a phone, at night |
| --- | --- |
| ![One service](docs/service.png) | ![On a phone](docs/phone.png) |

Look around in a demo with invented services. It needs no settings and touches nothing:

```sh
docker run --rm -p 127.0.0.1:8080:8080 ghcr.io/joel/belay:0.1.1 demo
```

Then open http://127.0.0.1:8080.

## How an update goes

1. **Look.** Belay asks the registries for new versions every few hours. It waits three days, so that others find the bad releases.
2. **Read.** For a major version, Claude Code can read the release notes, write a short summary and propose the migration
   steps. This is optional. Without it, major versions wait for you.
3. **Try.** The new version starts on a copy of the service and its data. Your service freezes while its data is copied. For a small one that is a second or two.
   If the copy does not work, nothing else happens.
4. **Back up.** The service stops, and its data goes into an archive with a checksum.
5. **Update and check.** The new version starts. It must answer, stay up, keep its log clean, and still have all its rows or files.
6. **Go back, if needed.** The old version and every byte of its data return, and Belay proves it with the checksum.

If the power fails halfway, Belay finishes or takes back the update at the next start.

**No service gets in without a fire drill.** Before Belay looks after a service, it makes an update fail on purpose, on
a copy, and damages the data. Only a service that comes back whole may be updated.

## Start

You need Docker with Compose, on Linux.

```sh
mkdir belay && cd belay
curl -fsSLO https://raw.githubusercontent.com/joel/belay/main/compose.yaml
curl -fsSL https://raw.githubusercontent.com/joel/belay/main/belay.example.yml -o belay.yml
```

1. Edit `belay.yml`. One block per service.
2. In `compose.yaml`, replace `/srv/apps` by the folder that holds your compose projects.
3. Check your settings: `docker compose run --rm engine config`. Belay lists everything it does not like.
4. Start it: `docker compose up -d`
5. Read the setup code with `docker exec belay-web belay setup-code`, open http://127.0.0.1:8080 and choose a password.
6. Press "Start the fire drill" for each service.

A service looks like this:

```yaml
services:
  tasks:
    title: Tasks
    dir: /srv/apps/tasks # the folder of compose.yaml
    mode: auto # or manual, or watch
    update: [vikunja] # carries the version
    with: [db] # stopped and started with it
    data: [./files, "volume:db"] # everything it writes
    github: go-vikunja/vikunja # release notes
    check: { url: "http://127.0.0.1:3456/api/v1/info", contains: version }
```

More: [installing it](docs/install.md), [all settings](docs/settings.md), [how it works inside](docs/how-it-works.md).

## What it does not do

- It does not touch your compose files. It writes the exact version into a `docker-compose.override.yml` next to them.
- It refuses services it cannot copy safely: privileged ones, those with devices or the Docker socket, and those built on the spot. Use `mode: watch` to
  see their versions anyway.
- It does not upgrade Postgres from one major version to the next. That needs a dump and a restore.
- It is no replacement for your backups. Its own backups live on the same machine.
- The service is down while its data is backed up. For most home services that is seconds; for a terabyte it is not.

## Good to know

The engine can use Docker, which is as powerful as root. The web page is a separate process without that access: it can only ask
for a short, fixed list of actions. Still, keep it off the open internet. [SECURITY.md](SECURITY.md) explains the limits.

Belay is young. It has tests against a real Docker with updates that fail in many ways, but it has not seen your
services. Start with one that you can afford to lose.

## Licence

[MIT](LICENSE). The font is [Signika](https://github.com/googlefonts/Signika) by Anna Giedryś, under the SIL Open Font License.
