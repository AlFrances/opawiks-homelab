#!/usr/bin/env python3
"""Runs the website. Accounts are kept in MariaDB (settings in db.json).

Start the site:       python3 server.py
Create or update your admin account:  python3 server.py --set-password
Set the homelab passcode (asked when opening the dashboard):  python3 server.py --set-passcode

New people can create an account on /register. They only see the Home page
until you tick what they may open in the People panel on your dashboard.
"""
import getpass
import hashlib
import hmac
import html
import http.server
import json
import os
import posixpath
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None

# Settings you can change
PORT = 8080
MAX_TRIES = 10
LOCK_SECONDS = 2 * 60
SESSION_SECONDS = 12 * 60 * 60  # Longest a normal login lasts (it also ends when the browser closes)
REMEMBER_SECONDS = 30 * 24 * 60 * 60  # How long "Remember me" keeps you logged in
USE_HTTPS = False  # Set to True once the site runs on https://
JELLYFIN_URL = "http://192.168.1.56:8096"  # Where Jellyfin runs

# Only these can be opened. Everything else (like this file) gives a 404.
PRIVATE_FOLDERS = {"roms", "photos", "movies", "services"}
PUBLIC_FILES = {"main_page.html", "homelab_page.html", "collections_page.html", "about_page.html",
                "style.css", "main.js", "cv.pdf"}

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
HASH_FILE = SITE / "password.hash"  # Old single login, moved into the database on first start
EMAIL_FILE = SITE / "login.email"  # Old single login email, moved into the database on first start
DB_FILE = SITE / "db.json"  # How to reach MariaDB, never put on GitHub
PASSCODE_FILE = SITE / "passcode.hash"  # Second passcode for the homelab dashboard
JELLYFIN_KEY_FILE = SITE / "jellyfin.key"  # Jellyfin API key, never put on GitHub
PROXMOX_TOKEN_FILE = SITE / "proxmox.token"  # Proxmox API token, never put on GitHub
NOTES_FILE = SITE / "notes.txt"  # Your dashboard notes
ITERATIONS = 600_000
COOKIE = "session"
LAB_COOKIE = "homelab"  # Proves the passcode was entered during this browser visit
MIN_PASSWORD = 10  # Shortest password a new account may use
MAX_USERS = 200  # Stops anyone filling the database with fake accounts
SIGNUPS_PER_HOUR = 5  # New accounts one IP address may create per hour

# Which folder needs which permission. The dashboard (services) is admin only.
FOLDER_ACCESS = {"movies": "can_movies", "roms": "can_roms", "photos": "can_photos"}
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


def check_password(password, hash_file=HASH_FILE):
    return verify_password(password, hash_file.read_text().strip())


# A made-up hash, so a wrong email takes as long to check as a wrong password
DUMMY_HASH = hash_password(secrets.token_hex(8))


# ---------- Accounts in MariaDB ----------

class DatabaseError(Exception):
    pass


def db_settings():
    if pymysql is None:
        raise DatabaseError("pymysql isn't installed. Run: apt install -y python3-pymysql")
    if not DB_FILE.is_file():
        raise DatabaseError("No db.json yet, so the site can't reach MariaDB.")
    return json.loads(DB_FILE.read_text())


def db(sql, args=(), one=False):
    """Runs one query and gives back the rows (or one row)."""
    settings = db_settings()
    try:
        connection = pymysql.connect(
            host=settings["host"],
            port=int(settings.get("port", 3306)),
            user=settings["user"],
            password=settings["password"],
            database=settings["database"],
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=5,
        )
    except pymysql.MySQLError as error:
        raise DatabaseError(f"Couldn't reach MariaDB: {error}") from error
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            rows = cursor.fetchall()
            return (rows[0] if rows else None) if one else rows
    except pymysql.err.IntegrityError:
        raise
    except pymysql.MySQLError as error:
        raise DatabaseError(f"MariaDB said no: {error}") from error
    finally:
        connection.close()


