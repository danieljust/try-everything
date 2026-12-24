// Family bookings: sign in with a name and PIN, see the week for everyone, and book, edit, cancel and drop out
// through forms. Notices are listed here too. Every name and title goes in with textContent, never as HTML.
// Dates are built from the browser's local date parts, never by converting to UTC (which shifts the day).
"use strict";

const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];
const WHOLE_DAY_TIME = "00:00";
const WHOLE_DAY_MINUTES = 1440;
const DEFAULT_MINUTES = 30;
const SESSION_ENDED = "Your session has ended. Sign in again.";

const state = {
  me: null,
  weekStart: null,
  onlyMine: false,
  members: [],
  things: [],
  days: [],
  ticket: 0,  // a newer week load makes older replies stale
};

const $ = (id) => document.getElementById(id);

function pad(number) {
  return String(number).padStart(2, "0");
}

function dayKey(day) {
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
}

function addDays(day, count) {
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() + count);
}

// Monday of the week that holds this day.
function mondayOf(day) {
  return addDays(day, -((day.getDay() + 6) % 7));
}

function longDate(day) {
  return `${DAY_NAMES[day.getDay()]} ${day.getDate()} ${MONTH_NAMES[day.getMonth()]} ${day.getFullYear()}`;
}

function endTime(time, duration) {
  const [hours, minutes] = time.split(":").map(Number);
  const total = hours * 60 + minutes + duration;
  return `${pad(Math.floor(total / 60) % 24)}:${pad(total % 60)}`;
}

function isWholeDay(booking) {
  return booking.time === WHOLE_DAY_TIME && booking.duration === WHOLE_DAY_MINUTES;
}

function whenText(booking) {
  if (isWholeDay(booking)) return "All day";
  return `${booking.time} to ${endTime(booking.time, booking.duration)} (${booking.duration} min)`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function say(message) {
  $("status").textContent = message;
}

// The reason a refused request gives, in words for the person. A clash names who or what is busy, and where.
async function reasonFrom(reply) {
  const body = await reply.json().catch(() => ({}));
  if (reply.status === 409 && body.clashing_booking) {
    const other = body.clashing_booking;
    return `Clash: ${body.busy.join(", ")} busy in "${other.title}" (${other.time}, ${other.duration} min, ` +
      `made by ${other.made_by}). Nothing was changed.`;
  }
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) {
    return body.detail.map((problem) => String(problem.msg).replace(/^Value error, /, "")).join("; ");
  }
  return `Something went wrong (${reply.status}).`;
}

async function call(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  return fetch(path, options);
}

function showSignIn(message) {
  state.me = null;
  $("sign-in").hidden = false;
  $("app").hidden = true;
  $("who-line").hidden = true;
  say(message);
}

function enterApp(name) {
  state.me = name;
  $("who").textContent = name;
  $("who-line").hidden = false;
  $("sign-in").hidden = true;
  $("app").hidden = false;
  say("");
  loadWeek();
}

// Checkboxes for members or things. A name that is not in `known` (a removed one, still in a Booking) is shown
// disabled and checked, so it stays as it is.
function renderChoices(container, names, checked, known) {
  container.replaceChildren();
  for (const name of names) {
    const label = el("label", "choice");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = name;
    box.defaultChecked = checked.has(name);
    box.checked = checked.has(name);
    label.append(box, ` ${name}`);
    if (!known.has(name)) {
      box.disabled = true;
      label.append(" (removed)");
    }
    container.append(label);
  }
}

function checkedNames(container) {
  return [...container.querySelectorAll("input[type=checkbox]:checked")].map((box) => box.value);
}

function sameNames(a, b) {
  return a.length === b.length && [...a].sort().join("\n") === [...b].sort().join("\n");
}

function renderNewBookingChoices() {
  const form = $("new-booking");
  const me = state.me ? new Set([state.me]) : new Set();
  renderChoices(form.querySelector('[data-kind="members"]'), state.members, me, new Set(state.members));
  renderChoices(form.querySelector('[data-kind="things"]'), state.things, new Set(), new Set(state.things));
}

function setWholeDay(form, wholeDay) {
  const time = form.elements.time;
  const duration = form.elements.duration;
  time.disabled = wholeDay;
  duration.disabled = wholeDay;
  if (wholeDay) {
    time.value = WHOLE_DAY_TIME;
    duration.value = String(WHOLE_DAY_MINUTES);
  } else if (duration.value === String(WHOLE_DAY_MINUTES)) {
    duration.value = String(DEFAULT_MINUTES);
  }
}

