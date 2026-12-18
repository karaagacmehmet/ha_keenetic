[![GitHub Release](https://img.shields.io/github/v/release/karaagacmehmet/ha_keenetic?style=flat&color=%23A349A4)](https://github.com/karaagacmehmet/ha_keenetic/releases)

# Keenetic Router Integration for Home Assistant

[Türkçe](README_TR.md)

A Home Assistant custom integration for Keenetic routers: system information, Wi-Fi networks, ethernet ports, mesh nodes, mobile (LTE) interfaces, and router reboot.

This project is a modified version of [akinin/ha_keenetic](https://github.com/akinin/ha_keenetic) (MIT licence), updated for KeeneticOS 5.x.

## Features

- System information (CPU, memory, uptime), ethernet port status and statistics, mesh nodes
- **Wi-Fi switches per network and band** (e.g. *Guest 2.4GHz*, *Guest 5GHz*), behaving exactly like the router web UI
- Mobile (USB LTE) interface switch
- **Reboot router** button (under the device's configuration entities)
- Works with the login of KeeneticOS 5.x (NDW4, Argon2id) and older firmware (NDW2); the right method is chosen automatically

## Installation

### HACS (custom repository)

1. HACS -> three-dot menu -> **Custom repositories**
2. Repository: `https://github.com/karaagacmehmet/ha_keenetic`, category: **Integration**
3. Install **Keenetic Router**, then restart Home Assistant
4. Updates appear in HACS whenever a new release is published here

### Manual

Copy `custom_components/ha_keenetic` into your Home Assistant `config/custom_components/` folder and restart.

## Setup

*Settings -> Devices & services -> Add integration -> Keenetic Router*

| Field | Value |
|---|---|
| Host | the router's **IPv4** address, e.g. `192.168.1.1` |
| Port | `80` (the router web interface) |
| Username / password | `admin`, or a separate router user |

A separate user works if it has the **Web interface** permission. (Tested on Hero 4G+, KeeneticOS 5.2: a user with only "Web interface" and limited rights could read data and switch networks.) Users created on KeeneticOS 5.x can only log in with the NDW4 method, which this version supports.

The old method (port forwarding `81 -> 79`, no login) still works as a fallback if you use it; it is no longer required. If you keep such a rule, restrict it to the Home Assistant IP address.

If the router is discovered automatically (UPnP), only IPv4 discoveries are accepted.

## Entities

- **Sensors**: system, Wi-Fi, ethernet, mesh, mobile information
- **Switches**: one per Wi-Fi network and band; mobile interface
- **Button**: Reboot router

### Notes

- Wi-Fi switches change the band list of the network (like ticking "2.4"/"5" in the router UI) and **save the configuration**, as the router UI does. Avoid switching them in very frequent automations.
- The last remaining band of a network cannot be switched off from Home Assistant; use the router's *Active* switch.
- After a reboot the router is offline for a few minutes; entities become available again by themselves.
- Every switch/reboot command writes one line to the Home Assistant log (`Keenetic ... -> HTTP 200, ok=True ... read back: ...`). Include it when reporting a problem.

## Troubleshooting

- *Failed to authenticate*: use the IPv4 address and port 80; check the user has the **Web interface** permission. The log line says which step failed (NDW4 phases or NDW2).
- `tools/keenetic_login_test.py` (Python 3, `pip install cryptography`) tests the login and the endpoints the integration uses from your PC; `tools/keenetic_login_test.sh` is a curl version for the Home Assistant terminal (old NDW2 login only).

## License

MIT, see [LICENSE](LICENSE). Original work by Anton Akinin.
