#!/usr/bin/env python3
"""Runs the website. Logins and accounts live in Supabase (settings in supabase.json).

Start the site:       python3 server.py
Set the homelab passcode (asked when opening the dashboard):  python3 server.py --set-passcode

People log in with email and password or with Google. New accounts only see
the Home page until you switch pages on for them in Users on your dashboard.
The emails listed under "admins" in supabase.json are admins automatically.
"""
import getpass
import hashlib
import hmac
import html
import http.server
import ipaddress
import json
import os
import posixpath
import re
import secrets
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

# Settings you can change
PORT = 8080
MAX_TRIES = 10
LOCK_SECONDS = 2 * 60
SESSION_SECONDS = 12 * 60 * 60  # Longest a normal login lasts (it also ends when the browser closes)
REMEMBER_SECONDS = 30 * 24 * 60 * 60  # How long "Remember me" keeps you logged in
USE_HTTPS = False  # Leave False: visits through Cloudflare (https://opawiks.eu) are detected on their own
JELLYFIN_URL = "http://192.168.1.56:8096"  # Where Jellyfin runs
JELLYFIN_REMOTE = "https://jellyfin.tailea811d.ts.net"  # Jellyfin over Tailscale, for friends away from home
ROMM_URL = "http://192.168.1.57"  # Where this server reaches RomM
ROMM_LINK = "http://romm.home.arpa"  # Where your browser opens RomM
# Helper files that frontends (ES-DE, Cocoon...) put in console folders. RomM lists them, but they aren't games.
NOT_GAMES = {"systeminfo.txt", "systeminfo", "_info.txt", "readme.txt", "metadata.pegasus.txt", "gamelist.xml"}

# Only these can be opened. Everything else (like this file) gives a 404.
PRIVATE_FOLDERS = {"roms", "photos", "movies", "services"}
PUBLIC_FILES = {"main_page.html", "homelab_page.html", "collections_page.html", "about_page.html",
                "style.css", "main.js", "cv.pdf", "favicon.svg"}

# The services shown on the site. Visitors only see the name, kind and
# description. The links and status checks are only sent after logging in.
#   link:  what opens when you click the card
#   check: an address this server can reach to see if the service is up
SERVICES = [
    {"name": "Jellyfin", "kind": "Media", "description": "Movies and anime, streamed to any screen.",
     "link": "http://jellyfin.home.arpa", "check": "http://192.168.1.56:8096/health"},
    {"name": "RomM", "kind": "Games", "description": "Retro game library, playable in the browser.",
     "link": "http://romm.home.arpa", "check": "http://192.168.1.57"},
    {"name": "Vaultwarden", "kind": "Passwords", "description": "My own password manager.",
     "link": "https://opawiks.tailea811d.ts.net", "check": "https://192.168.1.62:8000"},
    {"name": "Actual Budget", "kind": "Finance", "description": "Budgeting and expense tracking.",
     "link": "https://192.168.1.76:5006", "check": "https://192.168.1.76:5006"},
    {"name": "Pi-hole", "kind": "Network", "description": "Blocks ads and names everything at home.",
     "link": "http://pihole.home.arpa/admin", "check": "http://192.168.1.60/admin/"},
    {"name": "Nginx Proxy Manager", "kind": "Network", "description": "Gives each service a proper name.",
     "link": "http://192.168.1.61:81", "check": "http://192.168.1.61:81"},
    {"name": "phpMyAdmin", "kind": "Database", "description": "MariaDB databases for my DAW projects.",
     "link": "http://192.168.1.81/phpMyAdmin", "check": "http://192.168.1.81/phpMyAdmin/"},
    {"name": "Proxmox", "kind": "Server", "description": "Runs every container on this list.",
     "link": "https://192.168.1.2:8006", "check": "https://192.168.1.2:8006"},
]
STATUS_SECONDS = 30  # How long a status check is reused before checking again

# Storage bars on the dashboard come from Proxmox, using a read-only API token
PROXMOX_URL = "https://192.168.1.2:8006"
PROXMOX_NODE = "opawiks"
# Names shown on the dashboard for each Proxmox storage, in this order
STORAGE_NAMES = {
    "local": "System (NVMe)",
    "local-lvm": "Containers (NVMe)",
    "storage": "Backups and games (HDD)",
    "movies": "Movies (HDD)",
    "games": "Spare SSD (870 EVO)",
}

SITE = Path(__file__).resolve().parent
SUPABASE_FILE = SITE / "supabase.json"  # How to reach Supabase, never put on GitHub
SESSIONS_FILE = SITE / "sessions.db"  # Who is logged in on this server, never put on GitHub
PASSCODE_FILE = SITE / "passcode.hash"  # Second passcode for the homelab dashboard
JELLYFIN_KEY_FILE = SITE / "jellyfin.key"  # Jellyfin API key, never put on GitHub
ROMM_TOKEN_FILE = SITE / "romm.token"  # RomM read-only API token, never put on GitHub
COVER_CACHE = SITE / "cover_cache"  # Game covers, saved once so RomM and LaunchBox aren't asked every time
PROXMOX_TOKEN_FILE = SITE / "proxmox.token"  # Proxmox API token, never put on GitHub
NOTES_FILE = SITE / "notes.txt"  # Your dashboard notes
ITERATIONS = 600_000
COOKIE = "session"
LAB_COOKIE = "homelab"  # Proves the passcode was entered during this browser visit
MIN_PASSWORD = 10  # Shortest password a new account may use
ONLINE_SECONDS = 5 * 60  # Someone counts as "online now" if they used the site this recently
PROFILE_SECONDS = 20  # How long a person's access is reused before asking Supabase again
SIGNUPS_PER_HOUR = 5  # New accounts one IP address may create per hour

# Which folder needs which permission. The dashboard (services) is admin only.
FOLDER_ACCESS = {"movies": "can_movies", "roms": "can_roms", "photos": "can_photos"}

# Ready-made roles. They only tick switches: change any switch and the role becomes "custom".
ROLES = {
    "visitor": {"can_movies": False, "can_roms": False, "can_photos": False},
    "friend": {"can_movies": True, "can_roms": False, "can_photos": False},
    "family": {"can_movies": True, "can_roms": True, "can_photos": True},
}
FOLDER_NAMES = {"movies": "Movies", "roms": "ROMs", "photos": "Photos", "services": "the dashboard"}