async function loadWeek() {
  const ticket = ++state.ticket;
  const days = [0, 1, 2, 3, 4, 5, 6].map((offset) => addDays(state.weekStart, offset));
  $("week-range").textContent = `${longDate(days[0])} to ${longDate(days[6])}`;

  const [bookingReplies, memberReply, thingReply] = await Promise.all([
    Promise.all(days.map((day) => call("GET", `/bookings?date=${dayKey(day)}`))),
    call("GET", "/members"),
    call("GET", "/things"),
  ]);
  if (ticket !== state.ticket) return;
  if ([...bookingReplies, memberReply, thingReply].some((reply) => reply.status === 401)) {
    showSignIn(SESSION_ENDED);
    return;
  }
  state.members = await memberReply.json();
  state.things = await thingReply.json();
  const lists = await Promise.all(bookingReplies.map((reply) => reply.json()));
  state.days = days.map((day, index) => ({ date: day, bookings: lists[index] }));
  renderWeek();
  renderNewBookingChoices();
  await loadNotices();
}

function renderWeek() {
  const sections = state.days.map((day) => {
    const section = el("section", "day");
    section.dataset.date = dayKey(day.date);
    section.append(el("h2", null, longDate(day.date)));
    const shown = day.bookings.filter((booking) => !state.onlyMine || booking.members.includes(state.me));
    const list = el("ul", "bookings");
    for (const booking of shown) list.append(bookingItem(booking));
    section.append(list);
    if (shown.length === 0) section.append(el("p", "empty", "Nothing booked."));
    return section;
  });
  $("days").replaceChildren(...sections);
}

function button(text, handler) {
  const node = el("button", null, text);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function bookingItem(booking) {
  const item = el("li", "booking");
  item.dataset.id = String(booking.id);
  const head = el("p", "head");
  head.append(el("span", "title", booking.title), " ", el("span", "when", whenText(booking)));
  const people = `With ${booking.members.join(", ")}.` +
    (booking.things.length ? ` Things: ${booking.things.join(", ")}.` : "") +
    ` Made by ${booking.made_by}.`;
  item.append(head, el("p", "people", people));

  const actions = el("div", "actions");
  const itemMessage = el("p", "item-message");
  itemMessage.setAttribute("role", "status");
  const editForm = editFormFor(booking);
  const amMember = booking.members.includes(state.me);
  const amMaker = booking.made_by === state.me;

  if (amMember || amMaker) {
    actions.append(
      button("Edit", () => {
        editForm.reset();  // back to the booking's own values
        setEditWholeDay(editForm, booking);
        editForm.querySelector(".form-message").textContent = "";
        editForm.hidden = false;
      }),
      button("Cancel booking", () => cancelBooking(booking, itemMessage)),
    );
  }
  if (amMember) {
    actions.append(button("Drop out", () => dropOutOf(booking, itemMessage)));
  }
  item.append(actions, itemMessage, editForm);
  return item;
}

function fieldLabel(text, input) {
  const label = el("label", null, `${text} `);
  label.append(input);
  return label;
}

function checkLabel(text, input) {
  const label = el("label", "inline");
  label.append(input, ` ${text}`);
  return label;
}

function inputFor(name, type, value, required) {
  const input = document.createElement("input");
  input.name = name;
  input.type = type;
  input.defaultValue = value;
  input.value = value;
  input.required = required;
  return input;
}

// The edit form of one booking. Its fields start with the booking's own values, so reset() brings them back.
function editFormFor(booking) {
  const form = el("form", "edit-form");
  form.hidden = true;
  const whole = document.createElement("input");
  whole.type = "checkbox";
  whole.name = "whole_day";
  whole.defaultChecked = isWholeDay(booking);
  whole.checked = isWholeDay(booking);
  form.append(
    fieldLabel("Date", inputFor("date", "date", booking.date, true)),
    fieldLabel("Time", inputFor("time", "time", booking.time, true)),
    checkLabel("Whole day", whole),
    fieldLabel("Duration (minutes)", inputFor("duration", "number", String(booking.duration), false)),
    fieldLabel("Title", inputFor("title", "text", booking.title, true)),
  );
  const members = el("fieldset");
  members.append(el("legend", null, "Members"), el("div", "choices"));
  members.querySelector(".choices").dataset.kind = "members";
  const things = el("fieldset");
  things.append(el("legend", null, "Things"), el("div", "choices"));
  things.querySelector(".choices").dataset.kind = "things";
  form.append(members, things);
  renderChoices(members.querySelector(".choices"), [...new Set([...state.members, ...booking.members])],
    new Set(booking.members), new Set(state.members));
  renderChoices(things.querySelector(".choices"), [...new Set([...state.things, ...booking.things])],
    new Set(booking.things), new Set(state.things));

  const message = el("p", "form-message");
  message.setAttribute("role", "status");
  form.append(
    button("Cancel edit", () => {
      form.hidden = true;
    }),
    message,
  );
  const save = el("button", null, "Save changes");
  save.type = "submit";
  form.insertBefore(save, form.querySelector(".form-message"));

  whole.addEventListener("change", () => setWholeDay(form, whole.checked));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    saveEdit(booking, form);
  });
  return form;
}

function setEditWholeDay(form, booking) {
  const wholeDay = isWholeDay(booking);
  form.elements.whole_day.checked = wholeDay;
  form.elements.time.disabled = wholeDay;
  form.elements.duration.disabled = wholeDay;
}

