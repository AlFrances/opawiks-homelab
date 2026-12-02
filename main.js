// Light and dark mode. Dark is the default (a tiny script in each page's <head>
// applies a saved light choice before anything shows); the sun/moon button
// switches it and remembers the choice.
const themeButton = document.querySelector(".theme-toggle");

function currentTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function labelThemeButton() {
  if (!themeButton) return;
  const next = currentTheme() === "dark" ? "light" : "dark";
  themeButton.setAttribute("aria-label", `Switch to ${next} mode`);
  themeButton.title = `Switch to ${next} mode`;
}

if (themeButton) {
  labelThemeButton();
  themeButton.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    if (next === "light") document.documentElement.dataset.theme = "light";
    else delete document.documentElement.dataset.theme;
    try {
      localStorage.setItem("theme", next);
    } catch (error) {
      // Private browsing can block storage. The switch still works for this page.
    }
    labelThemeButton();
  });
}

// Small line icons for each service, matched by name.
const ICONS = {
  Jellyfin: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9.5v5l4.5-2.5z"/>',
  RomM: '<rect x="2.5" y="7" width="19" height="10" rx="5"/><path d="M7 10.5v3M5.5 12h3M15.5 11h.01M17.5 13h.01"/>',
  Vaultwarden: '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l2 2M14 9l2 2"/>',
  "Actual Budget": '<rect x="3" y="6" width="18" height="13" rx="3"/><path d="M3 10h18M16 14.5h2"/>',
  "Pi-hole": '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><path d="M9 12l2 2 4-4"/>',
  "Nginx Proxy Manager": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.5 3.8 5.5 3.8 9s-1.3 6.5-3.8 9c-2.5-2.5-3.8-5.5-3.8-9S9.5 5.5 12 3z"/>',
  phpMyAdmin: '<ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6"/><path d="M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3"/>',
  Proxmox: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
};
const DEFAULT_ICON = '<rect x="4" y="4" width="16" height="16" rx="3"/>';

function makeIcon(name) {
  const icon = document.createElement("span");
  icon.className = "lab-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.innerHTML = `<svg viewBox="0 0 24 24">${ICONS[name] || DEFAULT_ICON}</svg>`;
  return icon;
}

// Each kind of service gets the colour of one cable in the logo.
const PORT_COLOURS = {
  Media: "is-pink", Games: "is-magenta", Passwords: "is-mint", Finance: "is-mint",
  Database: "is-magenta", Network: "", Server: "",
};

// The services list on the Homelab page, drawn as a patch panel: one port per
// service. The server only sends names, so visitors can see what runs but
// can't open anything.
function makeRow(service) {
  const row = document.createElement("li");

  const port = document.createElement("span");
  port.className = `port ${PORT_COLOURS[service.kind] || ""}`;
  port.setAttribute("aria-hidden", "true");

  const name = document.createElement("span");
  name.className = "patch-name";
  name.textContent = service.name;

  const text = document.createElement("p");
  text.textContent = service.description;

  const meta = document.createElement("span");
  meta.className = "patch-meta";
  meta.innerHTML =
    '<span class="meta-text"></span><span class="lock"><svg viewBox="0 0 24 24" aria-hidden="true">' +
    '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>Private</span>';
  meta.querySelector(".meta-text").textContent = service.kind;

  row.append(port, name, text, meta);
  return row;
}

// The compact list in the card on the Home page.
function makeLabItem(service) {
  const item = document.createElement("li");
  const name = document.createElement("span");
  name.className = "lab-name";
  name.textContent = service.name;
  const kind = document.createElement("span");
  kind.className = "lab-kind";
  kind.textContent = service.kind;
  item.append(makeIcon(service.name), name, kind);
  return item;
}

const publicServices = document.getElementById("public-services");
const labList = document.getElementById("lab-list");

if (publicServices || labList) {
  fetch("/services.json")
    .then((response) => (response.ok ? response.json() : []))
    .then((services) => {
      for (const service of services) {
        if (publicServices) publicServices.append(makeRow(service));
        if (labList) labList.append(makeLabItem(service));
      }
    })
    .catch(() => {
      if (publicServices) publicServices.hidden = true;
    });
}

// When you're logged in, the menu shows who you are and Log out appears.
// Only the admin gets "Open dashboard". The collection drawers show who can
// open what, so people with a new account know what's waiting for them.
// Inner pages (dashboard, movies) already have Log out, so they only get the name.
function makeStatus(session) {
  const status = document.createElement("span");
  status.className = "nav-status";
  status.title = "Logged in";
  const led = document.createElement("span");
  led.className = "led is-on";
  led.setAttribute("aria-hidden", "true");
  const label = document.createElement("span");
  label.className = "nav-status-label";
  label.textContent = "Logged in as";
  const name = document.createElement("strong");
  name.className = "nav-status-name";
  name.textContent = session.name || "you";
  status.append(led, label, name);
  return status;
}

const loginButton = document.querySelector(".nav-login");
const pageLogout = document.querySelector('.site-header nav form[action="/logout"]');
if (loginButton || pageLogout) {
  fetch("/session.json", { cache: "no-store" })
    .then((response) => (response.ok ? response.json() : {}))
    .then((session) => {
      if (!session.loggedIn) return;
      const status = makeStatus(session);

      if (!loginButton) {
        pageLogout.before(status);
        return;
      }

      const form = document.createElement("form");
      form.method = "post";
      form.action = "/logout";
      const button = document.createElement("button");
      button.type = "submit";
      button.className = "logout-button";
      button.textContent = "Log out";
      form.append(button);

      loginButton.before(status);
      if (session.admin) {
        loginButton.href = "/services/";
        loginButton.textContent = "Open dashboard";
        // The filled button stays last, so Log out goes before it.
        loginButton.before(form);
        // Only the admin sees the dashboard button on the Homelab page.
        const dashboardButton = document.getElementById("dashboard-button");
        if (dashboardButton) dashboardButton.hidden = false;
      } else {
        loginButton.replaceWith(form);
      }

      // Cards for Movies, ROMs and Photos say whether this account can open them
      for (const card of document.querySelectorAll("[data-folder]")) {
        const allowed = session.access && session.access[card.dataset.folder];
        const state = card.querySelector(".room-state");
        if (!state) continue;
        state.innerHTML = `<span class="led ${allowed ? "is-on" : "is-off"}"></span>`;
        state.append(allowed ? "Open to you" : "No access yet");
      }
    })
    .catch(() => {});
}

// Library pages (Movies, ROMs) use the dashboard sidebar. Fill in the name,
// show the dashboard links only to the admin, and hide pages this account can't open.
const librarySidebar = document.querySelector(".sidebar[data-library]");
if (librarySidebar) {
  fetch("/session.json", { cache: "no-store" })
    .then((response) => (response.ok ? response.json() : {}))
    .then((session) => {
      if (!session.loggedIn) return;
      const name = document.getElementById("side-name");
      if (name && session.name) name.textContent = session.name;
      for (const item of librarySidebar.querySelectorAll("[data-admin]")) item.hidden = !session.admin;
      for (const link of librarySidebar.querySelectorAll("[data-folder]")) {
        link.hidden = !session.admin && !(session.access && session.access[link.dataset.folder]);
      }
      // On phones the menu is a scrolling row: bring the current page into view
      const current = librarySidebar.querySelector('.side-nav [aria-current="page"]');
      const nav = librarySidebar.querySelector(".side-nav");
      if (current && nav && nav.scrollWidth > nav.clientWidth) {
        nav.scrollLeft = current.offsetLeft - (nav.clientWidth - current.offsetWidth) / 2;
      }
    })
    .catch(() => {});
}