def setup_database():
    """Makes the users table if it isn't there, and moves the old login into it."""
    db("""
        CREATE TABLE IF NOT EXISTS users (
            id INT AUTO_INCREMENT PRIMARY KEY,
            email VARCHAR(255) NOT NULL UNIQUE,
            name VARCHAR(100) NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            is_admin BOOLEAN NOT NULL DEFAULT 0,
            can_movies BOOLEAN NOT NULL DEFAULT 0,
            can_roms BOOLEAN NOT NULL DEFAULT 0,
            can_photos BOOLEAN NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME NULL
        ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci
    """)
    # Logins are kept in the database, so "Remember me" survives a server restart.
    # Only a fingerprint of each token is stored, never the token itself.
    db("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash CHAR(64) PRIMARY KEY,
            user_id INT NOT NULL,
            expires_at DATETIME NOT NULL,
            remember BOOLEAN NOT NULL DEFAULT 0,
            INDEX (expires_at),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci
    """)
    has_admin = db("SELECT id FROM users WHERE is_admin = 1 LIMIT 1", one=True)
    if not has_admin and EMAIL_FILE.is_file() and HASH_FILE.is_file():
        email = EMAIL_FILE.read_text().strip().lower()
        save_admin(email, email.split("@")[0].capitalize(), HASH_FILE.read_text().strip())
        print(f"Moved your login ({email}) into the database. You can delete login.email and password.hash.")


def save_admin(email, name, password_hash):
    db(
        """INSERT INTO users (email, name, password_hash, is_admin, can_movies, can_roms, can_photos)
           VALUES (%s, %s, %s, 1, 1, 1, 1)
           ON DUPLICATE KEY UPDATE name = VALUES(name), password_hash = VALUES(password_hash),
               is_admin = 1, can_movies = 1, can_roms = 1, can_photos = 1""",
        (email, name, password_hash),
    )


def get_user(user_id):
    return db(
        "SELECT id, email, name, is_admin, can_movies, can_roms, can_photos FROM users WHERE id = %s",
        (user_id,), one=True,
    )


def find_login(email, password):
    """The account for this email and password, or None if either is wrong."""
    user = db("SELECT id, password_hash FROM users WHERE email = %s", (email.strip().lower(),), one=True)
    saved = user["password_hash"] if user else DUMMY_HASH
    if verify_password(password, saved) and user:
        db("UPDATE users SET last_login = NOW() WHERE id = %s", (user["id"],))
        return user["id"]
    return None


def can_open(user, folder):
    if not user:
        return False
    if user["is_admin"]:
        return True
    return bool(user.get(FOLDER_ACCESS.get(folder, ""), False))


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
    db("DELETE FROM sessions WHERE expires_at < NOW()")
    db(
        "INSERT INTO sessions (token_hash, user_id, expires_at, remember) "
        "VALUES (%s, %s, NOW() + INTERVAL %s SECOND, %s)",
        (token_hash(token), user_id, seconds, remember),
    )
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

    def client_ip(self):
        return self.client_address[0]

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
                user = db(
                    """SELECT u.id, u.email, u.name, u.is_admin, u.can_movies, u.can_roms, u.can_photos
                       FROM sessions s JOIN users u ON u.id = s.user_id
                       WHERE s.token_hash = %s AND s.expires_at > NOW()""",
                    (token_hash(token),), one=True,
                )
            except DatabaseError as error:
                self.log_message("%s", error)
        self._user = user
        return user

    def logged_in(self):
        return self.current_user() is not None

    def end_session(self):
        """Logs this visitor out, so coming back asks for the password again."""
        token = self.session_token()
        if token:
            try:
                db("DELETE FROM sessions WHERE token_hash = %s", (token_hash(token),))
            except DatabaseError as error:
                self.log_message("%s", error)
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
        secure = "; Secure" if USE_HTTPS else ""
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
                data, _ = jellyfin(
                    "/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=SortName&Fields=ProductionYear"
                )
                movies = [
                    {
                        "id": item["Id"],
                        "name": item.get("Name", ""),
                        "year": item.get("ProductionYear"),
                        "server": item.get("ServerId", ""),
                    }
                    for item in json.loads(data).get("Items", [])
                ]
                body = json.dumps({"jellyfin": JELLYFIN_URL, "movies": movies}).encode()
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
                users = db(
                    """SELECT id, email, name, is_admin, can_movies, can_roms, can_photos,
                              created_at, last_login FROM users ORDER BY is_admin DESC, created_at DESC"""
                )
            except DatabaseError as error:
                self.send_bytes(json.dumps({"error": str(error)}).encode(), "application/json")
                return None
            me = self.current_user()["id"]
            for user in users:
                for key in ("is_admin", "can_movies", "can_roms", "can_photos"):
                    user[key] = bool(user[key])
                for key in ("created_at", "last_login"):
                    user[key] = user[key].strftime("%Y-%m-%d %H:%M") if user[key] else None
                user["me"] = user["id"] == me
            self.send_bytes(json.dumps({"users": users}).encode(), "application/json")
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

        texts = {
            "{{tag}}": tag,
            "{{title}}": title,
            "{{action}}": action,
            "{{button}}": button,
            "{{fields}}": fields,
            "{{switch}}": switch,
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
        try:
            user_id = find_login(email, password) if email and password else None
        except DatabaseError as error:
            self.log_message("%s", error)
            self.send_form("login", 503, "Can't reach the account database right now. Try again in a minute.",
                           next_path, {"email": email, "remember": form.get("remember") == "on"})
            return
        remember = form.get("remember") == "on"
        if user_id:
            try:
                token = login_succeeded(ip, user_id, remember)
            except DatabaseError as error:
                self.log_message("%s", error)
                self.send_form("login", 503, "Can't reach the account database right now. Try again in a minute.",
                               next_path, {"email": email, "remember": form.get("remember") == "on"})
                return
            self.redirect(next_path, self.cookie_text(token, REMEMBER_SECONDS if remember else None))
        else:
            left = tries_left(ip)
            self.send_form("login", 401, f"Wrong email or password. {left} {'try' if left == 1 else 'tries'} left.",
                           next_path, {"email": email, "remember": form.get("remember") == "on"})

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
            if db("SELECT id FROM users WHERE email = %s", (email,), one=True):
                self.send_form("register", 409, "There's already an account with that email. Log in instead.",
                               next_path, values)
                return
            if db("SELECT COUNT(*) AS total FROM users", one=True)["total"] >= MAX_USERS:
                self.send_form("register", 403, "New accounts are closed for now.", next_path, values)
                return
            db("INSERT INTO users (email, name, password_hash, last_login) VALUES (%s, %s, %s, NOW())",
               (email, name, hash_password(password)))
            user = db("SELECT id FROM users WHERE email = %s", (email,), one=True)
        except DatabaseError as error:
            self.log_message("%s", error)
            self.send_form("register", 503, "Can't reach the account database right now. Try again in a minute.",
                           next_path, values)
            return
        except pymysql.err.IntegrityError:
            self.send_form("register", 409, "There's already an account with that email. Log in instead.",
                           next_path, values)
            return
        count_signup(ip)
        # New accounts land on Home. Anything else waits until Frances opens it.
        try:
            token = login_succeeded(ip, user["id"])
        except DatabaseError:
            self.redirect("/login")
            return
        self.redirect("/", self.cookie_text(token))

    def is_admin_unlocked(self):
        user = self.current_user()
        return bool(user and user["is_admin"] and self.homelab_unlocked())

    def change_user(self):
        """The People panel: give or take access, or delete an account."""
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
            user_id = int(change["id"])
            action = change["action"]
        except Exception:
            self.send_error(400)
            return
        if user_id == self.current_user()["id"]:
            self.send_error(400, "You can't change your own account here")
            return
        try:
            target = get_user(user_id)
            if not target or target["is_admin"]:
                self.send_error(404)
                return
            if action == "delete":
                # Their logins go too, because sessions are linked to the account.
                db("DELETE FROM users WHERE id = %s AND is_admin = 0", (user_id,))
            elif action == "access":
                flags = [bool(change.get(folder)) for folder in FOLDER_ACCESS]
                db("UPDATE users SET can_movies = %s, can_roms = %s, can_photos = %s WHERE id = %s AND is_admin = 0",
                   (*flags, user_id))
            else:
                self.send_error(400)
                return
        except DatabaseError:
            self.send_error(503)
            return
        self.send_response(204)
        self.end_headers()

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


def set_password():
    """Creates your admin account in the database, or changes its password."""
    try:
        setup_database()
    except DatabaseError as error:
        sys.exit(str(error))
    email = input("Login email: ").strip().lower()
    if not EMAIL_PATTERN.fullmatch(email):
        sys.exit("That doesn't look like an email, so nothing changed.")
    name = input("Your name: ").strip() or "Frances"
    password = getpass.getpass("New password: ")
    if not password or password != getpass.getpass("Repeat it: "):
        sys.exit("The passwords don't match, so nothing changed.")
    save_admin(email, name[:100], hash_password(password))
    print(f"Admin account saved for {email}. Restart the server to log everyone out.")


def set_passcode():
    passcode = getpass.getpass("New homelab passcode: ")
    if not passcode or passcode != getpass.getpass("Repeat it: "):
        sys.exit("The passcodes don't match, so nothing changed.")
    PASSCODE_FILE.write_text(hash_password(passcode) + "\n")
    os.chmod(PASSCODE_FILE, 0o600)
    print("Homelab passcode set.")


def main():
    try:
        setup_database()
        if not db("SELECT id FROM users WHERE is_admin = 1 LIMIT 1", one=True):
            sys.exit("No admin account yet. Run: python3 server.py --set-password")
    except DatabaseError as error:
        sys.exit(str(error))
    server = http.server.ThreadingHTTPServer(("", PORT), Handler)
    print(f"Site running at http://localhost:{PORT} (press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if "--set-password" in sys.argv:
        set_password()
    elif "--set-passcode" in sys.argv:
        set_passcode()
    else:
        main()