// Only changed fields are sent. A removed Member or Thing that is still in a Booking is never sent with an
// edit of its other fields, so it cannot make them fail.
async function saveEdit(booking, form) {
  const message = form.querySelector(".form-message");
  const wholeDay = form.elements.whole_day.checked;
  const time = wholeDay ? WHOLE_DAY_TIME : form.elements.time.value;
  const duration = wholeDay ? WHOLE_DAY_MINUTES : Number(form.elements.duration.value);
  const changes = {};
  if (form.elements.date.value !== booking.date) changes.date = form.elements.date.value;
  if (time !== booking.time) changes.time = time;
  if (duration !== booking.duration) changes.duration = duration;
  if (form.elements.title.value !== booking.title) changes.title = form.elements.title.value;

  const members = checkedNames(form.querySelector('[data-kind="members"]'));
  if (!sameNames(members, booking.members)) {
    changes.members = members.filter((name) => state.members.includes(name));
  }
  const things = checkedNames(form.querySelector('[data-kind="things"]'));
  if (!sameNames(things, booking.things)) {
    changes.things = things.filter((name) => state.things.includes(name));
  }

  if (Object.keys(changes).length === 0) {
    message.textContent = "Nothing has changed.";
    return;
  }
  const reply = await call("PATCH", `/bookings/${booking.id}`, changes);
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    message.textContent = await reasonFrom(reply);
    return;
  }
  await loadWeek();
}

async function cancelBooking(booking, message) {
  if (!window.confirm(`Cancel '${booking.title}' on ${booking.date} at ${booking.time} for everyone?`)) return;
  const reply = await call("DELETE", `/bookings/${booking.id}`);
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    message.textContent = await reasonFrom(reply);
    return;
  }
  await loadWeek();
}

async function dropOutOf(booking, message) {
  const reply = await call("POST", `/bookings/${booking.id}/drop-out`);
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    message.textContent = await reasonFrom(reply);
    return;
  }
  await loadWeek();
}

async function loadNotices() {
  const reply = await call("GET", "/notices");
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  const notices = await reply.json();
  const unread = notices.filter((notice) => !notice.read).length;
  $("notices-count").textContent = `${unread} unread`;
  $("notice-list").replaceChildren(...notices.map(noticeItem));
}

function noticeItem(notice) {
  const item = el("li", notice.read ? "read" : "unread");
  item.append(el("span", "text", notice.text), " ", el("span", "note", notice.read ? "Read" : "Unread"));
  if (!notice.read) {
    item.append(button("Mark as read", async () => {
      const reply = await call("POST", "/notices/read", { ids: [notice.id] });
      if (reply.status === 401) {
        showSignIn(SESSION_ENDED);
        return;
      }
      await loadNotices();
    }));
  }
  return item;
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const reply = await call("POST", "/login", {
    member: form.elements.member.value,
    pin: form.elements.pin.value,
  });
  form.elements.pin.value = "";
  if (!reply.ok) {
    say(await reasonFrom(reply));
    return;
  }
  const signedIn = await reply.json();
  state.weekStart = mondayOf(new Date());
  enterApp(signedIn.member);
});

$("sign-out").addEventListener("click", async () => {
  await call("POST", "/logout");
  showSignIn("Signed out.");
});

$("previous-week").addEventListener("click", () => {
  state.weekStart = addDays(state.weekStart, -7);
  loadWeek();
});

$("next-week").addEventListener("click", () => {
  state.weekStart = addDays(state.weekStart, 7);
  loadWeek();
});

$("this-week").addEventListener("click", () => {
  state.weekStart = mondayOf(new Date());
  loadWeek();
});

$("only-mine").addEventListener("change", (event) => {
  state.onlyMine = event.target.checked;
  renderWeek();
});

const newForm = $("new-booking");
newForm.elements.whole_day.addEventListener("change", (event) => setWholeDay(newForm, event.target.checked));
newForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = newForm.querySelector(".form-message");
  const wholeDay = newForm.elements.whole_day.checked;
  const body = {
    date: newForm.elements.date.value,
    time: wholeDay ? WHOLE_DAY_TIME : newForm.elements.time.value,
    duration: wholeDay ? WHOLE_DAY_MINUTES : Number(newForm.elements.duration.value),
    title: newForm.elements.title.value,
    members: checkedNames(newForm.querySelector('[data-kind="members"]')),
    things: checkedNames(newForm.querySelector('[data-kind="things"]')),
  };
  const reply = await call("POST", "/bookings", body);
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    message.textContent = await reasonFrom(reply);
    return;
  }
  newForm.reset();
  setWholeDay(newForm, false);
  await loadWeek();
  newForm.querySelector(".form-message").textContent = `Booked '${body.title}'.`;
});

// Start: a browser that is already signed in opens on this week; otherwise the sign-in form is shown.
(async function start() {
  const reply = await call("GET", "/me");
  if (reply.status === 200) {
    const me = await reply.json();
    state.weekStart = mondayOf(new Date());
    enterApp(me.member);
  } else {
    showSignIn("");
  }
})();