data_lock = threading.Lock()
signups = {}  # IP address -> times it created an account
unlocked = set()  # (login token, homelab token) pairs that entered the homelab passcode
failures = {}  # IP address -> {"count", "last_try", "locked_until"}


def hash_password(password, salt=None, iterations=ITERATIONS):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return f"{iterations}${salt}${digest}"


def verify_password(password, saved):
    try:
        iterations, salt, _ = saved.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt, int(iterations)), saved)


def check_password(password, hash_file):
    return verify_password(password, hash_file.read_text().strip())




# ---------- Accounts in Supabase ----------

class AccountError(Exception):
    """Something went wrong talking to Supabase. The message is safe to show."""


def supabase_settings():
    if not SUPABASE_FILE.is_file():
        raise AccountError("No supabase.json yet, so the site can't reach Supabase.")
    settings = json.loads(SUPABASE_FILE.read_text())
    settings["url"] = settings["url"].rstrip("/")
    settings["site"] = settings.get("site", "").rstrip("/")
    settings["admins"] = [email.strip().lower() for email in settings.get("admins", [])]
    return settings


def supabase(method, path, body=None, secret=True, prefer=None):
    """One call to Supabase. Gives back the answer as Python data."""
    settings = supabase_settings()
    key = settings["secret_key"] if secret else settings["publishable_key"]
    headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
    if key.startswith("eyJ"):  # Older Supabase keys are also sent this way
        headers["Authorization"] = f"Bearer {key}"
    if prefer:
        headers["Prefer"] = prefer
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(settings["url"] + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            text = response.read().decode()
            return json.loads(text) if text else None
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read().decode())
        except Exception:
            detail = {}
        message = (detail.get("msg") or detail.get("error_description") or detail.get("message")
                   or detail.get("error") or f"Supabase answered {error.code}")
        raise AccountError(str(message)) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AccountError("Can't reach Supabase right now. Try again in a minute.") from error


def clean_profile(row):
    if not row:
        return None
    for key in ("is_admin", "can_movies", "can_roms", "can_photos"):
        row[key] = bool(row.get(key))
    return row


profile_cache = {}  # user id -> (time read, profile)


def get_profile(user_id, fresh=False):
    with data_lock:
        cached = profile_cache.get(user_id)
    if cached and not fresh and time.time() - cached[0] < PROFILE_SECONDS:
        return cached[1]
    rows = supabase("GET", f"/rest/v1/profiles?id=eq.{quote(user_id)}&select=*")
    profile = clean_profile(rows[0]) if rows else None
    with data_lock:
        profile_cache[user_id] = (time.time(), profile)
    return profile


def forget_profile(user_id):
    with data_lock:
        profile_cache.pop(user_id, None)


def profile_for(user, name=""):
    """Makes sure a Supabase login has a row in profiles, and keeps admins as admins."""
    profile = get_profile(user["id"], fresh=True)
    email = (user.get("email") or "").lower()
    admin = email in supabase_settings()["admins"]
    if profile:
        if admin and not profile["is_admin"]:
            update_profile(user["id"], {"is_admin": True, "role": "admin", "can_movies": True,
                                        "can_roms": True, "can_photos": True})
            profile = get_profile(user["id"], fresh=True)
        return profile
    meta = user.get("user_metadata") or {}
    name = (name or meta.get("name") or meta.get("full_name") or email.split("@")[0]).strip()[:100]
    row = {"id": user["id"], "email": email, "name": name, "role": "admin" if admin else "visitor",
           "is_admin": admin, "can_movies": admin, "can_roms": admin, "can_photos": admin}
    supabase("POST", "/rest/v1/profiles", row, prefer="resolution=merge-duplicates,return=representation")
    return get_profile(user["id"], fresh=True)


def update_profile(user_id, changes):
    supabase("PATCH", f"/rest/v1/profiles?id=eq.{quote(user_id)}", changes, prefer="return=minimal")
    forget_profile(user_id)


def password_login(email, password):
    """The Supabase user for this email and password, or None if either is wrong."""
    try:
        answer = supabase("POST", "/auth/v1/token?grant_type=password",
                          {"email": email.strip().lower(), "password": password}, secret=False)
    except AccountError as error:
        if "invalid" in str(error).lower() or "credentials" in str(error).lower():
            return None
        raise
    return answer.get("user")


def can_open(user, folder):
    if not user:
        return False
    if user["is_admin"]:
        return True
    return bool(user.get(FOLDER_ACCESS.get(folder, ""), False))


# ---------- Who is logged in on this server (a small local file) ----------

def sessions_db():
    connection = sqlite3.connect(SESSIONS_FILE, timeout=5)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, "
        "expires REAL NOT NULL, remember INTEGER NOT NULL DEFAULT 0)"
    )
    return connection


def session_user_id(token):
    with sessions_db() as connection:
        row = connection.execute("SELECT user_id FROM sessions WHERE token_hash = ? AND expires > ?",
                                 (token_hash(token), time.time())).fetchone()
    return row[0] if row else None


def end_sessions_of(user_id):
    with sessions_db() as connection:
        connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


last_seen_written = {}  # user id -> when last_seen was last saved


