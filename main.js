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

// When you're logged in, the menu shows that you are, the white button opens
// the dashboard (which asks for the homelab passcode), and Log out appears.
const loginButton = document.querySelector(".nav-login");
if (loginButton) {
  fetch("/session.json", { cache: "no-store" })
    .then((response) => (response.ok ? response.json() : {}))
    .then((session) => {
      if (!session.loggedIn) return;
      const status = document.createElement("span");
      status.className = "nav-status";
      status.innerHTML = '<span class="led is-on" aria-hidden="true"></span>Logged in';

      loginButton.href = "/services/";
      loginButton.textContent = "Open dashboard";

      const form = document.createElement("form");
      form.method = "post";
      form.action = "/logout";
      const button = document.createElement("button");
      button.type = "submit";
      button.className = "logout-button";
      button.textContent = "Log out";
      form.append(button);

      loginButton.before(status);
      loginButton.after(form);
    })
    .catch(() => {});
}
