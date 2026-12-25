// Admin panel: signs in, lists Members and Things, and adds, renames, removes and sets PINs.
// Every name is inserted with textContent, never as HTML.
"use strict";

const signInSection = document.getElementById("sign-in");
const panel = document.getElementById("panel");
const statusLine = document.getElementById("status");

function show(section) {
  signInSection.hidden = section !== "sign-in";
  panel.hidden = section !== "panel";
}

function signedOut() {
  show("sign-in");
  say("Sign in to the admin panel. If you were signed in, your session has ended.");
}

function say(message) {
  statusLine.textContent = message;
}

// The server's reason, whether it sends a sentence or a list of problems.
async function reasonFrom(reply) {
  const body = await reply.json().catch(() => ({}));
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) return body.detail.map((problem) => problem.msg).join("; ");
  return `Something went wrong (${reply.status}).`;
}

async function call(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  return fetch(`/admin${path}`, options);
}

function listItem(name, note, actions) {
  const item = document.createElement("li");
  const label = document.createElement("span");
  label.className = "name";
  label.textContent = name;
  item.append(label);
  if (note) {
    const small = document.createElement("span");
    small.className = "note";
    small.textContent = note;
    item.append(small);
  }
  for (const [text, handler] of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    if (text === "Remove") button.className = "danger";
    button.addEventListener("click", handler);
    item.append(button);
  }
  return item;
}

async function loadMembers() {
  const reply = await call("GET", "/api/members");
  if (reply.status === 401) return signedOut();
  show("panel");
  const list = document.getElementById("members-list");
  list.replaceChildren();
  for (const member of await reply.json()) {
    list.append(listItem(member.name, member.has_pin ? "PIN set" : "no PIN yet", [
      ["Rename", () => renameMember(member)],
      ["Set PIN", () => setPin(member)],
      ["Remove", () => removeRow(`/api/members/${member.id}`, member.name, loadAll)],
    ]));
  }
}

async function loadThings() {
  const reply = await call("GET", "/api/things");
  if (reply.status === 401) return signedOut();
  const list = document.getElementById("things-list");
  list.replaceChildren();
  for (const thing of await reply.json()) {
    list.append(listItem(thing.name, "", [
      ["Rename", () => renameThing(thing)],
      ["Remove", () => removeRow(`/api/things/${thing.id}`, thing.name, loadAll)],
    ]));
  }
}

async function loadAll() {
  await loadMembers();
  await loadThings();
}

async function renameMember(member) {
  const name = window.prompt("New name", member.name);
  if (!name) return;
  const reply = await call("PATCH", `/api/members/${member.id}`, { name });
  say(reply.ok ? `Renamed to ${name}.` : await reasonFrom(reply));
  await loadAll();
}

async function renameThing(thing) {
  const name = window.prompt("New name", thing.name);
  if (!name) return;
  const reply = await call("PATCH", `/api/things/${thing.id}`, { name });
  say(reply.ok ? `Renamed to ${name}.` : await reasonFrom(reply));
  await loadAll();
}

async function setPin(member) {
  const pin = window.prompt(`New PIN for ${member.name} (4 to 8 digits)`);
  if (!pin) return;
  const reply = await call("PUT", `/api/members/${member.id}/pin`, { pin });
  say(reply.ok ? `PIN set for ${member.name}. Their sessions have ended.` : await reasonFrom(reply));
  await loadAll();
}

async function removeRow(path, name, reload) {
  if (!window.confirm(`Remove ${name}? Past bookings keep the name.`)) return;
  const reply = await call("DELETE", path);
  say(reply.ok ? `Removed ${name}.` : await reasonFrom(reply));
  await reload();
}

document.getElementById("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const reply = await call("POST", "/login", {
    username: form.elements.namedItem("username").value,
    password: form.elements.namedItem("password").value,
  });
  form.elements.namedItem("password").value = "";
  if (!reply.ok) {
    say(await reasonFrom(reply));
    return;
  }
  show("panel");
  say("");
  await loadAll();
});

document.getElementById("add-member-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const reply = await call("POST", "/api/members", { name: form.elements.namedItem("name").value });
  say(reply.ok ? `Added ${form.elements.namedItem("name").value}.` : await reasonFrom(reply));
  if (reply.ok) form.reset();
  await loadAll();
});

document.getElementById("add-thing-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const reply = await call("POST", "/api/things", { name: form.elements.namedItem("name").value });
  say(reply.ok ? `Added ${form.elements.namedItem("name").value}.` : await reasonFrom(reply));
  if (reply.ok) form.reset();
  await loadAll();
});

document.getElementById("sign-out").addEventListener("click", async () => {
  await call("POST", "/logout");
  show("sign-in");
  say("Signed out.");  // or the last message would stay on the sign-in form
});

loadAll();
