// Shows the services as locked rack units. The server only sends names here,
// never the links, so visitors can see what runs but can't open anything.
const publicServices = document.getElementById("public-services");

function makeRow(service) {
  const row = document.createElement("li");
  row.className = "service-row is-locked";

  const led = document.createElement("span");
  led.className = "led is-warn";
  led.setAttribute("aria-hidden", "true");

  const name = document.createElement("span");
  name.className = "tape";
  name.textContent = service.name;

  const text = document.createElement("p");
  text.textContent = service.description;

  const meta = document.createElement("span");
  meta.className = "service-meta";
  meta.innerHTML = '<span class="meta-text"></span><span>Private</span>';
  meta.querySelector(".meta-text").textContent = service.kind;

  row.append(led, name, text, meta);
  return row;
}

if (publicServices) {
  fetch("/services.json")
    .then((response) => (response.ok ? response.json() : []))
    .then((services) => {
      for (const service of services) {
        publicServices.append(makeRow(service));
      }
    })
    .catch(() => {
      publicServices.hidden = true;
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

      for (const drawer of document.querySelectorAll(".drawer")) {
        const folder = new URL(drawer.href).pathname.replaceAll("/", "");
        const allowed = session.access && session.access[folder];
        const foot = drawer.querySelector(".drawer-foot > span");
        if (!foot) continue;
        foot.innerHTML = `<span class="led ${allowed ? "is-on" : "is-off"}"></span>`;
        foot.append(allowed ? "Open to you" : "No access yet");
      }
    })
    .catch(() => {});
}
