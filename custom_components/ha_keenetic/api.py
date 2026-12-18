"""API client for Keenetic routers."""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
import aiohttp
from typing import Dict, Any

from .const import (
    API_SYSTEM,
    API_VERSION,
    API_INTERFACE,
    API_MESH,
    MANUFACTURER
)
from .ethernet_processor import EthernetProcessor
from .wifi_processor import WiFiProcessor
from .mesh_processor import MeshProcessor
from .mobile_processor import MobileProcessor
from .usb_modem_processor import UsbModemProcessor

_LOGGER = logging.getLogger(__name__)
_TURKISH_ENCODINGS = ("utf-8", "iso-8859-9", "windows-1254", "latin-1")
# Session-cookie logins are re-checked at most this often (seconds).
_REAUTH_SECONDS = 10

async def _safe_json_from_response(resp: aiohttp.ClientResponse):
        """
        JSON'ı güvenli biçimde yükle:
        1) resp.json(content_type=None)  -> Content-Type yanlış olsa da dener
        2) ham bayttan çeşitli encoding kombinasyonlarıyla decode + json.loads
        """
        # 1) En doğru ve hızlı yol
        try:
            return await resp.json(content_type=None)
        except Exception as e1:
            _LOGGER.debug("resp.json() failed: %s; trying byte-decoding fallbacks", e1)

        # 2) Ham baytları al
        raw = await resp.read()

        # A: JSON 'bytes' ise doğrudan json.loads kabul etmez, decode gerekir
        last_err = None
        for enc in _TURKISH_ENCODINGS:
            try:
                text = raw.decode(enc)
                return json.loads(text)
            except Exception as e2:
                last_err = e2
                continue

        # B: Son çare: hatalı karakterleri atla (json bozulabilir; bu yüzden sadece debug amaçlı)
        try:
            text = raw.decode("utf-8", errors="ignore")
            return json.loads(text)
        except Exception:
            pass

        # Pes: Hata ver, kısa bir önizleme ekle
        snippet = raw[:200].hex()
        raise ValueError(
            f"Failed to parse JSON with common encodings. Last error: {last_err}; "
            f"first-bytes={snippet}"
        )


# ---------------------------------------------------------------------------
# NDW4 login (KeeneticOS 5.x): Argon2id + SCRAM-like exchange over HMAC-SHA3-512.
# Users created on 5.x firmware can ONLY log in this way (the older NDW2 hash
# is rejected even with the right password).
# ---------------------------------------------------------------------------
_NDW4_MAX_MEMCOST_KIB = 262144  # 256 MiB: sanity caps on router-supplied parameters
_NDW4_MAX_ITERATIONS = 64


class _Ndw4Error(Exception):
    """NDW4 login could not be completed (reason in the message)."""


def _argon2id_derive(password: bytes, salt: bytes, iterations: int, memory_kib: int) -> bytes:
    """Argon2id, 64-byte output, 1 lane; parameters are supplied by the router."""
    try:
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    except ImportError:
        Argon2id = None
    if Argon2id is not None:
        return Argon2id(
            salt=salt, length=64, iterations=iterations, lanes=1, memory_cost=memory_kib
        ).derive(password)
    # Optional fallback if the installed 'cryptography' is too old (needs argon2-cffi).
    from argon2.low_level import Type, hash_secret_raw

    return hash_secret_raw(
        secret=password, salt=salt, time_cost=iterations,
        memory_cost=memory_kib, parallelism=1, hash_len=64, type=Type.ID,
    )


def _hmac_sha3(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha3_512).digest()


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def _ndm_data(resp: aiohttp.ClientResponse) -> dict | None:
    """Decode the X-NDM-Data response header (base64 JSON); None if absent/invalid."""
    raw = resp.headers.get("X-NDM-Data")
    if not raw:
        return None
    try:
        data = json.loads(base64.b64decode(raw))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


