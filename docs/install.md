# Installing Belay

Belay has two parts. The **engine** does the work and needs Docker. The **web page** shows it and needs only a socket to the engine.

## Both in containers

This is the way in the [README](../README.md#start). Three things matter:

- The folder with your compose projects must have the same path inside and outside of the engine's container, because Docker itself
  resolves the paths. The same is true for `/var/lib/belay`.
- The state folder holds the backups. Give it a disk with room for two copies of your largest service.
- The engine runs as root in its container and has the Docker socket. Nothing else may use that container.

## The engine straight on the server

Choose this when you want Claude Code to read the release notes, or when you prefer systemd.

```sh
sudo useradd --system --create-home --home-dir /var/lib/belay --groups docker belay
sudo python3 -m venv /opt/belay
sudo /opt/belay/bin/pip install git+https://github.com/joel/belay@v0.1.0
sudo install -d /etc/belay && sudo nano /etc/belay/belay.yml
sudo curl -fsSL https://raw.githubusercontent.com/joel/belay/v0.1.0/deploy/belay.service -o /etc/systemd/system/belay.service
sudo systemctl enable --now belay
```

The user `belay` must be able to write in the folders of your compose projects, because the versions are pinned there. If your projects belong to
another user, run the engine as that user.

Run the web page in a container next to it: take `compose.yaml`, remove the `engine` service, and give the web page a user that may use the socket.
The socket belongs to the engine's user and group; `BELAY_SOCKET_GID` in the unit gives it to another group.

## Behind a reverse proxy

Set two variables on the web page:

- `BELAY_URL`: the address in your browser, for example `https://updates.example.org`. Belay then refuses requests from any other page, and its cookie travels over https only.
- `BELAY_PROXIES`: how many proxies are between the browser and Belay. It is needed to slow down the right visitor after wrong passwords.

## Forgotten password

Delete `account.json` in the web page's data folder and restart it. A new setup code appears.

## Taking a service out

Remove its block from `belay.yml` and restart the engine. The pin stays in `docker-compose.override.yml` until you
delete it there, so the service keeps its version until you decide otherwise.