def mark_seen(user_id):
    """Saves when someone last used the site, at most once a minute each."""
    now = time.time()
    with data_lock:
        if now - last_seen_written.get(user_id, 0) < 60:
            return
        last_seen_written[user_id] = now
    try:
        supabase("PATCH", f"/rest/v1/profiles?id=eq.{quote(user_id)}",
                 {"last_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}, prefer="return=minimal")
    except AccountError:
        pass


def pkce_pair():
    """The secret pair Google login uses to prove the answer comes back to us."""
    verifier = secrets.token_urlsafe(48)
    import base64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def signup_allowed(ip):
    with data_lock:
        now = time.time()
        recent = [stamp for stamp in signups.get(ip, []) if now - stamp < 3600]
        signups[ip] = recent
        return len(recent) < SIGNUPS_PER_HOUR


def count_signup(ip):
    with data_lock:
        signups.setdefault(ip, []).append(time.time())


def seconds_locked(ip):
    """How long this IP address must still wait (0 means it can try)."""
    with data_lock:
        record = failures.get(ip)
        if not record:
            return 0
        now = time.time()
        if record["locked_until"] > now:
            return int(record["locked_until"] - now) + 1
        if now - record["last_try"] >= LOCK_SECONDS:
            del failures[ip]
        return 0


def use_try(ip):
    """Counts a try before checking it, so tries sent at the same time all count."""
    with data_lock:
        now = time.time()
        for address, record in list(failures.items()):
            if now - record["last_try"] >= LOCK_SECONDS and record["locked_until"] <= now:
                del failures[address]
        record = failures.setdefault(ip, {"count": 0, "last_try": now, "locked_until": 0})
        if record["locked_until"] > now:
            return False
        record["count"] += 1
        record["last_try"] = now
        if record["count"] >= MAX_TRIES:
            record["count"] = 0
            record["locked_until"] = now + LOCK_SECONDS
        return True


def tries_left(ip):
    with data_lock:
        record = failures.get(ip)
        return MAX_TRIES - record["count"] if record else MAX_TRIES


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login_succeeded(ip, user_id, remember=False):
    """Starts a login and gives back its token."""
    with data_lock:
        failures.pop(ip, None)
    token = secrets.token_urlsafe(32)
    seconds = REMEMBER_SECONDS if remember else SESSION_SECONDS
    with sessions_db() as connection:
        connection.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        connection.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                           (token_hash(token), user_id, time.time() + seconds, int(remember)))
    mark_seen(user_id)
    return token


def format_wait(seconds):
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest:02d} s" if minutes else f"{rest} s"


def clean_path(raw_path):
    """Turns the address into a safe path, or None if it looks wrong."""
    path = unquote(urlsplit(raw_path).path)
    if "\\" in path or "\0" in path:
        return None
    wants_folder = path.endswith("/")
    parts = posixpath.normpath("/" + path).strip("/").split("/")
    parts = [part for part in parts if part]
    if any(part.startswith(".") for part in parts):
        return None
    cleaned = "/" + "/".join(parts)
    return cleaned + "/" if wants_folder and parts else cleaned


def is_private(path):
    return path.strip("/").split("/")[0] in PRIVATE_FOLDERS


def safe_next(value):
    """After login, go back to a private page on this site, or else Home."""
    path = clean_path(value or "")
    return quote(path) if path and is_private(path) else "/"


def needs_passcode(path):
    """The homelab dashboard needs the second passcode too."""
    return path.strip("/").split("/")[0] == "services"


