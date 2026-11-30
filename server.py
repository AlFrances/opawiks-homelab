#!/usr/bin/env python3
"""Runs the website and asks for a password before showing private folders.

Start the site:       python3 server.py
Set your login email and password:  python3 server.py --set-password
Set the homelab passcode (asked when opening the dashboard):  python3 server.py --set-passcode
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

# Settings you can change
PORT = 8080
MAX_TRIES = 10
LOCK_SECONDS = 2 * 60
SESSION_SECONDS = 12 * 60 * 60  # Longest a login lasts if nobody leaves the private pages
USE_HTTPS = False  # Set to True once the site runs on https://
JELLYFIN_URL = "http://192.168.1.56:8096"  # Where Jellyfin runs

# Only these can be opened. Everything else (like this file) gives a 404.
PRIVATE_FOLDERS = {"roms", "photos", "movies", "services"}
PUBLIC_FILES = {"main_page.html", "style.css", "main.js", "cv.pdf"}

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
HASH_FILE = SITE / "password.hash"
EMAIL_FILE = SITE / "login.email"  # The email you log in with
PASSCODE_FILE = SITE / "passcode.hash"  # Second passcode for the homelab dashboard
JELLYFIN_KEY_FILE = SITE / "jellyfin.key"  # Jellyfin API key, never put on GitHub
PROXMOX_TOKEN_FILE = SITE / "proxmox.token"  # Proxmox API token, never put on GitHub
NOTES_FILE = SITE / "notes.txt"  # Your dashboard notes
ITERATIONS = 600_000
COOKIE = "session"

data_lock = threading.Lock()
sessions = {}  # login token -> time it expires
unlocked = set()  # login tokens that also entered the homelab passcode
failures = {}  # IP address -> {"count", "last_try", "locked_until"}


def hash_password(password, salt=None, iterations=ITERATIONS):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return f"{iterations}${salt}${digest}"


def check_password(password, hash_file=HASH_FILE):
    saved = hash_file.read_text().strip()
    iterations, salt, _ = saved.split("$")
    return hmac.compare_digest(hash_password(password, salt, int(iterations)), saved)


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


def login_succeeded(ip):
    with data_lock:
        failures.pop(ip, None)
        now = time.time()
        for token, expires in list(sessions.items()):
            if expires <= now:
                del sessions[token]
                unlocked.discard(token)
        token = secrets.token_urlsafe(32)
        sessions[token] = now + SESSION_SECONDS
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


def check_login(email, password):
    """Both the email and the password have to match."""
    if not EMAIL_FILE.is_file():
        return False
    saved_email = EMAIL_FILE.read_text().strip().lower()
    email_ok = hmac.compare_digest(email.strip().lower().encode(), saved_email.encode())
    password_ok = bool(password) and check_password(password)
    return email_ok and password_ok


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

    def session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return cookie[COOKIE].value if COOKIE in cookie else None

    def logged_in(self):
        token = self.session_token()
        with data_lock:
            return bool(token) and sessions.get(token, 0) > time.time()

    def end_session(self):
        """Logs this visitor out, so coming back asks for the password again."""
        with data_lock:
            sessions.pop(self.session_token(), None)
            unlocked.discard(self.session_token())
        self.clear_cookie = bool(self.session_token())

    def homelab_unlocked(self):
        with data_lock:
            return self.session_token() in unlocked

    def redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def cookie_text(self, value, max_age=None):
        # With no Max-Age, the browser forgets the login when it closes.
        age = "" if max_age is None else f"; Max-Age={max_age}"
        secure = "; Secure" if USE_HTTPS else ""
        return f"{COOKIE}={value}; Path=/{age}; HttpOnly; SameSite=Lax{secure}"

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
        if path == "/services/notes":
            text = NOTES_FILE.read_text(encoding="utf-8") if NOTES_FILE.is_file() else ""
            self.send_bytes(json.dumps({"text": text}).encode(), "application/json")
            return None
        self.send_error(404)
        return None

    def send_login(self, status=200, message="", next_path="/", passcode=False):
        wait = seconds_locked(self.client_ip())
        if wait:
            status = 429
            message = f"Too many tries. Try again in {format_wait(wait)}."
        blocked = wait or (passcode and not PASSCODE_FILE.is_file())
        if passcode and not PASSCODE_FILE.is_file():
            message = "No passcode set yet. Run: python3 server.py --set-passcode"
        texts = {
            "{{tag}}": "Homelab" if passcode else "Private area",
            "{{title}}": "Enter your homelab passcode" if passcode else "Log in",
            "{{label}}": "Passcode" if passcode else "Password",
            "{{action}}": "/passcode" if passcode else "/login",
            "{{button}}": "Open dashboard" if passcode else "Log in",
            "{{email_field}}": "" if passcode else (
                '<label for="email">Email</label>'
                '<input id="email" name="email" type="email" autocomplete="username" required autofocus {{disabled}}>'
            ),
            "{{password_focus}}": "autofocus" if passcode else "",
        }
        page = (SITE / "login.html").read_text(encoding="utf-8")
        for key, value in texts.items():
            page = page.replace(key, value)
        page = page.replace("{{message}}", html.escape(message))
        page = page.replace("{{next}}", html.escape(next_path, quote=True))
        page = page.replace("{{disabled}}", "disabled" if blocked else "")
        page = page.replace("{{refresh}}", f'<meta http-equiv="refresh" content="{wait}">' if wait else "")
        body = page.encode()
        self.private_response = True
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if wait:
            self.send_header("Retry-After", str(wait))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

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
            self.send_login(next_path=safe_next(query))
            return False
        if path == "/passcode":
            if not self.logged_in():
                self.redirect("/login")
                return False
            query = parse_qs(urlsplit(self.path).query).get("next", [""])[0]
            self.send_login(next_path=safe_next(query), passcode=True)
            return False
        if path == "/":
            path = "/main_page.html"
        if path == "/main_page.html":
            # Going back to the main page keeps you logged in. no-store makes the
            # browser always ask again, so the menu shows the right button.
            self.private_response = True
        if is_private(path):
            if not self.logged_in():
                self.redirect("/login?next=" + quote(path, safe=""))
                return False
            if needs_passcode(path) and not self.homelab_unlocked():
                if path.rstrip("/") == "/services":
                    self.redirect("/passcode?next=" + quote(path, safe=""))
                else:
                    self.send_error(403)
                return False
            self.private_response = True
            folder = path.strip("/").split("/")[0]
            if folder == "movies":
                path = self.handle_movies(path)
            elif folder == "services":
                path = self.handle_services(path)
            if path is None:
                return False
        elif path == "/session.json":
            # Lets the main page show "Dashboard" instead of "Log in" when logged in.
            self.private_response = True
            self.send_bytes(json.dumps({"loggedIn": self.logged_in()}).encode(), "application/json")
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
        elif path == "/passcode":
            self.handle_passcode()
        elif path == "/services/notes":
            self.save_notes()
        else:
            self.send_error(404)

    def save_notes(self):
        """Saves the notes from the dashboard. Only works while logged in."""
        self.private_response = True
        if not (self.logged_in() and self.homelab_unlocked()):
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

    def handle_login(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= 4096:
            self.send_error(400)
            return
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        email = form.get("email", [""])[0]
        password = form.get("password", [""])[0]
        next_path = safe_next(form.get("next", [""])[0])
        # Logging in never opens the dashboard straight away. Its passcode is
        # only asked when you click into it.
        if needs_passcode(next_path):
            next_path = "/"
        ip = self.client_ip()

        if not use_try(ip):
            self.send_login(next_path=next_path)
        elif check_login(email, password):
            self.redirect(next_path, self.cookie_text(login_succeeded(ip)))
        else:
            left = tries_left(ip)
            self.send_login(401, f"Wrong email or password. {left} {'try' if left == 1 else 'tries'} left.", next_path)

    def handle_passcode(self):
        """The second check before the homelab dashboard."""
        if not self.logged_in():
            self.redirect("/login")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= 4096:
            self.send_error(400)
            return
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        passcode = form.get("password", [""])[0]
        next_path = safe_next(form.get("next", [""])[0])
        if not needs_passcode(next_path):
            next_path = "/services/"
        ip = self.client_ip()

        if not PASSCODE_FILE.is_file() or not use_try(ip):
            self.send_login(next_path=next_path, passcode=True)
        elif passcode and check_password(passcode, PASSCODE_FILE):
            with data_lock:
                failures.pop(ip, None)
                unlocked.add(self.session_token())
            self.redirect(next_path)
        else:
            left = tries_left(ip)
            self.send_login(401, f"Wrong passcode. {left} {'try' if left == 1 else 'tries'} left.", next_path, passcode=True)


def set_password():
    email = input("Login email: ").strip()
    if "@" not in email:
        sys.exit("That doesn't look like an email, so nothing changed.")
    password = getpass.getpass("New password: ")
    if not password or password != getpass.getpass("Repeat it: "):
        sys.exit("The passwords don't match, so nothing changed.")
    EMAIL_FILE.write_text(email + "\n")
    HASH_FILE.write_text(hash_password(password) + "\n")
    os.chmod(EMAIL_FILE, 0o600)
    os.chmod(HASH_FILE, 0o600)
    print("Email and password saved. Restart the server to log everyone out.")


def set_passcode():
    passcode = getpass.getpass("New homelab passcode: ")
    if not passcode or passcode != getpass.getpass("Repeat it: "):
        sys.exit("The passcodes don't match, so nothing changed.")
    PASSCODE_FILE.write_text(hash_password(passcode) + "\n")
    os.chmod(PASSCODE_FILE, 0o600)
    print("Homelab passcode set.")


def main():
    if not HASH_FILE.is_file() or not EMAIL_FILE.is_file():
        sys.exit("No login email or password yet. Run: python3 server.py --set-password")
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
