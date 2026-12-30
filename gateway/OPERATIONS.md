> **Reference note:** Earlier standalone gateway runbook; not current public service provisioning. See [V7 operations](../docs/operations.md).

# Owner runbook · Ubuntu and Windows

These procedures require the owner's review and separate approval for host
changes. Use a local console, keep a second owner session available, and record
the original settings before changing anything. The application performs no
system administration. Keep secrets, private configuration and logs local.

## Ubuntu runtime prerequisites

Inspect listeners, current service, existing drop-ins and available resources.
Use the actual unit name if it differs. Review configuration privately.

```bash
ip -brief address
sudo ss -ltnp
systemctl status ollama.service
systemctl cat ollama.service
systemctl show ollama.service -p DropInPaths
ollama --version
ollama list
ollama ps
free -h
df -h "$HOME"
```

Require Ollama on 127.0.0.1:11434 only. Stop here for unexpected wildcard or
LAN listeners. Keep all other inference clients closed. Wait for idle expiry
or explicitly release known idle models before startup. A gateway restart
treats existing residency as external, even for the same tag.

After approval and while idle, back up the existing directory to a unique
root-only location if it exists. Preserve the original Vulkan and iGPU
drop-ins. Choose a new unused filename, checking existing override order.

```bash
sudo cp -a /etc/systemd/system/ollama.service.d /root/ownio-ollama-before-003
sudoedit /etc/systemd/system/ollama.service.d/99-ownio-limits.conf
```

The new file contains only the following service settings.

```ini
[Service]
Environment="OLLAMA_MAX_LOADED_MODELS=1"
Environment="OLLAMA_NUM_PARALLEL=1"
```

If the drop-in directory is absent, create it with owner approval first.
Restart only when the owner confirms no other work is running.

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama.service
systemctl is-active ollama.service
systemctl show ollama.service -p Environment --value | tr ' ' '\n' | grep -E '^OLLAMA_(VULKAN|IGPU_ENABLE|MAX_LOADED_MODELS|NUM_PARALLEL)='
sudo ss -ltnp
ollama ps
```

Verify both limits equal 1, both original GPU settings retain their prior values,
and loopback isolation holds. During the first short gateway call confirm
processor allocation with `ollama ps` and the existing GPU monitor. Record
observations separately from configured limits. For rollback stop gateway,
remove only the new limits file, reload systemd and restart Ollama when approved.
Compare against the backup and verify original configuration and listeners.
See the [Ollama FAQ](https://docs.ollama.com/faq).

## Recovery after interruption

1. Stop clients and the gateway. Wait for shutdown. Ctrl+C allows a bounded
   drain. An unfinished operation leaves a private marker at `~/.ownio/inflight`.
   Reopening the gateway preserves lockout. Do not remove the marker by hand.
2. Establish exclusive access. Inspect service logs privately, running clients,
   GPU activity and resident models. An empty `ollama ps` alone cannot prove
   execution or pending work ended. If cessation cannot be established, keep
   the gateway stopped until the owner separately approves a controlled Ollama
   restart. Verify the old daemon and runners have terminated and no client
   can resubmit. Recheck effective configuration and empty residency.
3. Only after actual cessation is verified, run
   `python -m gateway.keys recover --verified-idle` under the gateway account
   with the gateway stopped. The command requires the instance lock and
   acknowledges operator verification. It performs no runtime checks itself.
   Restart the gateway and inspect health and owner status. If the state
   directory, permissions or disk failed, repair that problem before resuming.
4. To roll back application use, stop the tunnel and gateway, revoke temporary
   keys, retain private state and switch back to the prior checkout. Resolve
   uncertainty before using the playground or any other inference client.

## SSH tunnel

On Ubuntu, inspect `systemctl status ssh.socket ssh.service`, `sudo ss -ltnp`,
`sudo ufw status numbered`, active network interfaces and existing SSH policies.
On Windows inspect `Get-Command ssh`, `ssh -V` and `Get-NetIPConfiguration`.
If components are missing, use the owner-approved Ubuntu OpenSSH server and
Windows OpenSSH Client installation procedures. Installing a server may enable
a listener. Review LAN restrictions before installation. Avoid router forwarding,
UPnP, public IP exposure, reverse forwarding or raw Ollama forwarding.

Generate a passphrase-protected key on Windows at a new path. Keep the private
key on Windows. Transfer only the .pub file via a trusted channel.

```powershell
ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\ownio_lan"
```

Use a dedicated unprivileged Ubuntu forwarding account with no sudo membership,
no password login and only this authorized public key. For example, after
approval use `sudo adduser --disabled-password --gecos "" ownio-forward`
if that account name is unused. Set .ssh to 0700 and authorized_keys to 0600,
owned by that account. Replace placeholders with the verified desktop LAN
address and the actual public key on a single line.

```text
from="DESKTOP_LAN_IP",restrict,port-forwarding,permitopen="127.0.0.1:8000" ssh-ed25519 PUBLIC_KEY_DATA
```

Back up the SSH configuration before editing. Review Include and Match order.
Append this dedicated Match block at the end of the main sshd configuration,
outside global directives. Check effective values before reloading.

```text
Match User ownio-forward
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen 127.0.0.1:8000
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitTunnel no
    MaxSessions 0
