[README.md](https://github.com/user-attachments/files/35464702/README.md)
# Yahoo! Messenger Mobile Revival

A small, self-hosted server that lets old Yahoo! Messenger mobile apps sign in, show a
friend list and exchange 1:1 messages again.

| App | Version | Tested on |
|---|---|---|
| Y! Messenger (iOS) | 2.0.1 | iPhone 2G, iOS 3.1.3 (jailbroken) |
| Yahoo! Messenger (Android) | 1.2.0 (`com.yahoo.mobile.client.android.im`, minAPI 6) | a modern Android phone (send and receive work); Android 2.3 can sign in and send, but receiving does not work yet |

These apps do not use the old YMSG protocol. They talk to Yahoo's "Proton" REST/JSON API
(`/v1/session`, `/v1/notifications`, `/v1/message/...`) and sign in with the `pwtoken`
login. The server in this repository implements just enough of that API.

## What works

- Sign-in with any user name and password (accounts are created on first sign-in)
- Friend list: every registered user is a friend of every other user
- Presence (available, busy, away, invisible, offline) and status messages
- 1:1 text messages between users, including offline messages
- Two built-in bots: `echobot` (repeats what you send) and `helpbot`
- The same account can be used on several devices at the same time (e.g. an iPhone and an Android phone)
- Sessions survive a server restart

## What does not work (yet)

- Adding/removing friends, editing groups
- Display images (avatars), file transfer, voice/video calls, conference chat
- Android 2.3: receiving messages (the push channel does not start there). Newer Android versions work.

## Requirements

- A PC that stays on and is on the same Wi-Fi/LAN as your phones, running **Python 3** (standard library only)
- For patching the Android app: **Java** (JRE 8 or newer) and internet access on the first run
- For iOS: a jailbroken device with SSH access, and `ldid` to re-sign the patched binary

## 1. Start the server

```
python ymrevival_server.py
```

- Listens on port 80 by default (`--port N` to change it, `--closed` to stop auto-creating accounts).
- Allow Python through the Windows firewall when asked.
- Data is stored in `ym_data.json`, the request log in `ym_server.log` (keep it for troubleshooting).
- Note the PC's IPv4 address (`ipconfig` on Windows). If it changes, redo the steps below with the new address.
  Reserving a fixed IP for the PC in your router (DHCP reservation) avoids this.

## 2. Android

1. Patch the original APK so it talks to your server instead of Yahoo:

   ```
   python patch_apk.py <original.apk> <server-ip>
   ```

   Example: `python patch_apk.py com.yahoo.mobile.client.android.im_1.2.0-4237.apk 192.168.11.23`
   produces `Y_Messenger_Android_192.168.11.23.apk`. The script downloads apktool and
   uber-apk-signer into `./tools` on the first run. You can run it again on an already
   patched APK to change only the IP.
2. Enable *Unknown sources* on the phone, uninstall the original app if it is installed
   (the signature differs), and install the patched APK.
3. Make sure the phone is on the same network, start the app and sign in with any ID/password.
   Send a message to `echobot` to check that it works.

What the patch changes: the login URL (`https://login.yahoo.com/config/pwtoken_*`) becomes
`http://<server-ip>/config/pwtoken_*`, and the REST host becomes `<server-ip>`. Both can also be
overridden with `/sdcard/Yahoo!/Messenger/Debug/config.properties`:

```
yimServerOverride=192.168.11.23
loginServerOverride=192.168.11.23
loginScheme=http
```

Debug logging of the app can be switched on in the same file with `enableFileLogging=true` and
`logLevel=2`; logs appear under `/sdcard/Yahoo!/Messenger/Debug/<date>/im.0.log`.

## 3. iOS (jailbroken)

1. Patch the app binary so the login uses plain `http` (the app's HTTPS login cannot be
   served by this server):

   ```
   python patch_ipa.py Y_Messenger_2.0.1.ipa
   ```

   Install the resulting `Y_Messenger_2.0.1_revival.ipa`. If the app is killed right after launch,
   the modified binary needs a fresh signature: copy it to a new file on the device and sign it with
   `ldid -S` (an in-place re-sign can be rejected because of a stale signature cache).
2. Add these lines to `/etc/hosts` on the device (over SSH), using your server's IP:

   ```
   192.168.11.23 mobile.login.yahoo.com
   192.168.11.23 mobile.rest-core.msg.yahoo.com
   ```

   On the test device the position of these lines in the file mattered: if sign-in fails, try moving them.
3. Restart the app and sign in with any ID/password.

## Troubleshooting

- Watch the server's console. A sign-in attempt should show `pwtoken_get` and `pwtoken_login` lines.
  No lines at all means the phone does not reach the PC (wrong IP, different network, firewall, or
  the `hosts`/config change was not applied).
- After the server is restarted, an app that was already signed in keeps using its old session; the
  server restores it automatically. If something still looks stuck, sign out and in again.
- Android shows "Failed to retrieve data from the server": the patched APK does not point to the
  right IP, or the PC is not reachable on port 80.
- Messages sent from Android show "failed" although the server received them, or messages do not
  arrive: make sure you use the latest `ymrevival_server.py`.

## Protocol notes

- Both apps use the REST host `mobile.rest-core.msg.yahoo.com` (`http://<host>/v1`).
- iOS polls `GET /v1/notifications`. Android receives through a long-lived
  `GET /v1/pushchannel/<id>` request and needs `notifyServer` and an `IM` cookie
  (sent in a lowercase `set-cookie` header) in the `POST /v1/session` response.
- Android reads the login cookies (`Y`, `T`) from the `Set-Cookie` headers of `pwtoken_login`;
  iOS reads them from the response body.
- Android treats an empty `200` reply to `POST /v1/message/...` as "sent"; a JSON body is an error.

## Disclaimer

This is an unofficial fan project for preserving and reviving old software. It is not affiliated with
or endorsed by Yahoo. It contains no Yahoo code. Use your own copies of the apps. Do not expose the
server to the internet: it is plain HTTP, has no real authentication, and accepts any password for a
new account.
