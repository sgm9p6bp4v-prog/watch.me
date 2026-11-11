# QLab B to QNAP Speed Test

The client runs on QLab B, bound to `192.168.0.8`. The QNAP listens on `192.168.0.241:5201`. Send is QLab B to QNAP; Receive reverses the traffic without requiring SSH on the NAS. The watch.me HTTP service remains on loopback. Configuration alone does not generate test traffic.

## 1. Prepare the identity on the watch.me Mac

Run in a normal macOS Terminal. Use a new passphrase-protected key; do not overwrite an existing key. Enter the passphrase locally, not in chat or any configuration file.

```sh
/usr/bin/ssh-keygen -t ed25519 -f "$HOME/.ssh/watch-me-qlab-b" -C watch-me-qlab-b
/usr/bin/ssh-add --apple-use-keychain "$HOME/.ssh/watch-me-qlab-b"
```

Transfer **only** `watch-me-qlab-b.pub` and `watch_me/remote/qlab_iperf_runner.pl` to QLab B using a trusted local transfer. Leave the private key in the watch.me Mac's SSH directory. OpenSSH uses the corresponding identity loaded into the local agent; watch.me only reads the public key and host pin.

## 2. Authorize only the runner on QLab B

Use the selected QLab B account's own Terminal. In macOS **Sharing > Remote Login**, allow access only to the account chosen for the test and keep full disk access off. Prefer a non-admin account that can execute the already-installed iperf3. Do not turn on remote login on the NAS.

Check `id -un`, `command -v iperf3`, `iperf3 --version`, and `/usr/bin/perl -v`. Install the transferred runner as a file in that account's private home directory, not in a shared writable folder. For example, if it arrived in Downloads:

```sh
umask 077
mkdir -p "$HOME/.watch-me" "$HOME/.ssh"
/usr/bin/install -m 700 "$HOME/Downloads/qlab_iperf_runner.pl" "$HOME/.watch-me/qlab_iperf_runner.pl"
touch "$HOME/.ssh/authorized_keys"
chmod 700 "$HOME/.ssh"
chmod 600 "$HOME/.ssh/authorized_keys"
```

Add **one** line to that account's `~/.ssh/authorized_keys`. Use the actual absolute paths and the contents of the transferred **public** key in place of the examples. Preserve existing entries. Never add the same dedicated key as an unrestricted line.

```text
restrict,command="/usr/bin/perl /Users/QLAB_USER/.watch-me/qlab_iperf_runner.pl /usr/local/bin/iperf3" ssh-ed25519 PUBLIC_KEY_DATA watch-me-qlab-b
```

If a path contains spaces, enclose it in escaped double quotes inside the `command="..."` field. The `restrict` option disables forwarding and PTY allocation. The runner accepts only the fixed QNAP address and port, typed test parameters, and one test at a time. It terminates the client when its SSH input closes or its watchdog expires.

From QLab B's own Terminal, read the **public** host key at `/etc/ssh/ssh_host_ed25519_key.pub` and transfer it separately as `qlab-b-host.pub`. Verify its fingerprint on QLab B with `/usr/bin/ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Do not establish trust from an unverified network scan, and do not transfer any private host key.

## 3. Register the profile on the watch.me Mac

From the project root in Terminal, replace `QLAB_USER` with the short account name from QLab B. This example assumes the verified QLab B public host key was transferred into Downloads.

```sh
umask 077
mkdir -p data/network-test-ssh
chmod 700 data/network-test-ssh
cp "$HOME/.ssh/watch-me-qlab-b.pub" data/network-test-ssh/identity.pub
printf '%s\n' 'QLAB_USER' > data/network-test-ssh/user
awk 'NR == 1 && $1 == "ssh-ed25519" { print "192.168.0.8", $1, $2 }' \
  "$HOME/Downloads/qlab-b-host.pub" > data/network-test-ssh/known_hosts
```

All three files are ignored by Git. Restart watch.me from this normal Terminal with `./scripts/run_watch.me.sh` after stopping the old Terminal-owned process. The app inherits the local `SSH_AUTH_SOCK`. Leave the Terminal open. Do not use password fallback, SSH agent forwarding, or disable host key verification.

## 4. Verify

Open Dashboard -> Speed test -> QLab B. Start with TCP, Send, 1 second and 1 Mbit/s. Only **Start test** sends traffic. Check that the result shows QLab B and QNAP and that a real receiver summary is stored in history. Receive uses the same two hosts. The map is inferred from inventory, not a packet trace; an unmapped endpoint can still be measured.

The profile indicates local setup readiness, not remote authentication. A host-key change must be verified on QLab B before replacing the pin. If authentication fails, confirm the dedicated identity is loaded with `/usr/bin/ssh-add -l` and check the restricted key entry on QLab B.

To disable the origin, move the local profile's `user` file out of the profile directory. To revoke the key, remove only its restricted line from QLab B's `authorized_keys`. No QNAP changes are needed.

References: [Apple Remote Login](https://support.apple.com/guide/mac-help/allow-a-remote-computer-to-access-your-mac-mchlp1066/mac), [OpenSSH client identity and pinning](https://man.openbsd.org/ssh_config#IdentityFile), [OpenSSH restricted keys](https://man.openbsd.org/sshd#AUTHORIZED_KEYS_FILE_FORMAT).