```

```bash
sudo sshd -t
sudo sshd -T -C user=ownio-forward,host=DESKTOP_HOST,addr=DESKTOP_LAN_IP
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

Verify the owner account separately with its actual source and username.
If UFW is already active and changes are approved, restrict SSH to the intended
source and interface, for example
`sudo ufw allow in on LAN_INTERFACE from DESKTOP_LAN_IP to LAPTOP_LAN_IP port SSH_PORT proto tcp`.
Check earlier broad allows, IPv6 and other firewall managers. A new allow rule
alone does not narrow existing rules. Preserve owner access, avoid enabling or
disabling the whole firewall, and leave 8000 and 11434 closed to LAN clients.
After validation and approval reload the active SSH service with
`sudo systemctl reload ssh.service` where applicable. Test a second owner login
before closing the original session. Review [Ubuntu OpenSSH](https://ubuntu.com/server/docs/how-to/security/openssh-server/)
and [sshd_config](https://man.openbsd.org/sshd_config).

Compare the Ed25519 host fingerprint shown on Windows with the Ubuntu console
out of band before accepting it. Stop on mismatch. Use the actual LAN address
and SSH port. Keep the PowerShell tunnel window open.

```powershell
ssh -N -T -i "$env:USERPROFILE\.ssh\ownio_lan" -o IdentitiesOnly=yes -o ExitOnForwardFailure=yes -o HostKeyAlgorithms=ssh-ed25519 -p SSH_PORT -L 127.0.0.1:8000:127.0.0.1:8000 ownio-forward@LAPTOP_LAN_IP
```

If local 8000 is occupied, change only the first port to 18000 and pass
`--port 18000` to the smoke script. The desktop URL is
`http://127.0.0.1:8000/v1`. SSH encrypts the LAN hop. Bearer authentication
still applies. Recheck changed DHCP addresses before reconnecting. A reservation
is optional and requires owner approval.

In another Windows terminal, use the feature checkout and a separate Python
3.14 environment. The client needs only the SDK. Use hidden prompts privately.

```powershell
py -3.14 -m venv .venv-client
.\.venv-client\Scripts\python.exe -m pip install openai==3.72.0 httpx2==2.18.1
curl.exe --noproxy "*" http://127.0.0.1:8000/health
.\.venv-client\Scripts\python.exe gateway\smoke.py
```

Expect a model list and two short 2B responses, including one stream. Verify
laptop GPU activity and status concurrently. Check with `Test-NetConnection`
that direct laptop LAN ports 8000 and 11434 are inaccessible. Once idle,
Ctrl+C the SSH client and verify the desktop loopback health request fails.
A dropped tunnel during generation can trigger recovery. For rollback remove
the dedicated authorized key, restore the backed-up SSH configuration after
reviewing intervening edits, validate and reload, and remove only the added
firewall rule after checking its number. Retest existing owner access.

## Owner acceptance record

Run the mocked overload tests first. Use temporary consumer keys and no private
prompts. Do one short 2B test first. Observe `btop`, GPU busy percentage,
`ollama ps`, temperatures and RAM/swap before, during and after each step.
Check the JSONL metadata and owner snapshot for timings, rates and failures.

* Run the smoke script with `--mode pair` using two separate temporary keys.
  Observe one active and at most one waiting. Keep saturation testing mocked.
* With safe margins and continuous supervision, `--mode sustain` sends up to
  60 sequential 4B requests over roughly ten minutes with ten-second rests,
  64 output tokens and fresh history. An in-progress call may extend the run.
  Stop near 90°C as a conservative test cutoff, or sooner for rapid memory
  growth, heavy swap, unresponsiveness, repeated errors or sustained slowdown.
  This cutoff is an operational precaution.
* Switch back to 2B and verify the prior tag leaves memory before 2B loads.
  Leave inference idle for five minutes and verify expiry and memory recovery.
  A short experimental 9B call is optional only with safe memory headroom.
  End on idle, close the tunnel and revoke temporary credentials.
* Record date, runtime version, model and digest, test duration, completions,
  failures, peak queue depth, observed waits, tokens/s, time to first text,
  GPU allocation/busy percentage, peak temperature, RAM/swap baseline, peak
  and recovery, idle expiry and listener isolation. Keep unmet checks open.