class KeeneticAPI:
    """Keenetic API client."""

    def __init__(self, host: str, username: str, password: str, port: int = 81) -> None:
        """Initialize the API client."""
        self._host = host
        self._username = username
        self._password = password
        self._port = port
        self._session: aiohttp.ClientSession | None = None
        self._mode: str | None = None  # "session" (cookie login) or "basic"
        self._basic_token: str | None = None  # only set in "basic" mode
        self._authed = False
        self._auth_time = 0.0
        self._interactive_note = ""
        self._auth_lock = asyncio.Lock()
        self._mws_lock = asyncio.Lock()
        # IPv6 literals must be wrapped in brackets inside a URL.
        url_host = self._host
        if ":" in url_host and not url_host.startswith("["):
            url_host = f"[{url_host}]"
        self._base_url = f"http://{url_host}:{self._port}"

    # ------------------------------------------------------------------ session
    def _ensure_session(self) -> aiohttp.ClientSession:
        """Return the shared HTTP session (keeps the router's login cookie)."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                # unsafe=True: the router is addressed by IP and aiohttp's default
                # cookie jar silently drops cookies coming from IP hosts.
                cookie_jar=aiohttp.CookieJar(unsafe=True),
            )
        return self._session

    @asynccontextmanager
    async def _client(self):
        """Yield the shared session without closing it afterwards."""
        yield self._ensure_session()

    async def close(self) -> None:
        """Close the shared session."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        self._authed = False

    def _auth_headers(self) -> dict:
        """Authorization header (only used in basic mode; session mode uses cookies)."""
        if self._basic_token:
            return {"Authorization": f"Basic {self._basic_token}"}
        return {}

    async def _ensure_auth(self) -> bool:
        """Make sure we are logged in; cheaply re-check the cookie session now and then."""
        async with self._auth_lock:
            if self._authed and (
                self._mode == "basic"
                or time.monotonic() - self._auth_time < _REAUTH_SECONDS
            ):
                return True
            return await self._authenticate_locked()

    async def _login_ndw4(self, session: aiohttp.ClientSession, hdrs: dict) -> bool:
        """KeeneticOS 5.x login: three POSTs to /auth carrying data in X-NDM-Data."""
        url = f"{self._base_url}/auth"
        login = self._username
        nonce1 = base64.b64encode(os.urandom(16)).decode()

        # Phase 1: send our nonce, receive salt / server nonce / Argon2 parameters.
        async with session.post(
            url, json={"login": login, "nonce": nonce1}, headers=hdrs
        ) as r1:
            p1 = _ndm_data(r1)
            p1_status = r1.status
        if not p1:
            raise _Ndw4Error(f"phase 1 (HTTP {p1_status}): no X-NDM-Data in the reply")
        try:
            salt, nonce2 = p1["salt"], p1["nonce"]
            iters, memcost = int(p1["iter"]), int(p1["memcost"])
            salt_bytes = base64.b64decode(salt)
        except (KeyError, TypeError, ValueError) as ex:
            raise _Ndw4Error(f"phase 1: unexpected reply fields ({ex!r})") from ex
        if not 0 < iters <= _NDW4_MAX_ITERATIONS or not 0 < memcost <= _NDW4_MAX_MEMCOST_KIB:
            raise _Ndw4Error(f"phase 1: refusing Argon2 parameters iter={iters} memcost={memcost}")

        key = await asyncio.get_running_loop().run_in_executor(
            None, _argon2id_derive, self._password.encode(), salt_bytes, iters, memcost
        )
        client_key = _hmac_sha3(key, "NDW4 Interactive Client Key")
        stored_key = hashlib.sha3_512(client_key).digest()
        server_key = _hmac_sha3(key, "NDW4 Interactive Server Key")
        auth_message = (
            f"login1={login},nonce1={nonce1};"
            f"iter2={iters},memcost2={memcost},nonce2={nonce2},salt2={salt};"
            f"login3={login},nonce3={nonce2}"
        )

        # Phase 2: client proof -> the router answers with its own signature.
        proof = base64.b64encode(
            _xor(client_key, _hmac_sha3(stored_key, auth_message))
        ).decode()
        async with session.post(
            url, json={"login": login, "nonce": nonce2, "proof": proof}, headers=hdrs
        ) as r2:
            p2 = _ndm_data(r2)
            p2_status = r2.status
        signature = (p2 or {}).get("signature")
        if not signature:
            raise _Ndw4Error(
                f"phase 2 (HTTP {p2_status}): no server signature (login/password rejected)"
            )
        try:
            expected = _hmac_sha3(server_key, auth_message)
            if not hmac.compare_digest(expected, base64.b64decode(signature)):
                raise _Ndw4Error("phase 2: server signature mismatch")
        except ValueError as ex:
            raise _Ndw4Error(f"phase 2: bad signature encoding ({ex})") from ex

        # Phase 3: prove we verified the server's signature too.
        auth_message += f";signature4={signature}"
        sig_proof = base64.b64encode(
            _xor(client_key, _hmac_sha3(stored_key, auth_message))
        ).decode()
        async with session.post(
            url,
            json={"login": login, "nonce": nonce2, "signature-proof": sig_proof},
            headers=hdrs,
        ) as r3:
            if r3.status != 200:
                raise _Ndw4Error(f"phase 3: HTTP {r3.status}")

        # The session cookie must now be accepted.
        async with session.get(url, headers=hdrs) as r4:
            if r4.status != 200:
                raise _Ndw4Error(f"session not established (GET /auth -> HTTP {r4.status})")
        return True

    async def _authenticate_interactive(self, session: aiohttp.ClientSession):
        """Keenetic web-interface login on /auth.

        Tries NDW4 (KeeneticOS 5.x) first when the router offers it, then the older
        NDW2 challenge-response. Returns True (logged in), False (login rejected) or
        None when this port does not offer an interactive scheme at all.
        """
        url = f"{self._base_url}/auth"
        # Some setups (proxies, newer firmware) check Origin/Referer on /auth.
        hdrs = {"Origin": self._base_url, "Referer": f"{self._base_url}/"}
        self._interactive_note = ""

        async with session.get(url, headers=hdrs) as resp:
            notes = [f"GET /auth -> HTTP {resp.status}"]
            if resp.status == 200:
                self._interactive_note = notes[0] + " (already logged in)"
                return True  # valid session cookie
            if resp.status != 401:
                self._interactive_note = notes[0] + " (interactive login not offered on this port)"
                return None
            www = " ".join(resp.headers.getall("WWW-Authenticate", [])).lower()
            realm = resp.headers.get("X-NDM-Realm")
            challenge = resp.headers.get("X-NDM-Challenge")

        offers_ndw4 = "x-ndw4-interactive" in www
        offers_ndw2 = realm is not None and bool(challenge)
        if not offers_ndw4 and not offers_ndw2:
            self._interactive_note = (
                notes[0] + " but no NDW4/NDW2 login scheme (no X-NDM-Challenge / x-ndw4-interactive)"
            )
            return None

        if offers_ndw4:
            try:
                if await self._login_ndw4(session, hdrs):
                    self._interactive_note = "; ".join(notes + ["NDW4 login ok"])
                    return True
            except _Ndw4Error as ex:
                notes.append(f"NDW4 failed: {ex}")
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise  # network problem: let authenticate() retry
            except Exception as ex:  # e.g. Argon2 support missing in this Python
                notes.append(f"NDW4 unavailable: {type(ex).__name__}: {ex}")

            if offers_ndw2:
                # The NDW4 attempt consumed the session: fetch a fresh challenge.
                async with session.get(url, headers=hdrs) as resp:
                    if resp.status == 200:
                        self._interactive_note = "; ".join(notes + ["already logged in"])
                        return True
                    realm = resp.headers.get("X-NDM-Realm")
                    challenge = resp.headers.get("X-NDM-Challenge")
                offers_ndw2 = realm is not None and bool(challenge)

        if offers_ndw2:
            md5 = hashlib.md5(
                f"{self._username}:{realm}:{self._password}".encode()
            ).hexdigest()
            password_hash = hashlib.sha256((challenge + md5).encode()).hexdigest()
            async with session.post(
                url,
                json={"login": self._username, "password": password_hash},
                headers=hdrs,
            ) as resp:
                notes.append(f"NDW2 POST /auth -> HTTP {resp.status}")
                self._interactive_note = "; ".join(notes)
                return resp.status == 200

        self._interactive_note = "; ".join(notes)
        return False

    async def authenticate(self) -> bool:
        """Authenticate with the router (serialised: one login at a time)."""
        async with self._auth_lock:
            return await self._authenticate_locked()

    async def _authenticate_locked(self) -> bool:
        """Log in to the router.

        1. Interactive session login on /auth (what the router's web interface
           uses): NDW4 on KeeneticOS 5.x, NDW2 on older firmware.
        2. Fallback: HTTP Basic / unauthenticated RCI port (e.g. a 81 -> 79 forward
           or an HTTP-proxy with basic auth), probing /rci/show/version first.

        Transient problems (timeouts, refused connections, 5xx) are retried, and the
        real reason is logged on failure.
        """
        self._authed = False
        auth_string = base64.b64encode(
            f"{self._username}:{self._password}".encode()
        ).decode()
        probe_paths = (API_VERSION, "/rci/")
        last_problem = "unknown"

        for attempt in range(1, 4):
            transient = False
            try:
                session = self._ensure_session()

                result = await self._authenticate_interactive(session)
                if result is True:
                    self._set_authed("session", None)
                    return True
                if result is False:
                    _LOGGER.error(
                        "Router at %s:%s rejected the login (%s). Check the "
                        "username/password; a non-admin user also needs the "
                        "'Web interface' access right.",
                        self._host, self._port, self._interactive_note,
                    )
                    return False

                for path in probe_paths:
                    url = f"{self._base_url}{path}"
                    async with session.get(
                        url, headers={"Authorization": f"Basic {auth_string}"}
                    ) as response:
                        if response.status == 200:
                            self._set_authed("basic", auth_string)
                            return True

                        body = (await response.text(errors="replace"))[:200]
                        last_problem = (
                            f"GET {url} -> HTTP {response.status}, "
                            f"WWW-Authenticate={response.headers.get('WWW-Authenticate')!r}, "
                            f"body={body!r}"
                        )
                        _LOGGER.debug("Auth probe failed: %s", last_problem)

                        if response.status in (401, 403):
                            _LOGGER.error(
                                "Authentication rejected by router: %s | interactive "
                                "login: %s", last_problem, self._interactive_note or "n/a",
                            )
                            return False
                        if response.status >= 500:
                            transient = True
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as ex:
                last_problem = f"{type(ex).__name__}: {ex}"
                transient = True
                _LOGGER.debug(
                    "Auth attempt %d/3 to %s:%s failed: %s",
                    attempt, self._host, self._port, last_problem,
                )

            if not transient:
                break
            if attempt < 3:
                await asyncio.sleep(2 * attempt)

        _LOGGER.error(
            "Authentication failed for %s:%s - %s | interactive login: %s",
            self._host, self._port, last_problem, self._interactive_note or "n/a",
        )
        return False

    def _set_authed(self, mode: str, basic_token: str | None) -> None:
        if self._mode != mode:
            _LOGGER.info("Keenetic %s:%s: using %s authentication", self._host, self._port, mode)
        self._mode = mode
        self._basic_token = basic_token
        self._authed = True
        self._auth_time = time.monotonic()

    async def _get_system_info(self) -> dict:
        """Get system information."""
        if not await self._ensure_auth():
            return {}

        try:
            async with self._client() as session:
                async with session.get(
                    f"{self._base_url}{API_SYSTEM}",
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        
                        # memory =  disk not ram değil according to router Web interface
                        memory_total = int(data.get("memtotal", 0))
                        memory_free = int(data.get("memfree", 0))
                        memory_usage = round((memory_total - memory_free) / memory_total * 100, 1) if memory_total > 0 else 0

                        # ram
                        mem_str = data.get("memory")
                        ram_used, ram_total = map(int, mem_str.split("/"))
                        ram_percent = round((ram_used / ram_total) * 100,1)

                        return {
                            "cpu_usage": data.get("cpuload", 0),
                            "uptime": data.get("uptime", 0),
                            "memory_usage": memory_usage,
                            "memory_free": memory_free,
                            "hostname": data.get("hostname", ""),
                            "domainname": data.get("domainname", ""),
                            "ram_usage": ram_percent
                        }
                    return {}
        except Exception as ex:
            _LOGGER.error("Error getting system info: %s", str(ex))
            return {}

    async def _get_version_info(self) -> dict:
        """Get version information."""
        if not await self._ensure_auth():
            return {}

        try:
            async with self._client() as session:
                async with session.get(
                    f"{self._base_url}{API_VERSION}",
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        return {
                            "firmware_version": data.get("title", ""),
                            "firmware_branch": data.get("sandbox", ""),
                            "model": data.get("model", ""),
                            "device": data.get("device", ""),
                            "manufacturer": data.get("manufacturer", MANUFACTURER),
                            "hardware_version": data.get("hw_version", ""),
                        }
                    return {}
        except Exception as ex:
            _LOGGER.error("Error getting version info: %s", str(ex))
            return {}

    async def _get_interface_status(self) -> dict:
        """Get interface status."""
        if not await self._ensure_auth():
            return {}

        try:
            async with self._client() as session:
                async with session.get(
                    f"{self._base_url}{API_INTERFACE}",
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        data  = await _safe_json_from_response(response)
                        #data = await response.json()
                        #_LOGGER.warning("Raw interface data received: %s", data)
                        return data
                    return {}
        except Exception as ex:
            _LOGGER.error("Error getting interface status: %s", str(ex))
            return {}

    async def _get_interface_statistics(self, interface_name: str) -> dict:
        """Get interface statistics."""
        if not await self._ensure_auth():
            return {}

        try:
            async with self._client() as session:
                async with session.get(
                    f"{self._base_url}/rci/show/interface/stat?name={interface_name}",
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        return  await _safe_json_from_response(response)
                        #return await response.json()
                    return {}
        except Exception as ex:
            _LOGGER.error("Error getting interface statistics: %s", str(ex))
            return {}

    async def _get_mesh_info(self) -> list:
        """Get mesh network information."""
        if not await self._ensure_auth():
            return []

        try:
            async with self._client() as session:
                url = f"{self._base_url}{API_MESH}"
                _LOGGER.debug("Requesting mesh info from: %s", url)
                async with session.get(
                    url,
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        _LOGGER.debug("Raw mesh data received: %s", data)
                        if isinstance(data, list):
                            return data
                        elif isinstance(data, dict) and "member" in data:
                            return data["member"]
                        return []
                    return []
        except Exception as ex:
            _LOGGER.error("Error getting mesh info: %s", str(ex))
            return []

    async def get_system_info(self) -> dict:
        """Get system information for config flow."""
        try:
            data = await self.get_data()
            
            if not data:
                raise Exception("Failed to get system information")
    
            return {
                "device": data.get("device", "Router"),
                "manufacturer": data.get("manufacturer", "Keenetic"),
                "model": data.get("model", "Router"),
                "firmware_version": data.get("firmware_version", ""),
                "hardware_version": data.get("hardware_version", ""),
                "cpu_usage": data.get("cpu_usage", 0)
            }
        except Exception as ex:
            _LOGGER.error("Error in get_system_info: %s", str(ex))
            raise

    async def get_data(self) -> Dict[str, Any]:
        """Get all required data from router."""
        try:
            async with self._client() as session:
                system_info = await self._get_system_info()
                version_info = await self._get_version_info()
                interface_info = await self._get_interface_status()
                mesh_info = await self._get_mesh_info()

                ethernet_interfaces = await EthernetProcessor.process_ethernet_ports(
                    interface_info,
                    self._get_interface_statistics
                )

                wifi_interfaces = await WiFiProcessor.process_wifi_interfaces(session,self._base_url,self._basic_token)

                mobile_interfaces = await MobileProcessor.process_interfaces(session,self._base_url,self._basic_token)

                usb_modem_interfaces = await UsbModemProcessor.process_interfaces(session,self._base_url,self._basic_token)

                mws_wlan = await self._fetch_mws_wlans(session)

                all_interfaces = {
                    **ethernet_interfaces,
                    **wifi_interfaces,
                    **mobile_interfaces,
                    **usb_modem_interfaces
                }
                          
                processed_mesh = MeshProcessor.process_mesh_nodes(mesh_info)

                return {
                    **system_info,
                    **version_info,
                    "interface": all_interfaces,
                    "mws_wlan": mws_wlan,
                    "mesh": processed_mesh
                }

        except Exception as ex:
            _LOGGER.error("Error getting data: %s", str(ex))
            return {}

    async def _get_wifi_interface_info(self, interface_name: str) -> dict:
        """Get detailed information about specific WiFi interface."""
        if not await self._ensure_auth():
            return {}
    
        try:
            async with self._client() as session:
                async with session.get(
                    f"{self._base_url}/rci/interface/{interface_name}",
                    headers=self._auth_headers(),
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        _LOGGER.debug("WiFi interface data for %s: %s", interface_name, data)
                        return data
                    return {}
        except Exception as ex:
            _LOGGER.error("Error getting WiFi interface info: %s", str(ex))
            return {}

    async def _set_interface_up(self, ap_id: str, up: bool) -> bool:
        """Switch an interface up/down exactly like the router web UI does.

        The UI sends one batch: {"interface": {"name": X, "up": true/false}} followed by
        "system configuration save". Returns True only if the router accepted the command
        (HTTP 200 and no error in the reply). Always logs ONE warning line with the reply and
        the state read back afterwards, so a mismatch with the web UI can be diagnosed.
        """
        action = "up" if up else "down"
        if not await self._ensure_auth():
            _LOGGER.error("Cannot set %s %s: not authenticated", ap_id, action)
            return False

        payload = [
            {"interface": {"name": ap_id, "up": up}},
            {"system": {"configuration": {"save": {}}}},
        ]
        try:
            async with self._client() as session:
                async with session.post(
                    f"{self._base_url}/rci/",
                    headers={**self._auth_headers(), "Content-Type": "application/json"},
                    json=payload,
                ) as response:
                    status = response.status
                    body = (await response.text())[:600]

                try:
                    parsed = json.loads(body) if body.strip() else []
                except ValueError:
                    parsed = []
                results = parsed if isinstance(parsed, list) else [parsed]
                errors = self._find_errors(results[0]) if results else []
                save_errors = self._find_errors(results[1]) if len(results) > 1 else []
                ok = status == 200 and not errors

                # Give the router a moment to apply it, then read the state back.
                await asyncio.sleep(1.5)
                readback = "?"
                try:
                    async with session.get(
                        f"{self._base_url}/rci/interface/{ap_id}",
                        headers=self._auth_headers(),
                    ) as r2:
                        if r2.status == 200:
                            d = json.loads(await r2.text())
                            readback = f"up={d.get('up')}"
                        else:
                            readback = f"HTTP {r2.status}"
                    async with session.get(
                        f"{self._base_url}/rci/show/interface",
                        params={"name": ap_id},
                        headers=self._auth_headers(),
                    ) as r3:
                        if r3.status == 200:
                            d = json.loads(await r3.text())
                            if isinstance(d, dict):
                                readback += (f", state={d.get('state')}, link={d.get('link')}, "
                                             f"connected={d.get('connected')}")
                        else:
                            readback += f", show/interface HTTP {r3.status}"
                except Exception as ex:  # diagnostics only
                    readback += f" (read-back failed: {type(ex).__name__})"

                _LOGGER.warning(
                    "Keenetic %s %s -> HTTP %s, ok=%s, errors=%s, save_errors=%s; read back: %s",
                    ap_id, action, status, ok, errors, save_errors, readback,
                )
                return ok
        except Exception as ex:
            _LOGGER.error("Error setting %s %s: %s", ap_id, action, str(ex))
            return False

    async def enable_wifi(self, ap_id: str) -> bool:
        """Enable WiFi / mobile interface."""
        return await self._set_interface_up(ap_id, True)

    async def disable_wifi(self, ap_id: str) -> bool:
        """Disable WiFi / mobile interface."""
        return await self._set_interface_up(ap_id, False)

    async def reboot(self) -> bool:
        """Reboot the router ('system reboot').

        Returns True when the router accepted the command. The router may drop the
        connection while it goes down; that is treated as accepted.
        """
        if not await self._ensure_auth():
            _LOGGER.error("Cannot reboot router: not authenticated")
            return False
        try:
            async with self._client() as session:
                async with session.post(
                    f"{self._base_url}/rci/system/reboot",
                    headers={**self._auth_headers(), "Content-Type": "application/json"},
                    json={},
                ) as response:
                    body = (await response.text())[:300]
                    ok = response.status == 200
                    try:
                        parsed = json.loads(body) if body.strip() else {}
                    except ValueError:
                        parsed = {}
                    entries = parsed.get("status", []) if isinstance(parsed, dict) else []
                    if isinstance(entries, dict):
                        entries = [entries]
                    if any(isinstance(e, dict) and e.get("status") == "error" for e in entries):
                        ok = False
                    _LOGGER.warning("Keenetic reboot -> HTTP %s, ok=%s, body=%r", response.status, ok, body)
        except (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError, asyncio.TimeoutError) as ex:
            _LOGGER.warning("Keenetic reboot: connection dropped (%s); assuming the router is restarting",
                            type(ex).__name__)
            ok = True
        except Exception as ex:
            _LOGGER.error("Error rebooting router: %s", str(ex))
            return False
        if ok:
            self._authed = False  # the session dies with the reboot
        return ok

    async def _fetch_mws_wlans(self, session) -> dict | None:
        """Read the Wi-Fi networks (MWS 'wlan' objects, e.g. Home / Guest).

        This is what the router web UI edits: each network has a list of bands
        ("0" = 2.4 GHz, "1" = 5 GHz). Returns None when unavailable.
        """
        try:
            async with session.get(
                f"{self._base_url}/rci/mws/wlan",
                headers=self._auth_headers(),
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("GET /rci/mws/wlan -> HTTP %s", response.status)
                    return None
                data = json.loads(await response.text())
        except Exception as ex:
            _LOGGER.debug("GET /rci/mws/wlan failed: %s", type(ex).__name__)
            return None
        if not isinstance(data, dict):
            return None
        return {k: v for k, v in data.items() if isinstance(v, dict)}

    @staticmethod
    def _find_errors(obj) -> list[str]:
        """Collect messages of every {"status": "error"} entry in an RCI reply."""
        found: list[str] = []
        if isinstance(obj, dict):
            if obj.get("status") == "error":
                found.append(str(obj.get("message", "error")))
            for v in obj.values():
                found.extend(KeeneticAPI._find_errors(v))
        elif isinstance(obj, list):
            for v in obj:
                found.extend(KeeneticAPI._find_errors(v))
        return found

    async def set_mws_band(self, wlan_id: str, band: str, on: bool) -> tuple[bool, str]:
        """Turn one band of a Wi-Fi network on or off, the way the router web UI does.

        Re-reads the network right before writing (no stale data), changes only its band
        list, and saves the configuration. Returns (ok, message).
        """
        if not await self._ensure_auth():
            return False, "not authenticated"
        band = str(band)
        async with self._mws_lock:
            try:
                async with self._client() as session:
                    wlans = await self._fetch_mws_wlans(session)
                    if not wlans or wlan_id not in wlans:
                        return False, f"Wi-Fi network {wlan_id!r} was not found on the router"
                    wlan = wlans[wlan_id]
                    ssid = (wlan.get("ssid") or {}).get("name", wlan_id)
                    current = [str(b) for b in wlan.get("band", [])]
                    wanted = set(current) | {band} if on else set(current) - {band}
                    if not wanted:
                        return False, (
                            f"{ssid} must keep at least one band. "
                            "Turn the whole network off from the router (the 'Active' switch)."
                        )
                    new_bands = sorted(wanted, key=lambda b: (0, int(b)) if b.isdigit() else (1, b))
                    needs_enable = on and wlan.get("enable") is False
                    if new_bands == current and not needs_enable:
                        return True, "already in the requested state"

                    item: dict = {"id": wlan_id, "band": new_bands}
                    if needs_enable:
                        item["enable"] = True
                    payload = [
                        {"mws": {"wlan": [item]}},
                        {"system": {"configuration": {"save": {}}}},
                    ]
                    async with session.post(
                        f"{self._base_url}/rci/",
                        headers={**self._auth_headers(), "Content-Type": "application/json"},
                        json=payload,
                    ) as response:
                        status = response.status
                        text = await response.text()
                    try:
                        parsed = json.loads(text) if text.strip() else []
                    except ValueError:
                        parsed = []
                    results = parsed if isinstance(parsed, list) else [parsed]
                    mws_errors = self._find_errors(results[0]) if results else []
                    save_errors = self._find_errors(results[1]) if len(results) > 1 else []
                    ok = status == 200 and not mws_errors

                    await asyncio.sleep(1.5)
                    after = await self._fetch_mws_wlans(session)
                    after_w = (after or {}).get(wlan_id, {})
                    _LOGGER.warning(
                        "Keenetic Wi-Fi %s band %s %s -> HTTP %s, ok=%s, errors=%s, save_errors=%s; "
                        "read back: band=%s enable=%s",
                        wlan_id, band, "on" if on else "off", status, ok, mws_errors, save_errors,
                        after_w.get("band"), after_w.get("enable"),
                    )
                    if not ok:
                        return False, "router rejected the change: " + (
                            "; ".join(mws_errors) or f"HTTP {status}")
                    return True, "ok"
            except Exception as ex:
                _LOGGER.error("Error changing Wi-Fi %s band %s: %s", wlan_id, band, str(ex))
                return False, f"{type(ex).__name__}: {ex}"