def jellyfin(path):
    """Asks Jellyfin for something. The API key stays here on the server."""
    key = JELLYFIN_KEY_FILE.read_text().strip()
    request = urllib.request.Request(
        JELLYFIN_URL + path,
        headers={"Authorization": f'MediaBrowser Token="{key}"'},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read(), response.headers.get("Content-Type", "")


def romm(path):
    """Asks RomM for something with the read-only token. The token stays here on the server."""
    token = ROMM_TOKEN_FILE.read_text().strip()
    request = urllib.request.Request(ROMM_URL + path, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(), response.headers.get("Content-Type", "")


romm_cache = {"time": 0, "data": None, "covers": {}}
ROMM_SECONDS = 60  # How long the game list is reused before asking RomM again


def romm_library():
    """Every console and game in RomM, in the small shape the ROMs page needs."""
    if romm_cache["data"] and time.time() - romm_cache["time"] < ROMM_SECONDS:
        return romm_cache["data"]
    platforms = json.loads(romm("/api/platforms")[0])
    games, covers, offset = [], {}, 0
    while True:
        page = json.loads(romm(f"/api/roms?limit=500&offset={offset}")[0])
        items = page.get("items", []) if isinstance(page, dict) else page
        for rom in items:
            file_name = (rom.get("fs_name") or "").lower()
            if file_name in NOT_GAMES or (rom.get("name") or "").lower() in NOT_GAMES or file_name.endswith(".txt"):
                continue
            covers[rom["id"]] = [rom.get("path_cover_small"), rom.get("path_cover_large"), rom.get("url_cover")]
            games.append({
                "id": rom["id"],
                "name": rom.get("name") or rom.get("fs_name_no_ext") or rom.get("fs_name", ""),
                "console": rom.get("platform_id"),
                "size": rom.get("fs_size_bytes") or 0,
                "regions": rom.get("regions") or [],
                "cover": any(covers[rom["id"]]),
            })
        offset += len(items)
        if not items or not isinstance(page, dict) or offset >= page.get("total", 0):
            break
    counts = {}
    for game in games:
        counts[game["console"]] = counts.get(game["console"], 0) + 1
    consoles = sorted(
        ({"id": p["id"], "name": p.get("custom_name") or p.get("display_name") or p.get("name", ""),
          "count": counts[p["id"]]} for p in platforms if counts.get(p["id"])),
        key=lambda console: console["name"].lower(),
    )
    games.sort(key=lambda game: game["name"].lower())
    data = {"romm": ROMM_LINK, "consoles": consoles, "games": games}
    romm_cache.update(time=time.time(), data=data, covers=covers)
    return data


def image_type(data):
    """Works out what kind of picture some bytes are, so only real images are sent on."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def game_cover(rom_id):
    """A game's cover: from the cache, from RomM, or from the LaunchBox address RomM gave."""
    cached = COVER_CACHE / f"{rom_id}.img"
    if cached.is_file():
        data = cached.read_bytes()
        return data, image_type(data)
    if rom_id not in romm_cache["covers"]:
        romm_library()
    small, large, url = romm_cache["covers"].get(rom_id, [None, None, None])
    for path in (small, large):
        if not path:
            continue
        path = path.split("?")[0]
        for full in ([path] if path.startswith("/") else ["/assets/romm/resources/" + path, "/" + path]):
            try:
                data, _ = romm(full)
            except Exception:
                continue
            if image_type(data):
                break
        else:
            continue
        break
    else:
        data = None
        if url and url.startswith("https://"):
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Opawiks"}), timeout=15) as response:
                data = response.read(5_000_000)
    if not data or not image_type(data):
        return None, None
    COVER_CACHE.mkdir(exist_ok=True)
    cached.write_bytes(data)
    return data, image_type(data)


# Most homelab services use their own certificate, so the check accepts it.
NO_VERIFY = ssl.create_default_context()
NO_VERIFY.check_hostname = False
NO_VERIFY.verify_mode = ssl.CERT_NONE
status_cache = {"time": 0, "data": None}


def is_up(url):
    """True if the service answers at all, even with a login page or an error code."""
    try:
        urllib.request.urlopen(url, timeout=3, context=NO_VERIFY).close()
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def service_status():
    """Checks every service at the same time, and reuses the answer for a short while."""
    with data_lock:
        if status_cache["data"] and time.time() - status_cache["time"] < STATUS_SECONDS:
            return status_cache["data"]
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
        results = list(pool.map(lambda service: is_up(service["check"]), SERVICES))
    extra = {}
    try:
        data, _ = jellyfin("/Items?IncludeItemTypes=Movie&Recursive=true&Limit=0")
        count = json.loads(data).get("TotalRecordCount", 0)
        extra["Jellyfin"] = f"{count} {'movie' if count == 1 else 'movies'}"
    except Exception:
        pass
    data = [
        {
            "name": service["name"],
            "kind": service["kind"],
            "description": service["description"],
            "link": service["link"],
            "up": up,
            "extra": extra.get(service["name"], ""),
        }
        for service, up in zip(SERVICES, results)
    ]
    with data_lock:
        status_cache.update(time=time.time(), data=data)
    return data


def storage_report():
    """How full each drive is, asked from Proxmox."""
    if not PROXMOX_TOKEN_FILE.is_file():
        return {"error": "Add a Proxmox API token (proxmox.token) to see your drives here."}
    token = PROXMOX_TOKEN_FILE.read_text().strip()
    request = urllib.request.Request(
        f"{PROXMOX_URL}/api2/json/nodes/{PROXMOX_NODE}/storage",
        headers={"Authorization": f"PVEAPIToken={token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5, context=NO_VERIFY) as response:
            found = {item["storage"]: item for item in json.loads(response.read())["data"]}
    except Exception:
        return {"error": "Couldn't reach Proxmox. Check the token and that the server is on."}
    drives = [
        {"name": label, "used": found[key].get("used", 0), "total": found[key].get("total", 0)}
        for key, label in STORAGE_NAMES.items()
        if key in found and found[key].get("active") and found[key].get("total")
    ]
    return {"drives": drives}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if self.private_response:
            self.send_header("Cache-Control", "no-store")
        if self.clear_cookie:
            self.send_header("Set-Cookie", self.cookie_text("", 0))
        super().end_headers()

    private_response = False
    clear_cookie = False

    def list_directory(self, path):
        self.send_error(404)  # Never show a folder's raw file list.

    def through_cloudflare(self):
        """True when the visit came in through the Cloudflare Tunnel (cloudflared runs on
        this same container, so it connects from 127.0.0.1 and adds CF-Connecting-IP)."""
        return self.client_address[0] in ("127.0.0.1", "::1") and bool(self.headers.get("CF-Connecting-IP"))

    def client_ip(self):
        # Through the tunnel every visitor arrives from 127.0.0.1, so use the real address
        # Cloudflare passes along. Otherwise one person's wrong passwords would lock out everyone.
        if self.through_cloudflare():
            return self.headers.get("CF-Connecting-IP").strip()
        return self.client_address[0]

    def is_https(self):
        return USE_HTTPS or (self.through_cloudflare() and self.headers.get("X-Forwarded-Proto", "") == "https")

    def at_home(self):
        """True for visitors on the home network or Tailscale, who can reach Jellyfin.
        Anyone coming in through Cloudflare (the public domain) counts as away."""
        if self.headers.get("CF-Connecting-IP"):
            return False
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        return ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")

    def read_cookie(self, name):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return cookie[name].value if name in cookie else None

    def session_token(self):
        return self.read_cookie(COOKIE)

    def current_user(self):
        """The logged-in account, read fresh so access changes apply straight away."""
        if hasattr(self, "_user"):
            return self._user
        token = self.session_token()
        user = None
        if token:
            try:
                user_id = session_user_id(token)
                user = get_profile(user_id) if user_id else None
                if user:
                    mark_seen(user_id)
            except AccountError as error:
                self.log_message("%s", error)
        self._user = user
        return user

    def logged_in(self):
        return self.current_user() is not None

    def end_session(self):
        """Logs this visitor out, so coming back asks for the password again."""
        token = self.session_token()
        if token:
            with sessions_db() as connection:
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))
            with data_lock:
                for pair in [pair for pair in unlocked if pair[0] == token]:
                    unlocked.discard(pair)
        self._user = None
        self.clear_cookie = bool(token)

    def homelab_unlocked(self):
        # The homelab cookie has no Max-Age, so closing the browser forgets it
        # and the passcode is asked again, even with "Remember me".
        pair = (self.session_token(), self.read_cookie(LAB_COOKIE))
        with data_lock:
            return all(pair) and pair in unlocked

    def redirect(self, location, cookies=()):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for cookie in [cookies] if isinstance(cookies, str) else cookies:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def cookie_text(self, value, max_age=None, name=COOKIE):
        # With no Max-Age, the browser forgets the cookie when it closes.
        age = "" if max_age is None else f"; Max-Age={max_age}"
        secure = "; Secure" if self.is_https() else ""
        return f"{name}={value}; Path=/{age}; HttpOnly; SameSite=Lax{secure}"

    def send_bytes(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_movies(self, path):
        """Movies come from Jellyfin. Returns the page to show, or None if already answered."""
        if path in ("/movies", "/movies/"):
            return "/movies_page.html"
        try:
            if path == "/movies/api":
                # One tab per Jellyfin library (Movies, Anime...), each with its films and series.
                data, _ = jellyfin("/Library/VirtualFolders")
                libraries = []
                for folder in json.loads(data):
                    if folder.get("CollectionType") not in (None, "movies", "tvshows", "mixed"):
                        continue  # Skip music, books and the like
                    items, _ = jellyfin(
                        f"/Items?ParentId={folder['ItemId']}&IncludeItemTypes=Movie,Series&Recursive=true"
                        "&SortBy=SortName&Fields=ProductionYear"
                    )
                    libraries.append({
                        "name": folder.get("Name", "Library"),
                        "items": [
                            {
                                "id": item["Id"],
                                "name": item.get("Name", ""),
                                "year": item.get("ProductionYear"),
                                "series": item.get("Type") == "Series",
                                "server": item.get("ServerId", ""),
                            }
                            for item in json.loads(items).get("Items", [])
                        ],
                    })
                body = json.dumps({"jellyfin": JELLYFIN_URL, "remote": JELLYFIN_REMOTE,
                                   "libraries": libraries, "atHome": self.at_home()}).encode()
                self.send_bytes(body, "application/json")
                return None
            match = re.fullmatch(r"/movies/poster/([0-9a-f]{32})", path)
            if match:
                data, content_type = jellyfin(f"/Items/{match.group(1)}/Images/Primary?maxHeight=450")
                if not content_type.startswith("image/"):
                    self.send_error(502)
                    return None
                self.send_bytes(data, content_type)
                return None
        except Exception:
            self.send_error(502, "Couldn't reach Jellyfin")
            return None
        self.send_error(404)
        return None

    def handle_roms(self, path):
        """The ROMs page reads RomM. Returns the page to show, or None if already answered."""
        if path in ("/roms", "/roms/"):
            return "/roms_page.html"
        try:
            if path == "/roms/api":
                self.send_bytes(json.dumps(romm_library()).encode(), "application/json")
                return None
            match = re.fullmatch(r"/roms/cover/(\d{1,9})", path)
            if match:
                data, content_type = game_cover(int(match.group(1)))
                if not data:
                    self.send_error(404)
                    return None
                self.send_bytes(data, content_type)
                return None
        except FileNotFoundError:
            self.send_error(503, "No RomM token yet")
            return None
        except Exception:
            self.send_error(502, "Couldn't reach RomM")
            return None
        return path  # Anything else in roms/ is a file on this server

    def handle_services(self, path):
        """The services dashboard. Returns the page to show, or None if already answered."""
        if path in ("/services", "/services/"):
            return "/services_page.html"
        if path == "/services/api":
            self.send_bytes(json.dumps(service_status()).encode(), "application/json")
            return None
        if path == "/services/storage":
            self.send_bytes(json.dumps(storage_report()).encode(), "application/json")
            return None
        if path == "/services/users":
            try:
                users = [clean_profile(row) for row in supabase("GET", "/rest/v1/profiles?select=*&order=created_at.desc")]
            except AccountError as error:
                self.send_bytes(json.dumps({"error": str(error)}).encode(), "application/json")
                return None
            me = self.current_user()["id"]
            now = time.time()
            for user in users:
                seen = user.get("last_seen")
                seen_at = time.mktime(time.strptime(seen[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone if seen else 0
                user["online"] = bool(seen) and now - seen_at < ONLINE_SECONDS
                user["created_at"] = (user.get("created_at") or "")[:16].replace("T", " ")
                user["last_seen"] = seen[:16].replace("T", " ") if seen else None
                user["me"] = user["id"] == me
            users.sort(key=lambda u: (not u["is_admin"], not u["online"]))
            self.send_bytes(json.dumps({"users": users, "roles": list(ROLES)}).encode(), "application/json")
            return None
        if path == "/services/notes":
            text = NOTES_FILE.read_text(encoding="utf-8") if NOTES_FILE.is_file() else ""
            self.send_bytes(json.dumps({"text": text}).encode(), "application/json")
            return None
        self.send_error(404)
        return None

    def send_form(self, kind="login", status=200, message="", next_path="/", values=None):
        """The login, register and passcode pages share one template."""
        values = values or {}
        wait = seconds_locked(self.client_ip()) if kind != "register" else 0
        if wait:
            status = 429
            message = f"Too many tries. Try again in {format_wait(wait)}."
        blocked = bool(wait)
        if kind == "passcode" and not PASSCODE_FILE.is_file():
            blocked = True
            message = "No passcode set yet. Run: python3 server.py --set-passcode"

        def field(name, label, kind_, autocomplete, focus=False, extra=""):
            value = html.escape(values.get(name, ""), quote=True)
            value_attr = f' value="{value}"' if value and kind_ != "password" else ""
            return (
                f'<label for="{name}">{label}</label>'
                f'<input id="{name}" name="{name}" type="{kind_}" autocomplete="{autocomplete}"'
                f'{value_attr} required{" autofocus" if focus else ""}{" disabled" if blocked else ""} {extra}>'
            )

        next_query = "" if next_path == "/" else "?next=" + quote(next_path, safe="")
        if kind == "register":
            tag, title, button, action = "New here", "Create an account", "Create account", "/register"
            fields = (
                field("name", "Your name", "text", "name", focus=True, extra='maxlength="100"')
                + field("email", "Email", "email", "email", extra='maxlength="255"')
                + field("password", f"Password (at least {MIN_PASSWORD} characters)", "password",
                        "new-password", extra=f'minlength="{MIN_PASSWORD}"')
                + field("repeat", "Repeat the password", "password", "new-password")
            )
            switch = f'Already have an account? <a href="/login{next_query}">Log in</a>'
        elif kind == "passcode":
            tag, title, button, action = "Homelab", "Enter your homelab passcode", "Open dashboard", "/passcode"
            fields = field("password", "Passcode", "password", "current-password", focus=True)
            switch = '<a href="/">Not now, go back home</a>'
        else:
            tag, title, button, action = "Private area", "Log in", "Log in", "/login"
            fields = (
                field("email", "Email", "email", "username", focus=not values.get("email"))
                + field("password", "Password", "password", "current-password", focus=bool(values.get("email")))
                + '<label class="remember"><input type="checkbox" name="remember"'
                + (" checked" if values.get("remember") else "")
                + (" disabled" if blocked else "")
                + '><span>Remember me</span></label>'
            )
            switch = f'No account yet? <a href="/register{next_query}">Create one</a>'

        google = ""
        if kind in ("login", "register") and not blocked:
            try:
                show = supabase_settings().get("google", True)
            except AccountError:
                show = False
            if show:
                google = (
                    f'<a class="google-button" href="/auth/google{next_query}">'
                    '<svg viewBox="0 0 24 24" aria-hidden="true">'
                    '<path fill="#4285F4" d="M22.6 12.2c0-.8-.1-1.5-.2-2.2H12v4.2h5.9a5 5 0 0 1-2.2 3.3v2.7h3.6c2.1-1.9 3.3-4.8 3.3-8z"/>'
                    '<path fill="#34A853" d="M12 23c3 0 5.5-1 7.3-2.7l-3.6-2.7c-1 .7-2.2 1.1-3.7 1.1-2.9 0-5.3-1.9-6.2-4.5H2.1v2.8A11 11 0 0 0 12 23z"/>'
                    '<path fill="#FBBC05" d="M5.8 14.2a6.6 6.6 0 0 1 0-4.3V7.1H2.1a11 11 0 0 0 0 9.9z"/>'
                    '<path fill="#EA4335" d="M12 5.4c1.6 0 3.1.6 4.2 1.7l3.2-3.2A11 11 0 0 0 2.1 7.1l3.7 2.8C6.7 7.3 9.1 5.4 12 5.4z"/>'
                    '</svg>Continue with Google</a><div class="or-line"><span>or with email</span></div>'
                )

        texts = {
            "{{tag}}": tag,
            "{{title}}": title,
            "{{action}}": action,
            "{{button}}": button,
            "{{fields}}": fields,
            "{{switch}}": switch,
            "{{google}}": google,
            "{{message}}": html.escape(message),
            "{{next}}": html.escape(next_path, quote=True),
            "{{disabled}}": "disabled" if blocked else "",
            "{{refresh}}": f'<meta http-equiv="refresh" content="{wait}">' if wait else "",
        }
        page = (SITE / "login.html").read_text(encoding="utf-8")
        for key, value in texts.items():
            page = page.replace(key, value)
        self.send_page(page, status, {"Retry-After": str(wait)} if wait else None)

    def send_page(self, page, status=200, headers=None):
        body = page.encode()
        self.private_response = True
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_no_access(self, folder):
        """Logged in, but not allowed in this part yet."""
        page = (SITE / "notice.html").read_text(encoding="utf-8")
        texts = {
            "{{title}}": f"No access to {FOLDER_NAMES.get(folder, 'this page')}",
            "{{message}}": html.escape(f"You don't have access to {FOLDER_NAMES.get(folder, 'this page')}."),
        }
        for key, value in texts.items():
            page = page.replace(key, value)
        self.send_page(page, 403)

    def handle_read(self):
        path = clean_path(self.path)
        if path is None:
            self.send_error(404)
            return False
        if path == "/login":
            query = parse_qs(urlsplit(self.path).query).get("next", [""])[0]
            # Reaching this page while logged in means the visitor went back, so log out.
            if self.command == "GET":
                self.end_session()
            self.send_form("login", next_path=safe_next(query))
            return False
        if path == "/auth/google":
            self.private_response = True
            self.start_google()
            return False
        if path == "/auth/callback":
            self.private_response = True
            self.finish_google()
            return False
        if path == "/register":
            query = parse_qs(urlsplit(self.path).query).get("next", [""])[0]
            if self.command == "GET":
                self.end_session()
            self.send_form("register", next_path=safe_next(query))
            return False
        if path == "/passcode":
            user = self.current_user()
            if not user:
                self.redirect("/login")
                return False
            if not user["is_admin"]:
                self.send_no_access("services")
                return False
            query = parse_qs(urlsplit(self.path).query).get("next", [""])[0]
            self.send_form("passcode", next_path=safe_next(query))
            return False
        # If Supabase sends Google logins back to the Site URL instead of /auth/callback,
        # the code arrives on Home. Finish the login here too.
        if path in ("/", "") and self.read_cookie("pkce") and (
                "code=" in urlsplit(self.path).query or "error=" in urlsplit(self.path).query):
            self.private_response = True
            self.finish_google()
            return False
        # The public pages. Each menu item has its own page.
        pages = {"/": "main_page.html", "/homelab": "homelab_page.html",
                 "/collections": "collections_page.html", "/about": "about_page.html"}
        page_file = pages.get(path.rstrip("/") or "/")
        if page_file:
            path = "/" + page_file
        if path.lstrip("/") in pages.values():
            # Going back to the main page keeps you logged in. no-store makes the
            # browser always ask again, so the menu shows the right button.
            self.private_response = True
        if is_private(path):
            user = self.current_user()
            folder = path.strip("/").split("/")[0]
            if not user:
                self.redirect("/login?next=" + quote(path, safe=""))
                return False
            if not can_open(user, folder):
                if path.rstrip("/") == "/" + folder:
                    self.send_no_access(folder)
                else:
                    self.send_error(403)
                return False
            if needs_passcode(path) and not self.homelab_unlocked():
                if path.rstrip("/") == "/services":
                    self.redirect("/passcode?next=" + quote(path, safe=""))
                else:
                    self.send_error(403)
                return False
            self.private_response = True
            if folder == "movies":
                path = self.handle_movies(path)
            elif folder == "roms":
                path = self.handle_roms(path)
            elif folder == "services":
                path = self.handle_services(path)
            if path is None:
                return False
        elif path == "/session.json":
            # Lets the main page show "Dashboard" instead of "Log in" when logged in.
            self.private_response = True
            user = self.current_user()
            info = {"loggedIn": bool(user)}
            if user:
                info.update(
                    name=user["name"],
                    admin=bool(user["is_admin"]),
                    access={folder: can_open(user, folder) for folder in FOLDER_ACCESS},
                )
            self.send_bytes(json.dumps(info).encode(), "application/json")
            return False
        elif path == "/services.json":
            # Public list for the main page: names only, no links or addresses.
            public = [{key: service[key] for key in ("name", "kind", "description")} for service in SERVICES]
            self.send_bytes(json.dumps(public).encode(), "application/json")
            return False
        elif path.lstrip("/") not in PUBLIC_FILES:
            self.send_error(404)
            return False
        self.path = quote(path)
        return True

    def do_GET(self):
        if self.handle_read():
            super().do_GET()

    def do_HEAD(self):
        if self.handle_read():
            super().do_HEAD()

    def do_POST(self):
        path = clean_path(self.path)
        if path == "/logout":
            self.end_session()
            self.redirect("/login")
        elif path == "/login":
            self.handle_login()
        elif path == "/register":
            self.handle_register()
        elif path == "/passcode":
            self.handle_passcode()
        elif path == "/services/notes":
            self.save_notes()
        elif path == "/services/users":
            self.change_user()
        else:
            self.send_error(404)

    def save_notes(self):
        """Saves the notes from the dashboard. Only works while logged in."""
        self.private_response = True
        if not self.is_admin_unlocked():
            self.send_error(401)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= 200_000:
            self.send_error(400)
            return
        try:
            text = json.loads(self.rfile.read(length).decode("utf-8"))["text"]
        except Exception:
            self.send_error(400)
            return
        if not isinstance(text, str):
            self.send_error(400)
            return
        NOTES_FILE.write_text(text, encoding="utf-8")
        self.send_response(204)
        self.end_headers()

    def read_form(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= 4096:
            self.send_error(400)
            return None
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
        return {key: value[0] for key, value in form.items()}

    def landing(self, form):
        # Logging in never opens the dashboard straight away. Its passcode is
        # only asked when you click into it.
        next_path = safe_next(form.get("next", ""))
        return "/" if needs_passcode(next_path) else next_path

    def handle_login(self):
        form = self.read_form()
        if form is None:
            return
        email = form.get("email", "").strip()
        password = form.get("password", "")
        next_path = self.landing(form)
        ip = self.client_ip()

        if not use_try(ip):
            self.send_form("login", next_path=next_path, values={"email": email})
            return
        remember = form.get("remember") == "on"
        values = {"email": email, "remember": remember}
        try:
            user = password_login(email, password) if email and password else None
            if user:
                profile_for(user)
                token = login_succeeded(ip, user["id"], remember)
        except AccountError as error:
            self.log_message("%s", error)
            self.send_form("login", 503, "Can't reach the account service right now. Try again in a minute.",
                           next_path, values)
            return
        if user:
            self.redirect(next_path, self.cookie_text(token, REMEMBER_SECONDS if remember else None))
        else:
            left = tries_left(ip)
            self.send_form("login", 401, f"Wrong email or password. {left} {'try' if left == 1 else 'tries'} left.",
                           next_path, values)

    def start_google(self):
        """Sends the visitor to Google (through Supabase) to log in."""
        query = parse_qs(urlsplit(self.path).query)
        next_path = safe_next(query.get("next", [""])[0])
        if needs_passcode(next_path):
            next_path = "/"
        try:
            settings = supabase_settings()
        except AccountError as error:
            self.send_form("login", 503, str(error))
            return
        verifier, challenge = pkce_pair()
        # Come back to the same address the visitor is using (IP or home.arpa name)
        host = self.headers.get("Host", "")
        site = f"{'https' if self.is_https() else 'http'}://{host}" if host else settings["site"]
        # A plain address with no ?extras, so it always matches Supabase's Redirect URLs list.
        # Where to go afterwards waits in a cookie instead.
        back = f"{site}/auth/callback"
        target = f"{settings['url']}/auth/v1/authorize?" + urlencode({
            "provider": "google", "redirect_to": back,
            "code_challenge": challenge, "code_challenge_method": "s256",
            # Always show Google's account chooser, so you can switch between accounts
            "prompt": "select_account",
        })
        # The verifier waits in a short-lived cookie until Google sends the visitor back
        self.redirect(target, [self.cookie_text(verifier, 600, name="pkce"),
                               self.cookie_text(quote(next_path, safe=""), 600, name="pkce_next")])

    def finish_google(self):
        """Google (through Supabase) sends the visitor back here after logging in."""
        query = parse_qs(urlsplit(self.path).query)
        code = query.get("code", [""])[0]
        next_path = safe_next(unquote(self.read_cookie("pkce_next") or ""))
        if needs_passcode(next_path):
            next_path = "/"
        verifier = self.read_cookie("pkce")
        clear = [self.cookie_text("", 0, name="pkce"), self.cookie_text("", 0, name="pkce_next")]
        if query.get("error") or not code or not verifier:
            reason = query.get("error_description", ["Google login was cancelled or took too long."])[0]
            self.send_form("login", 400, f"{reason} Try again.")
            return
        try:
            answer = supabase("POST", "/auth/v1/token?grant_type=pkce",
                              {"auth_code": code, "code_verifier": verifier}, secret=False)
            user = answer["user"]
            profile_for(user)
            token = login_succeeded(self.client_ip(), user["id"], remember=True)
        except (AccountError, KeyError, TypeError) as error:
            self.log_message("Google login failed: %s", error)
            self.send_form("login", 400, "Google login didn't work. Try again, or use your email and password.")
            return
        # Google logins are remembered for 30 days, like ticking "Remember me"
        self.redirect(next_path, [self.cookie_text(token, REMEMBER_SECONDS), *clear])

    def handle_register(self):
        form = self.read_form()
        if form is None:
            return
        name = " ".join(form.get("name", "").split())
        email = form.get("email", "").strip().lower()
        password = form.get("password", "")
        repeat = form.get("repeat", "")
        next_path = self.landing(form)
        values = {"name": name, "email": email}
        ip = self.client_ip()

        problem = ""
        if not name or len(name) > 100 or any(ord(char) < 32 for char in name):
            problem = "Add your name (up to 100 characters)."
        elif len(email) > 255 or not EMAIL_PATTERN.fullmatch(email):
            problem = "That email doesn't look right. Check it and try again."
        elif len(password) < MIN_PASSWORD:
            problem = f"Use a password with at least {MIN_PASSWORD} characters."
        elif len(password) > 200:
            problem = "That password is too long. Use 200 characters or fewer."
        elif password != repeat:
            problem = "The two passwords don't match. Type them again."
        elif not signup_allowed(ip):
            problem = "Too many new accounts from here. Try again in an hour."
        if problem:
            self.send_form("register", 400, problem, next_path, values)
            return

        try:
            answer = supabase("POST", "/auth/v1/signup",
                              {"email": email, "password": password, "data": {"name": name}}, secret=False)
            user = answer.get("user") or (answer if answer.get("id") else None)
            if not user or not user.get("id"):
                raise AccountError("Supabase didn't create the account.")
            if not answer.get("access_token"):
                # The account exists but Supabase wants the email confirmed first
                count_signup(ip)
                self.send_form("login", 200, "Account created. Check your email to confirm it, then log in.",
                               next_path, {"email": email})
                return
            profile_for(user, name)
            token = login_succeeded(ip, user["id"])
        except AccountError as error:
            message = str(error)
            if "already" in message.lower() or "registered" in message.lower():
                message = "There's already an account with that email. Log in instead."
            elif "password" in message.lower():
                message = f"Supabase didn't accept that password: {message}"
            else:
                self.log_message("Sign-up failed: %s", message)
                message = "Can't create the account right now. Try again in a minute."
            self.send_form("register", 400, message, next_path, values)
            return
        count_signup(ip)
        # New accounts land on Home. Anything else waits until Frances opens it.
        self.redirect("/", self.cookie_text(token))

    def is_admin_unlocked(self):
        user = self.current_user()
        return bool(user and user["is_admin"] and self.homelab_unlocked())

    def change_user(self):
        """The Users section: change someone's pages, name or password, create or delete accounts."""
        self.private_response = True
        if not self.is_admin_unlocked():
            self.send_error(401)
            return
        # A JSON body can't be sent from another site without the browser asking first.
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            change = json.loads(self.rfile.read(length).decode("utf-8")) if 0 < length <= 4096 else None
            action = change["action"]
        except Exception:
            self.send_error(400)
            return

        def answer(status, message=""):
            self.send_response(status)
            body = json.dumps({"ok": status < 300, "message": message}).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def pages_from(change, current=None):
            """The switches to save, plus the role name that matches them."""
            role = change.get("role")
            if role in ROLES and not any(flag in change for flag in FOLDER_ACCESS.values()):
                flags = dict(ROLES[role])
            else:
                flags = {flag: bool(change.get(flag, (current or {}).get(flag, False))) for flag in FOLDER_ACCESS.values()}
            role = next((name for name, preset in ROLES.items() if preset == flags), "custom")
            return dict(flags, role=role)

        try:
            if action == "create":
                email = str(change.get("email", "")).strip().lower()
                name = " ".join(str(change.get("name", "")).split())[:100]
                password = str(change.get("password", ""))
                if not EMAIL_PATTERN.fullmatch(email):
                    return answer(400, "That email doesn't look right.")
                if not name:
                    return answer(400, "Add the person's name.")
                if len(password) < MIN_PASSWORD:
                    return answer(400, f"Use a password with at least {MIN_PASSWORD} characters.")
                user = supabase("POST", "/auth/v1/admin/users", {
                    "email": email, "password": password, "email_confirm": True, "user_metadata": {"name": name},
                })
                profile = profile_for(user, name)
                if not profile["is_admin"]:
                    update_profile(user["id"], pages_from(change))
                return answer(201, f"Created an account for {name}.")

            user_id = str(change.get("id", ""))
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", user_id):
                return answer(400, "Unknown person.")
            if user_id == self.current_user()["id"]:
                return answer(400, "You can't change your own account here.")
            target = get_profile(user_id, fresh=True)
            if not target:
                return answer(404, "That account doesn't exist any more.")
            if target["is_admin"]:
                return answer(400, "Admins are set in supabase.json, not here.")

            if action == "update":
                changes = pages_from(change, target)
                if "name" in change:
                    name = " ".join(str(change["name"]).split())[:100]
                    if not name:
                        return answer(400, "The name can't be empty.")
                    changes["name"] = name
                update_profile(user_id, changes)
                return answer(200, "Saved.")
            if action == "password":
                password = str(change.get("password", ""))
                if len(password) < MIN_PASSWORD:
                    return answer(400, f"Use a password with at least {MIN_PASSWORD} characters.")
                supabase("PUT", f"/auth/v1/admin/users/{user_id}", {"password": password})
                end_sessions_of(user_id)
                return answer(200, "Password changed. They've been logged out everywhere.")
            if action == "delete":
                # Deleting the login also deletes their profile row in Supabase
                supabase("DELETE", f"/auth/v1/admin/users/{user_id}")
                end_sessions_of(user_id)
                forget_profile(user_id)
                return answer(200, f"Deleted {target['name']}'s account.")
            return answer(400, "Unknown action.")
        except AccountError as error:
            self.log_message("Users change failed: %s", error)
            return answer(502, f"Supabase said: {error}")

    def handle_passcode(self):
        """The second check before the homelab dashboard. Only for the admin."""
        user = self.current_user()
        if not user:
            self.redirect("/login")
            return
        if not user["is_admin"]:
            self.send_no_access("services")
            return
        form = self.read_form()
        if form is None:
            return
        passcode = form.get("password", "")
        next_path = safe_next(form.get("next", ""))
        if not needs_passcode(next_path):
            next_path = "/services/"
        ip = self.client_ip()

        if not PASSCODE_FILE.is_file() or not use_try(ip):
            self.send_form("passcode", next_path=next_path)
        elif passcode and check_password(passcode, PASSCODE_FILE):
            lab_token = secrets.token_urlsafe(24)
            with data_lock:
                failures.pop(ip, None)
                unlocked.add((self.session_token(), lab_token))
            self.redirect(next_path, self.cookie_text(lab_token, name=LAB_COOKIE))
        else:
            left = tries_left(ip)
            self.send_form("passcode", 401, f"Wrong passcode. {left} {'try' if left == 1 else 'tries'} left.", next_path)


def set_passcode():
    passcode = getpass.getpass("New homelab passcode: ")
    if not passcode or passcode != getpass.getpass("Repeat it: "):
        sys.exit("The passcodes don't match, so nothing changed.")
    PASSCODE_FILE.write_text(hash_password(passcode) + "\n")
    os.chmod(PASSCODE_FILE, 0o600)
    print("Homelab passcode set.")


def main():
    try:
        settings = supabase_settings()
        if not settings["admins"]:
            sys.exit('Add your email to "admins" in supabase.json, so you are the admin.')
        supabase("GET", "/rest/v1/profiles?select=id&limit=1")
    except AccountError as error:
        sys.exit(f"{error} Check supabase.json and that the profiles table exists.")
    except (KeyError, ValueError) as error:
        sys.exit(f"supabase.json is missing something: {error}")
    sessions_db().close()
    server = http.server.ThreadingHTTPServer(("", PORT), Handler)
    print(f"Site running at http://localhost:{PORT} (press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if "--set-passcode" in sys.argv:
        set_passcode()
    else:
        main()
