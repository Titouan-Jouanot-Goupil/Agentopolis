# Run Agentopolis on Windows 11 with WSL2

This guide runs the city in Ubuntu on WSL2 with Docker Engine in rootless mode. The city expects Linux paths such as `/srv/city` and systemd, so keep the repository and city data in Ubuntu's Linux filesystem. Do not use Docker Desktop for this setup. Docker Engine is the free engine; Docker Desktop commercial use in larger enterprises requires a paid subscription ([Docker Desktop license terms](https://docs.docker.com/desktop/setup/install/windows-install/)).

## 1. Install WSL2 and Ubuntu

Open PowerShell as Administrator:

```powershell
wsl --install -d Ubuntu
```

Restart Windows if prompted. Launch Ubuntu from the Start menu and create its Linux username and password. Confirm the distro is WSL2 in PowerShell:

```powershell
wsl --list --verbose
```

If Ubuntu shows version `1`, convert it with `wsl --set-version Ubuntu 2`. Microsoft's installation and command references: [Install WSL](https://learn.microsoft.com/en-us/windows/wsl/install) and [Basic WSL commands](https://learn.microsoft.com/en-us/windows/wsl/basic-commands).

## 2. Enable systemd

In Ubuntu, edit `/etc/wsl.conf` and add:

```ini
[boot]
systemd=true
```

From PowerShell, restart WSL:

```powershell
wsl --shutdown
```

Launch Ubuntu again, then check `systemctl is-system-running`. WSL systemd setup and the required restart are described in [Microsoft's systemd guide](https://learn.microsoft.com/en-us/windows/wsl/systemd).

## 3. Install Docker Engine and enable rootless mode

In Ubuntu, install Docker Engine using the official [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/) instructions (set up Docker's apt repository, then install the Engine, CLI, containerd, Buildx, and Compose packages). Also install the rootless extras and rootless prerequisites:

```bash
sudo apt-get update
sudo apt-get install -y uidmap dbus-user-session docker-ce-rootless-extras
```

Do not install Docker Desktop. Docker Engine's rootless mode runs both the daemon and containers as a non-root user; Docker lists `uidmap`, subordinate UID/GID ranges and the rootless setup tool as requirements. See [Docker rootless mode](https://docs.docker.com/engine/security/rootless/).

The repository's host script creates the dedicated `city` account, subordinate ID ranges, user systemd service and rootless daemon. Keep Ubuntu's system Docker service disabled so the city uses rootless Docker only:

```bash
sudo systemctl disable --now docker.service docker.socket
```

The Docker Engine installation page and [rootless setup instructions](https://docs.docker.com/engine/security/rootless/) cover the engine and rootless tool. The repository script performs the per-user setup in the next step.

## 4. Install and start the city

In Ubuntu, clone the repo to the Linux filesystem (not under `/mnt/c`):

```bash
sudo mkdir -p /srv/city
sudo chown "$USER":"$USER" /srv/city
git clone https://github.com/Titouan-Jouanot-Goupil/Agentopolis.git /srv/city/app
```

Install Docker Engine and `docker-ce-rootless-extras` first as described above. Then run the normal host setup with the WSL-specific options:

```bash
sudo /srv/city/app/ops/install-host.sh --no-auto-reboot --no-swap
```

The script's Docker install step detects the already-installed rootless extras and skips its Debian repository setup. `--no-auto-reboot` avoids scheduling the Debian VM's unattended-upgrades reboot; `--no-swap` avoids creating the VM swap file. The script still enables unattended-upgrades and installs the status systemd units. The city account and rootless daemon are configured by the script as usual.

Continue with [README-LARGE.md, “Start the city”](../README-LARGE.md#2-start-the-city-as-city): open a city login shell, run `ops/make-secrets.sh`, initialize status reporting if desired, build the worker and scanner images, start Compose, pull the local model, and create the admin. Use Ubuntu's `machinectl shell city@` as the README specifies; the rootless Docker daemon is a systemd user service. Follow README-LARGE's later nginx and update sections only if you separately arrange those services for your setup; this guide's local Windows access uses the published app port directly.

No VM reboot automation is suitable here: WSL controls the Linux VM lifecycle. The Docker repository in `ops/install-host.sh` targets Debian, so installing Ubuntu's Docker packages before running it is required to skip that part. These differences follow directly from the repository's [host installer](install-host.sh) and the [normal host setup instructions](../README-LARGE.md#1-host-setup-as-root-once).

## 5. Open the site from Windows

After `docker compose up -d --build` completes, open:

```text
http://127.0.0.1:3032/city
```

WSL2 forwards services listening on localhost in Linux to Windows localhost by default; see [Microsoft's WSL networking guidance](https://learn.microsoft.com/en-us/windows/dev-environment/wsl-interop) and [WSL configuration reference](https://learn.microsoft.com/en-us/windows/wsl/wsl-config). This is a local HTTP address; no public domain or TLS proxy is needed for this setup.

## 6. WSL2 limits and tuning

WSL2's VM can shut down after its idle timeout. Keep an Ubuntu terminal/session open while you want the city available. Microsoft documents `vmIdleTimeout` in [WSL configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config); it can be set in `%UserProfile%\.wslconfig` under `[wsl2]` to adjust the idle VM timeout in milliseconds. Apply `.wslconfig` changes by running `wsl --shutdown` in PowerShell and starting Ubuntu again.

The same `%UserProfile%\.wslconfig` file can cap WSL2 memory. For example:

```ini
[wsl2]
memory=8GB
vmIdleTimeout=3600000
```

Choose a memory cap that fits the Windows PC and the containers you plan to run. Microsoft documents the `memory` setting and `.wslconfig` location in [Advanced settings configuration in WSL](https://learn.microsoft.com/en-us/windows/wsl/wsl-config). The example values are configuration examples, not requirements.
