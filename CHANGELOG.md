# Changelog

## 1.4.1
- Mobile / interface switches now send the same command as the router web UI (`interface up/down` followed by a configuration save), so the router web UI and Home Assistant agree.
- Reboot button uses stable Home Assistant import paths.

## 1.4.0
- Wi-Fi switches now control the router's own Wi-Fi networks (`Home`, `Guest`, ...) **band by band** (2.4 GHz / 5 GHz), exactly like the router web UI, and save the configuration.
- Networks (and their bands) added on the router later get their switches automatically, without restarting Home Assistant.
- Existing entity ids (`switch.keenetic_wifi_wifimasterN_accesspointM`) are kept.
- Turning off the last band of a network is refused with a clear message (use the router's "Active" switch for that).
- Routers without MWS keep the old access-point switches.

## 1.3.2
- New button: **Reboot router**.

## 1.3.1
- Switches check the router's answer, show an error in Home Assistant when a command is rejected, and write one diagnostic log line per change (router reply + state read back).

## 1.3.0
- Login for KeeneticOS 5.x: **NDW4** (Argon2id) with automatic fallback to the older NDW2 challenge login. Fixes "Failed to authenticate" for users created on KeeneticOS 5.x.
- A normal router web-interface login (session cookie) is used instead of the old unauthenticated port 81 -> 79 forwarding. Default port is now 80. The old forwarding still works as a fallback.
- Fixed `InvalidUrlClientError` when the router was discovered with an IPv6 address; SSDP no longer overwrites the stored host with IPv6.
- One shared HTTP session, serialised login, proper cleanup on unload.
- Added `translations/en.json` and `translations/tr.json`.
