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
const NETWORK_DOWN = "Cannot reach the server. Check the connection and try again.";

const state = {
  me: null,
  weekStart: null,
  followThisWeek: true,  // showing this week: moves on with the calendar
  onlyMine: false,
  members: [],
  things: [],
  days: [],
  selected: null,  // the date key of the enlarged day
  picked: new Map(),  // week (its Monday) -> the day enlarged there
  open: null,  // the id of the Booking that shows its details and buttons
  drafts: new Map(),  // booking id -> what was typed in its open edit form, kept across reloads
  newChoicesReady: false,
  proposal: null,  // the id of a command change waiting for Confirm or Cancel
  spoken: false,  // the command on screen came from Talk: its replies are read aloud
  muted: false,  // Mute replies: replies are shown, not read aloud
  ticket: 0,   // a newer week load makes older replies stale
  session: 0,  // a sign-in or sign-out makes every load still in flight stale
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
  if (reply.status === 0) return NETWORK_DOWN;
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

// One request. A network failure comes back as a reply with status 0, so every caller can show it.
async function call(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  try {
    const reply = await fetch(path, options);
    return { ok: reply.ok, status: reply.status, json: () => reply.json() };
  } catch (error) {
    return { ok: false, status: 0, json: async () => ({}) };
  }
}

// Runs an action with its button switched off until it finishes, so nothing is sent twice.
async function guard(control, action) {
  control.disabled = true;
  try {
    return await action();
  } finally {
    control.disabled = false;
  }
}

function showSignIn(message) {
  state.session += 1;
  abandonTalking();
  state.me = null;
  state.days = [];
  state.selected = null;
  state.picked.clear();
  state.open = null;
  state.drafts.clear();
  state.newChoicesReady = false;
  $("days").replaceChildren();
  $("day-strip").replaceChildren();
  $("legend").replaceChildren();
  $("notice-list").replaceChildren();
  $("notices-count").textContent = "0 unread";
  $("unread-jump").hidden = true;
  $("week-range").textContent = "";
  $("new-booking").reset();
  $("new-booking").querySelector('[data-kind="members"]').replaceChildren();
  $("new-booking").querySelector('[data-kind="things"]').replaceChildren();
  $("new-section").hidden = true;
  $("toggle-new").setAttribute("aria-expanded", "false");
  clearCommand();
  $("sign-in").hidden = false;
  $("app").hidden = true;
  $("who-line").hidden = true;
  say(message);
}

function enterApp(name) {
  state.session += 1;
  state.me = name;
  state.followThisWeek = true;
  $("who").textContent = name;
  $("who-line").hidden = false;
  $("sign-in").hidden = true;
  $("app").hidden = false;
  say("");
  clearCommand();
  updateSpeechNote();
  findLaptopVoice();
  loadWeek();
}

// Checks who the browser is signed in as, before acting and when the page comes back into view.
// Returns "ok" when the page may act as it is, and "stop" when it has already reacted (signed out, failed or
// switched to another Member, which reloads the week).
async function checkSession() {
  const session = state.session;
  const reply = await call("GET", "/me");
  if (session !== state.session) return "stop";
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return "stop";
  }
  if (!reply.ok) {
    say(await reasonFrom(reply));
    return "stop";
  }
  const me = await reply.json();
  if (me.member !== state.me) {
    state.session += 1;
    state.me = me.member;
    state.drafts.clear();
    state.newChoicesReady = false;
    $("who").textContent = me.member;
    say(`You are now signed in as ${me.member}.`);
    loadWeek();
    return "stop";
  }
  return "ok";
}

async function refreshWhenBackInView() {
  if (!state.me) return;
  if ((await checkSession()) !== "ok") return;
  if (state.followThisWeek) state.weekStart = mondayOf(new Date());
  await loadWeek();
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

// The new booking's member and thing ticks: kept as they are when the week reloads, and back to the defaults
// only after a booking is made or the browser signs out.
function renderNewBookingChoices(fresh = false) {
  const form = $("new-booking");
  const members = form.querySelector('[data-kind="members"]');
  const things = form.querySelector('[data-kind="things"]');
  const keepMembers = !fresh && state.newChoicesReady ? new Set(checkedNames(members)) : null;
  const keepThings = !fresh && state.newChoicesReady ? new Set(checkedNames(things)) : null;
  renderChoices(members, state.members, keepMembers || new Set(state.me ? [state.me] : []),
    new Set(state.members));
  renderChoices(things, state.things, keepThings || new Set(), new Set(state.things));
  state.newChoicesReady = true;
}

// The duration as typed. An empty box means the default of 30 minutes.
function durationOf(form) {
  const raw = form.elements.duration.value.trim();
  return raw === "" ? DEFAULT_MINUTES : Number(raw);
}

// Whole day on: 00:00 for 1440 minutes, and the time and duration before are remembered. Whole day off: they come
// back as they were.
function setWholeDay(form, wholeDay) {
  const time = form.elements.time;
  const duration = form.elements.duration;
  if (wholeDay) {
    if (!form.saved) form.saved = { time: time.value, duration: duration.value };
    time.value = WHOLE_DAY_TIME;
    duration.value = String(WHOLE_DAY_MINUTES);
  } else if (form.saved) {
    time.value = form.saved.time;
    duration.value = form.saved.duration;
    form.saved = null;
  } else if (duration.value === String(WHOLE_DAY_MINUTES)) {
    duration.value = String(DEFAULT_MINUTES);
  }
  time.disabled = wholeDay;
  duration.disabled = wholeDay;
}

// Only the look of the whole-day switch: the fields are fixed while it is on, and their values are not touched.
function fixWholeDayFields(form, wholeDay) {
  form.elements.time.disabled = wholeDay;
  form.elements.duration.disabled = wholeDay;
}

// The open edit forms, as typed, so that a reload, a week change or Only mine does not lose them.
function captureDrafts() {
  for (const form of document.querySelectorAll("#days form.edit-form")) {
    if (form.hidden) continue;
    const id = Number(form.closest("li.booking").dataset.id);
    state.drafts.set(id, {
      date: form.elements.date.value,
      time: form.elements.time.value,
      duration: form.elements.duration.value,
      title: form.elements.title.value,
      whole: form.elements.whole_day.checked,
      members: checkedNames(form.querySelector('[data-kind="members"]')),
      things: checkedNames(form.querySelector('[data-kind="things"]')),
    });
  }
}

// Loads the week the state holds. Returns "ok", "failed" (the old week stays, with a message) or "stop".
async function loadWeek() {
  const ticket = ++state.ticket;
  const session = state.session;
  captureDrafts();
  const start = state.weekStart;
  const days = [0, 1, 2, 3, 4, 5, 6].map((offset) => addDays(start, offset));

  const [bookingReply, memberReply, thingReply] = await Promise.all([
    call("GET", `/bookings?dayFrom=${dayKey(days[0])}&dayTo=${dayKey(days[6])}`),
    call("GET", "/members"),
    call("GET", "/things"),
  ]);
  if (ticket !== state.ticket || session !== state.session) return "stop";
  const replies = [bookingReply, memberReply, thingReply];
  if (replies.some((reply) => reply.status === 401)) {
    showSignIn(SESSION_ENDED);
    return "stop";
  }
  const failed = replies.find((reply) => !reply.ok);
  if (failed) {
    say(await reasonFrom(failed));
    return "failed";
  }
  state.members = await memberReply.json();
  state.things = await thingReply.json();
  const bookings = await bookingReply.json();
  state.days = days.map((day) => ({ date: day, bookings: bookings.filter((booking) => booking.date === dayKey(day)) }));
  const keys = days.map(dayKey);
  if (!keys.includes(state.selected)) {
    const today = dayKey(new Date());
    state.selected = state.picked.get(keys[0]) || (keys.includes(today) ? today : keys[0]);
  }
  $("week-range").textContent = `${longDate(days[0])} to ${longDate(days[6])}`;
  renderWeek();
  renderNewBookingChoices();
  await loadNotices(session);
  return "ok";
}

// Moves to another week. If that week fails to load, the old week stays and the state goes back to it.
async function goToWeek(start, following) {
  const previous = state.weekStart;
  const previousFollowing = state.followThisWeek;
  state.weekStart = start;
  state.followThisWeek = following;
  if ((await loadWeek()) === "failed") {
    state.weekStart = previous;
    state.followThisWeek = previousFollowing;
  }
}

// A Member's colour comes from their place in the Members list. A removed Member has none.
function colorClass(name) {
  const index = state.members.indexOf(name);
  return index < 0 ? "removed" : `p${index % 8}`;
}

// The week: seven days in order. The selected one is wide (on a phone, it is the only one shown).
function renderWeek() {
  const today = dayKey(new Date());
  const strip = [];
  const sections = state.days.map((day) => {
    const key = dayKey(day.date);
    const section = el("section", "day");
    section.dataset.date = key;
    if (key === today) {
      section.classList.add("today");
      section.setAttribute("aria-current", "date");
    }

    // The heading reads as the long date; the styles shorten it in a narrow column.
    const name = DAY_NAMES[day.date.getDay()];
    const head = button("", () => selectDay(key));
    head.className = "day-button";
    head.append(el("span", "short", name.slice(0, 3)), el("span", "rest", name.slice(3)), " ",
      el("span", "num", String(day.date.getDate())), " ",
      el("span", "month", `${MONTH_NAMES[day.date.getMonth()]} ${day.date.getFullYear()}`));
    const heading = el("h2");
    heading.append(head);
    section.append(heading);

    const shown = day.bookings.filter((booking) => !state.onlyMine || booking.members.includes(state.me));
    const list = el("ul", "bookings");
    for (const booking of shown) list.append(bookingItem(booking, key));
    section.append(list);
    if (shown.length === 0) section.append(el("p", "empty", "Nothing booked."));

    const pick = button("", () => selectDay(key));
    pick.dataset.date = key;
    if (key === today) pick.classList.add("today");
    pick.setAttribute("aria-label", longDate(day.date));
    pick.append(el("span", "letter", name.slice(0, 1)), el("span", "num", String(day.date.getDate())));
    strip.push(pick);
    return section;
  });
  $("days").replaceChildren(...sections);
  $("day-strip").replaceChildren(...strip);
  renderLegend();
  showSelection();
}

function renderLegend() {
  const items = state.members.map((name) => el("li", colorClass(name), name));
  items.push(el("li", "shared", "Shared"));
  $("legend").replaceChildren(...items);
}

// Marks the enlarged day and the open Booking. Nothing is rebuilt, so what is typed in a form stays.
function showSelection() {
  for (const section of document.querySelectorAll("#days .day")) {
    const selected = section.dataset.date === state.selected;
    section.classList.toggle("selected", selected);
    section.querySelector(".day-button").setAttribute("aria-pressed", String(selected));
  }
  for (const pick of document.querySelectorAll("#day-strip button")) {
    pick.setAttribute("aria-pressed", String(pick.dataset.date === state.selected));
  }
  for (const item of document.querySelectorAll("#days li.booking")) {
    const open = Number(item.dataset.id) === state.open && item.closest(".day").dataset.date === state.selected;
    item.classList.toggle("open", open);
    item.querySelector(".opener").setAttribute("aria-expanded", String(open));
  }
}

function selectDay(key) {
  state.selected = key;
  state.picked.set(dayKey(state.days[0].date), key);
  showSelection();
}

// A tap on a Booking enlarges its day and shows its details; a second tap closes them.
function toggleBooking(id, key) {
  const wasOpen = state.open === id && state.selected === key;
  state.picked.set(dayKey(state.days[0].date), key);
  state.selected = key;
  state.open = wasOpen ? null : id;
  showSelection();
}

function button(text, handler) {
  const node = el("button", null, text);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function bookingItem(booking, key) {
  // One person: their colour. Shared: a plain card, with a coloured dot for each.
  const item = el("li", `booking ${booking.members.length === 1 ? colorClass(booking.members[0]) : "shared"}`);
  item.dataset.id = String(booking.id);
  const opener = button("", () => toggleBooking(booking.id, key));
  opener.className = "opener";
  const when = el("span", "when");
  const text = whenText(booking);
  const cut = isWholeDay(booking) ? text.length : booking.time.length;
  when.append(el("span", "from", text.slice(0, cut)), el("span", "rest", text.slice(cut)));
  const dots = el("span", "dots");
  dots.setAttribute("aria-hidden", "true");
  for (const name of booking.members) dots.append(el("span", `dot ${colorClass(name)}`, name.slice(0, 1)));
  opener.append(when, " ", el("span", "things", booking.things.join(", ")), " ", el("span", "title", booking.title),
    " ", dots);
  const people = `With ${booking.members.join(", ")}.` +
    (booking.things.length ? ` Things: ${booking.things.join(", ")}.` : "") +
    ` Made by ${booking.made_by}.`;
  const details = el("div", "details");
  details.append(el("p", "people", people));
  item.append(opener, details);

  const actions = el("div", "actions");
  const itemMessage = el("p", "item-message");
  itemMessage.setAttribute("role", "status");
  const editForm = editFormFor(booking);
  const amMember = booking.members.includes(state.me);
  const amMaker = booking.made_by === state.me;

  if (amMember || amMaker) {
    const edit = button("Edit", () => {
      editForm.hidden = false;
    });
    const cancel = button("Cancel booking", () => cancelBooking(booking, itemMessage, cancel));
    cancel.className = "danger";
    actions.append(edit, cancel);
  }
  if (amMember) {
    const dropOut = button("Drop out", () => dropOutOf(booking, itemMessage, dropOut));
    actions.append(dropOut);
  }
  details.append(actions, itemMessage, editForm);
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

// The edit form of one booking. Its fields start with the booking's own values (so reset() brings them back),
// or with what was typed last time if the form was open when the page reloaded.
function editFormFor(booking) {
  const draft = state.drafts.get(booking.id);
  const form = el("form", "edit-form");
  form.hidden = !draft;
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

  const memberChecks = new Set(booking.members);
  const thingChecks = new Set(booking.things);
  if (draft) {
    form.elements.date.value = draft.date;
    form.elements.time.value = draft.time;
    form.elements.duration.value = draft.duration;
    form.elements.title.value = draft.title;
    whole.checked = draft.whole;
    memberChecks.clear();
    thingChecks.clear();
    draft.members.forEach((name) => memberChecks.add(name));
    draft.things.forEach((name) => thingChecks.add(name));
  }
  renderChoices(members.querySelector(".choices"), [...new Set([...state.members, ...booking.members])],
    memberChecks, new Set(state.members));
  renderChoices(things.querySelector(".choices"), [...new Set([...state.things, ...booking.things])],
    thingChecks, new Set(state.things));
  fixWholeDayFields(form, whole.checked);

  const message = el("p", "form-message");
  message.setAttribute("role", "status");
  const save = el("button", null, "Save changes");
  save.type = "submit";
  const close = button("Cancel edit", () => {
    state.drafts.delete(booking.id);
    form.reset();
    form.saved = null;
    fixWholeDayFields(form, form.elements.whole_day.checked);
    form.hidden = true;
  });
  form.append(save, close, message);

  whole.addEventListener("change", () => setWholeDay(form, whole.checked));
  form.addEventListener("change", () => {
    delete form.dataset.warned;  // a change of ticks or fields means the warning is asked again
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    guard(save, () => saveEdit(booking, form));
  });
  return form;
}

// Only changed fields are sent. A removed Member or Thing that is still in a Booking is left out of a change
// to its members or things, which takes it off the Booking: the page says so before the second save.
async function saveEdit(booking, form) {
  const message = form.querySelector(".form-message");
  message.textContent = "";
  if ((await checkSession()) !== "ok") return;
  const wholeDay = form.elements.whole_day.checked;
  const time = wholeDay ? WHOLE_DAY_TIME : form.elements.time.value;
  const duration = wholeDay ? WHOLE_DAY_MINUTES : durationOf(form);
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
  const removedMembers = changes.members ? booking.members.filter((name) => !state.members.includes(name)) : [];
  const removedThings = changes.things ? booking.things.filter((name) => !state.things.includes(name)) : [];
  const dropped = [...removedMembers, ...removedThings];
  if (dropped.length > 0 && form.dataset.warned !== "yes") {
    form.dataset.warned = "yes";
    message.textContent = `${dropped.join(", ")} ${dropped.length === 1 ? "was" : "were"} removed from the family. ` +
      "Saving will take them off this booking. Save changes again to confirm.";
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
  state.drafts.delete(booking.id);
  form.hidden = true;
  if (changes.date) state.selected = changes.date;  // follow a moved Booking when its day is in this week
  await loadWeek();
}

async function cancelBooking(booking, message, control) {
  await guard(control, async () => {
    if ((await checkSession()) !== "ok") return;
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
    state.drafts.delete(booking.id);
    await loadWeek();
  });
}

async function dropOutOf(booking, message, control) {
  await guard(control, async () => {
    if ((await checkSession()) !== "ok") return;
    const reply = await call("POST", `/bookings/${booking.id}/drop-out`);
    if (reply.status === 401) {
      showSignIn(SESSION_ENDED);
      return;
    }
    if (!reply.ok) {
      message.textContent = await reasonFrom(reply);
      return;
    }
    state.drafts.delete(booking.id);
    await loadWeek();
  });
}

async function loadNotices(session = state.session) {
  const reply = await call("GET", "/notices");
  if (session !== state.session) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    say(await reasonFrom(reply));
    return;
  }
  const notices = await reply.json();
  const unread = notices.filter((notice) => !notice.read).length;
  $("notices-count").textContent = `${unread} unread`;
  $("unread-jump").textContent = `${unread} new ${unread === 1 ? "notice" : "notices"}`;
  $("unread-jump").hidden = unread === 0;
  $("notice-list").replaceChildren(...notices.map(noticeItem));
}

function noticeItem(notice) {
  const item = el("li", notice.read ? "read" : "unread");
  item.append(el("span", "text", notice.text), " ", el("span", "note", notice.read ? "Read" : "Unread"));
  if (!notice.read) {
    const mark = button("Mark as read", () => guard(mark, async () => {
      if ((await checkSession()) !== "ok") return;
      const reply = await call("POST", "/notices/read", { ids: [notice.id] });
      if (reply.status === 401) {
        showSignIn(SESSION_ENDED);
        return;
      }
      if (!reply.ok) {
        say(await reasonFrom(reply));
        return;
      }
      await loadNotices();
    }));
    item.append(mark);
  }
  return item;
}

$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  guard(form.querySelector("button[type=submit]"), async () => {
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
});

$("sign-out").addEventListener("click", () => guard($("sign-out"), async () => {
  const reply = await call("POST", "/logout");
  if (!reply.ok) {
    say(await reasonFrom(reply));
    return;
  }
  showSignIn("Signed out.");
}));

$("unread-jump").addEventListener("click", () => {
  $("notices").open = true;
  $("notices").scrollIntoView();
  $("notices").querySelector("summary").focus({ preventScroll: true });
});

$("previous-week").addEventListener("click", () => goToWeek(addDays(state.weekStart, -7), false));
$("next-week").addEventListener("click", () => goToWeek(addDays(state.weekStart, 7), false));
$("this-week").addEventListener("click", () => goToWeek(mondayOf(new Date()), true));

$("toggle-new").addEventListener("click", (event) => {
  const section = $("new-section");
  section.hidden = !section.hidden;
  event.currentTarget.setAttribute("aria-expanded", String(!section.hidden));
  if (!section.hidden) {
    const date = $("new-booking").elements.date;
    if (!date.value) date.value = state.selected || "";  // starts on the day being looked at
    section.scrollIntoView({ block: "nearest" });
  }
});

$("only-mine").addEventListener("change", (event) => {
  state.onlyMine = event.target.checked;
  captureDrafts();
  renderWeek();
});

const newForm = $("new-booking");
newForm.elements.whole_day.addEventListener("change", (event) => setWholeDay(newForm, event.target.checked));
newForm.addEventListener("submit", (event) => {
  event.preventDefault();
  guard(newForm.querySelector("button[type=submit]"), async () => {
    const message = newForm.querySelector(".form-message");
    message.textContent = "";
    message.classList.remove("done");
    if ((await checkSession()) !== "ok") return;
    const wholeDay = newForm.elements.whole_day.checked;
    const body = {
      date: newForm.elements.date.value,
      time: wholeDay ? WHOLE_DAY_TIME : newForm.elements.time.value,
      duration: wholeDay ? WHOLE_DAY_MINUTES : durationOf(newForm),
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
    newForm.saved = null;
    setWholeDay(newForm, false);
    state.newChoicesReady = false;
    renderNewBookingChoices(true);
    state.selected = body.date;
    await loadWeek();
    message.classList.add("done");
    message.textContent = `Booked '${body.title}'.`;
  });
});

// The command box. A command gets either an answer, or a proposal that changes nothing until Confirm.
const COMMAND_CONTROLS = ["command-send", "command-confirm", "command-cancel", "talk"];

// Forgets the typed command, its reply and any proposal: used on sign-out and when another Member signs in.
function clearCommand() {
  state.proposal = null;
  state.spoken = false;
  stopSpeaking();
  $("command-form").elements.text.value = "";
  $("command-reply").textContent = "";
  $("command-understood").textContent = "";
  $("command-proposal").hidden = true;
}

// A reply to a command: shown, and read aloud when the command was spoken.
function showCommandMessage(message) {
  $("command-reply").textContent = message;
  if (state.spoken) speakReply(message);
}

// A message about the page or the microphone, not a reply: shown only.
function showNotice(message) {
  $("command-reply").textContent = message;
}

function showProposal(proposal) {
  state.proposal = proposal.id;
  $("command-reply").textContent = "";
  const understood = `${proposal.understood} Nothing changes until you confirm.`;
  $("command-understood").textContent = understood;
  $("command-proposal").hidden = false;
  $("voice-hint").hidden = !talk.mode;
  if (state.spoken) speakReply(talk.mode ? `${understood} ${$("voice-hint").textContent}` : understood);
}

// Replies are read aloud only with a voice on this device (localService). Any other voice would send the text,
// with the names in it, to a remote service, so without a local voice replies are shown only. Of the local ones,
// a downloaded better voice or a known natural one is taken before whichever the device lists first.
const BETTER_VOICE = /premium|enhanced|natural/i;
const NATURAL_VOICES = /^(samantha|ava|zoe|serena|daniel|karen|moira)\b/i;

function localVoice() {
  if (!("speechSynthesis" in window)) return null;
  const local = window.speechSynthesis.getVoices().filter((voice) => voice.localService === true);
  const english = local.filter((voice) => /^en/i.test(voice.lang));
  return english.find((voice) => BETTER_VOICE.test(`${voice.name} ${voice.voiceURI}`)) ||
    english.find((voice) => NATURAL_VOICES.test(voice.name)) || english[0] || local[0] || null;
}

// iOS drops, without a word, all speech until speak() has once been called inside a tap. So every tap of the
// microphone or Send says nothing, whether or not the voices have loaded yet; the empty text goes nowhere.
function primeSpeech() {
  if (!("speechSynthesis" in window)) return;
  const silence = new SpeechSynthesisUtterance("");
  silence.volume = 0;
  window.speechSynthesis.speak(silence);
}

// The laptop's own voice (Kokoro) is used when it has one; the device's voice stands in when it has not, or fails.
function speakReply(text) {
  if (state.muted) return;
  stopSpeaking();
  spokenLength = text.length;
  if (!laptop.available || !talk.audio) {
    speakOnDevice(text);
    return;
  }
  const turn = laptop.turn;
  laptop.pending = playFromLaptop(text, turn).then((played) => {
    laptop.pending = null;
    if (!played && turn === laptop.turn) speakOnDevice(text);
  });
}

// Played through the audio context that a tap has already unlocked. False: it could not be, say it another way.
async function playFromLaptop(text, turn) {
  try {
    if (talk.audio.state !== "running") talk.audio.resume().catch(() => {});
    const reply = await fetch("/speech", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!reply.ok) return false;
    const sound = await talk.audio.decodeAudioData(await reply.arrayBuffer());
    if (turn !== laptop.turn) return true;  // skipped or muted while it was being made
    if (talk.audio.state !== "running") return false;
    const source = talk.audio.createBufferSource();
    source.buffer = sound;
    source.connect(talk.audio.destination);
    await new Promise((resolve) => {
      laptop.stop = () => {
        source.stop();
        resolve();
      };
      source.addEventListener("ended", resolve);
      setTimeout(resolve, 2000 + 1000 * sound.duration);
      source.start();
    });
    laptop.stop = null;
    return true;
  } catch (error) {
    return false;
  }
}

async function findLaptopVoice() {
  const session = state.session;
  const reply = await call("GET", "/speech");
  if (session !== state.session || reply.status !== 200) return;
  laptop.available = (await reply.json()).available;
  updateSpeechNote();
}

function speakOnDevice(text) {
  const voice = localVoice();
  if (!voice) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.voice = voice;
  utterance.lang = voice.lang;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

// Ends when nothing is being read aloud, so that a reply is never heard as the Member's answer. Some browsers never
// say they have finished, so after far longer than the reading takes, it is cut off.
async function speechDone() {
  if (laptop.pending) await laptop.pending;
  if (!("speechSynthesis" in window)) return;
  const synthesis = window.speechSynthesis;
  if (!localVoice() || state.muted) {
    synthesis.cancel();
    return;
  }
  const until = Date.now() + 5000 + 120 * spokenLength;
  let quiet = 0;  // checks in a row: the last of the sound has died away too
  while (Date.now() < until) {
    await new Promise((resolve) => setTimeout(resolve, LEVEL_EVERY_MS));
    quiet = synthesis.speaking || synthesis.pending ? 0 : quiet + 1;
    if (quiet >= 3) return;
  }
  synthesis.cancel();
}

let spokenLength = 0;

const laptop = { available: false, turn: 0, pending: null, stop: null };

function stopSpeaking() {
  laptop.turn += 1;
  if (laptop.stop) laptop.stop();
  laptop.stop = null;
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
}

function updateSpeechNote() {
  $("speech-note").hidden = laptop.available || localVoice() !== null;
}

function setMuted(muted) {
  state.muted = muted;
  const button = $("mute-replies");
  button.setAttribute("aria-pressed", String(muted));
  button.textContent = muted ? "Unmute replies" : "Mute replies";
  if (muted) stopSpeaking();
}

$("mute-replies").addEventListener("click", () => setMuted(!state.muted));
if ("speechSynthesis" in window) window.speechSynthesis.onvoiceschanged = updateSpeechNote;

// Every command control is off while one request is in flight, so nothing is sent twice.
async function whileCommandBusy(action) {
  // In voice mode the microphone button's state follows the turn (setPhase).
  const controls = COMMAND_CONTROLS.filter((id) => id !== "talk" || !talk.mode).map((id) => $(id));
  controls.forEach((control) => { control.disabled = true; });
  try {
    return await action();
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
}

// What a Member can say to a waiting proposal. Only these exact words confirm or cancel; anything else changes it.
const YES_WORDS = new Set(["yes", "yes please", "yes confirm", "confirm", "confirm it", "confirmed", "go ahead",
  "do it", "yes do it", "book it", "yes book it"]);
const NO_WORDS = new Set(["no", "no thanks", "no cancel", "cancel", "cancel it", "never mind", "nevermind", "discard"]);
// What the speech model tends to hear in noise, and sounds that say nothing.
const NOISE_WORDS = new Set(["", "you", "thank you", "thanks", "thanks for watching", "thank you for watching", "bye",
  "um", "uh", "hmm", "mm", "ok", "okay"]);

function plainWords(text) {
  return text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

function hideProposal() {
  state.proposal = null;
  $("command-proposal").hidden = true;
}

// Sends what is in the box, as a new command or as a correction to a waiting proposal.
async function sendCommand(corrects) {
  const session = state.session;
  // A new command replaces the old proposal, which then cannot be confirmed from this page. A correction leaves it
  // waiting until there is a new one.
  if (!corrects) hideProposal();
  // The box is emptied as soon as the command is sent.
  const box = $("command-form").elements.text;
  const text = box.value;
  box.value = "";
  const reply = await call("POST", "/commands", corrects ? { text, proposal: corrects } : { text });
  if (session !== state.session) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    if (reply.status === 404) hideProposal();  // the proposal being corrected is gone
    // A typed command that never got through comes back, to be sent again. A spoken one is said again.
    else if (!box.value && !talk.mode) box.value = text;
    showCommandMessage(await reasonFrom(reply));
    return;
  }
  const body = await reply.json();
  if (body.proposal) {
    showProposal(body.proposal);
    return;
  }
  if (!corrects) hideProposal();
  showCommandMessage(body.answer);
}

async function confirmProposal() {
  const id = state.proposal;
  const session = state.session;
  const reply = await call("POST", `/commands/${encodeURIComponent(id)}/confirm`);
  if (session !== state.session) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  hideProposal();  // used, refused or expired: a proposal is only ever confirmed once
  if (!reply.ok) {
    showCommandMessage(await reasonFrom(reply));
    return;
  }
  showCommandMessage((await reply.json()).answer);
  await loadWeek();
}

async function cancelProposal() {
  const id = state.proposal;
  const session = state.session;
  const reply = await call("POST", `/commands/${encodeURIComponent(id)}/cancel`);
  if (session !== state.session) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  hideProposal();
  showCommandMessage(reply.ok ? (await reply.json()).answer : await reasonFrom(reply));
}

// Acts on spoken words that are in the box. A yes counts only for the proposal that was showing when the Member
// began to speak.
async function answerSpoken(heardFor) {
  const box = $("command-form").elements.text;
  const words = plainWords(box.value);
  if (!state.proposal) return sendCommand(null);
  if (!YES_WORDS.has(words) && !NO_WORDS.has(words)) return sendCommand(state.proposal);
  box.value = "";
  if (NO_WORDS.has(words)) return cancelProposal();
  if (state.proposal === heardFor) return confirmProposal();
}

$("command-form").addEventListener("submit", (event) => {
  event.preventDefault();
  primeSpeech();  // inside the tap that sent it
  state.spoken = false;  // a typed command's replies are shown, not read
  whileCommandBusy(() => sendCommand(null));
});

// Enter sends; Shift+Enter starts a new line.
$("command-form").elements.text.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!$("command-send").disabled) $("command-form").requestSubmit($("command-send"));
});

// Confirm and Cancel work in voice mode too: what was being recorded is dropped, and listening starts again.
function tapProposal(action) {
  if (!state.proposal) return;
  if (!talk.mode) {
    whileCommandBusy(action);
    return;
  }
  dropRecording();
  stopSpeaking();
  state.spoken = true;
  takeTurn(() => whileCommandBusy(action));
}

$("command-confirm").addEventListener("click", () => tapProposal(confirmProposal));
$("command-cancel").addEventListener("click", () => tapProposal(cancelProposal));

// Voice mode: tap the microphone to enter it, "End voice mode" to leave. Each turn is one recording, and however it
// ends (a pause of 2 seconds, a tap, 60 seconds) what was said is sent: nothing waits for Send. The reply is read out,
// refusals and failures too, and only then is the next turn recorded. A proposal can be answered or corrected by voice.
const MAX_TALK_MS = 60000;  // the laptop takes at most 60 seconds of recording
const NOT_SECURE = "Talking needs the secure (https) address of this app. Type the command instead.";
const NO_RECORDER = "This browser cannot record here. Type the command instead.";
const MIC_BLOCKED = "The microphone is blocked for this site. Allow it in the browser settings, then tap the microphone again, " +
  "or type the command.";
const NO_MIC = "No microphone was found on this device. Type the command instead.";
const MIC_FAILED = "The microphone could not be opened. Type the command instead.";
const SILENCE_MS = 2000;  // this long without speech, after some, sends the command
const LEVEL_EVERY_MS = 100;
const BARS = 32;
const SPEECH_MIN = 0.015;  // loudness (RMS, full scale 1): below this is never speech
const NO_LEVEL_MS = 3000;  // no sound measured for this long: a pause cannot be heard on this device
const MAX_FAILURES = 3;  // recordings in a row that could not be read end voice mode
const STATUS = {
  starting: "Starting the microphone…",
  listening: "Listening. Pause to send.",
  deaf: "Listening. Tap Send now when you have finished.",
  working: "Working on it…",
  speaking: "Replying. Tap to skip.",
};
const MAIN_BUTTON = { starting: "Send now", listening: "Send now", deaf: "Send now", working: "Send now",
  speaking: "Skip reply" };
const IDLE_MS = 30000;  // this long with nothing to act on ends voice mode
const IDLE_ENDED = "Voice mode ended because nothing was said. Tap the microphone to start again.";
const talk = { mode: false, turn: 0, phase: null, idleSince: 0, failures: 0, recorder: null, stream: null,
  timer: null, starting: false, audio: null, source: null, meter: null };

function talkButton() {
  return $("talk");
}

// Turns voice mode on or off, with the buttons, status and bars that show it.
function setVoiceMode(on) {
  talk.mode = on;
  $("command-form").classList.toggle("recording", on);
  $("voice-bars").replaceChildren(...(on ? Array.from({ length: BARS }, () => el("span")) : []));
  $("voice-hint").hidden = !on;
  setPhase(on ? "starting" : null);
}

// What voice mode is doing now, in words and on the main button.
function setPhase(phase) {
  talk.phase = phase;
  const button = talkButton();
  const label = phase ? MAIN_BUTTON[phase] : "Talk";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.disabled = phase === "working" || phase === "starting";
  $("command-form").dataset.phase = phase || "";
  $("voice-status").textContent = phase ? STATUS[phase] : "";
}

// The newest level enters on the right and the earlier ones move left. With reduced motion nothing travels: bars
// light up from the left as far as the level reaches.
function showLevel(level, floor) {
  const bars = $("voice-bars").children;
  if (!bars.length) return;
  // A steady hum is taken off, so a quiet room lies flat.
  const loudness = Math.min(1, Math.sqrt(Math.max(0, level - Math.min(floor, SPEECH_MIN)) / 0.2));
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    [...bars].forEach((bar, index) => {
      bar.style.height = "";
      bar.classList.toggle("lit", index < Math.round(loudness * bars.length));
    });
    return;
  }
  for (let index = 0; index < bars.length - 1; index += 1) bars[index].style.height = bars[index + 1].style.height;
  bars[bars.length - 1].style.height = `${3 + Math.round(loudness * 29)}px`;
}

// The first type this browser records, preferring what the laptop's model reads best. Empty means the browser's own.
function recordingType() {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") return "";
  return ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((type) => MediaRecorder.isTypeSupported(type)) || "";
}

// Made inside the tap, because iOS starts audio only there. Without it, recording still works and is stopped by tap.
function primeAudio() {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (!Context) return;
  try {
    if (!talk.audio) talk.audio = new Context();
    if (talk.audio.state !== "running") talk.audio.resume().catch(() => {});
  } catch (error) {
    talk.audio = null;
  }
}

// Watches how loud the microphone is. Speech is what stands out both from the quietest the room has been and from
// nothing much: a phone turns its gain up in a noisy room, so no fixed loudness means speech.
function watchForSilence(stream, silent) {
  if (!talk.audio) {
    setPhase("deaf");
    return;
  }
  let analyser;
  try {
    if (talk.audio.state !== "running") talk.audio.resume().catch(() => {});  // iOS pauses it between turns
    talk.source = talk.audio.createMediaStreamSource(stream);
    analyser = talk.audio.createAnalyser();
    analyser.fftSize = 2048;
    talk.source.connect(analyser);
  } catch (error) {
    setPhase("deaf");
    return;
  }
  const samples = new Float32Array(analyser.fftSize);
  const started = Date.now();
  let floor = null;
  let windowFilled = false;
  let peak = 0;  // the loudest lately
  let loud = 0;  // samples in a row: a single knock is not speech
  let lastSpeech = null;
  talk.meter = setInterval(() => {
    analyser.getFloatTimeDomainData(samples);
    const level = Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);
    if (floor === null) {
      if (level === 0) {  // the microphone has not started yet, or the browser gives no levels
        if (Date.now() - started >= NO_LEVEL_MS && talk.phase === "listening") setPhase("deaf");
        return;
      }
      // The first reading may be of a window only partly filled: too low a floor would make a steady hum look loud.
      if (!windowFilled) {
        windowFilled = true;
        return;
      }
      floor = level;
      if (talk.phase === "deaf") setPhase("listening");
    }
    floor = level < floor ? level : floor + (level - floor) * 0.01;
    peak = Math.max(level, peak * 0.995);
    showLevel(level, floor);
    const threshold = Math.max(SPEECH_MIN, floor * 2.5, Math.min(peak, 0.3) * 0.25);
    loud = level > threshold ? loud + 1 : 0;
    // Someone who speaks the moment the microphone opens stands out only once the quiet after it arrives.
    if (loud >= 2 || (lastSpeech === null && peak > Math.max(SPEECH_MIN * 2, floor * 4))) {
      lastSpeech = Date.now();
    } else if (lastSpeech !== null && Date.now() - lastSpeech >= SILENCE_MS) {
      silent();
    } else if (lastSpeech === null && peak < SPEECH_MIN * 2 && Date.now() - talk.idleSince >= IDLE_MS) {
      endIdle();  // real quiet: any sound that might be speech is kept, and sent at 60 seconds at the latest
    }
  }, LEVEL_EVERY_MS);
}

function stopWatching() {
  clearInterval(talk.meter);
  talk.meter = null;
  if (talk.source) talk.source.disconnect();
  talk.source = null;
}

// The microphone is released at once after a recording, on sign-out and when the page is left.
function releaseMicrophone() {
  if (talk.stream) talk.stream.getTracks().forEach((track) => track.stop());
  talk.stream = null;
}

function microphoneProblem(error) {
  const name = error && error.name;
  if (name === "NotAllowedError" || name === "SecurityError") return MIC_BLOCKED;
  if (name === "NotFoundError" || name === "OverconstrainedError") return NO_MIC;
  return MIC_FAILED;
}

// Voice mode cannot go on: it ends, and the reason is shown and read out.
function endVoiceMode(message) {
  leaveVoiceMode();
  showNotice(message);
  speakReply(message);
}

function endIdle() {
  endVoiceMode(IDLE_ENDED);
}

// Records one turn of voice mode.
async function listen() {
  if (!talk.mode || talk.starting || (talk.recorder && talk.recorder.state === "recording")) return;
  const session = state.session;
  const turn = talk.turn;
  const stale = () => session !== state.session || turn !== talk.turn || !talk.mode;
  talk.starting = true;
  setPhase("starting");
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    talk.starting = false;
    if (!stale()) endVoiceMode(microphoneProblem(error));
    return;
  }
  talk.starting = false;
  if (stale()) {  // left, or signed out, while the browser asked for the microphone
    stream.getTracks().forEach((track) => track.stop());
    if (talk.mode) listen();
    return;
  }
  const type = recordingType();
  const chunks = [];
  let recorder;
  try {
    recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data && event.data.size > 0) chunks.push(event.data);
    });
    recorder.start();
  } catch (error) {  // a browser may refuse to start a recorder even when it exists
    stream.getTracks().forEach((track) => track.stop());
    endVoiceMode(NO_RECORDER);
    return;
  }
  const heardFor = state.proposal;
  recorder.addEventListener("stop", () => {
    if (talk.recorder !== recorder) return;  // dropped
    talk.recorder = null;
    stopWatching();
    releaseMicrophone();
    const blob = new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" });
    sendRecording(blob, turn, heardFor);
  });
  talk.stream = stream;
  talk.recorder = recorder;
  setPhase("listening");
  watchForSilence(stream, stopTalking);
  talk.timer = setTimeout(stopTalking, MAX_TALK_MS);
}

// Ends the turn's recording, which sends it.
function stopTalking() {
  stopWatching();
  clearTimeout(talk.timer);
  talk.timer = null;
  if (talk.recorder && talk.recorder.state === "recording") {
    setPhase("working");
    talk.recorder.stop();
  }
}

// Stops the recording in progress and throws it away.
function dropRecording() {
  const recorder = talk.recorder;
  talk.recorder = null;
  stopWatching();
  clearTimeout(talk.timer);
  talk.timer = null;
  if (recorder && recorder.state === "recording") recorder.stop();
  releaseMicrophone();
}

function enterVoiceMode() {
  if (!window.isSecureContext) {
    showNotice(NOT_SECURE);
    return;
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function" ||
      typeof MediaRecorder === "undefined") {
    showNotice(NO_RECORDER);
    return;
  }
  stopSpeaking();
  talk.turn += 1;
  talk.idleSince = Date.now();
  talk.failures = 0;
  setVoiceMode(true);
  showNotice("");
  listen();
}

// Releases the microphone and throws away anything being recorded. A reply still on its way is shown, not read.
function leaveVoiceMode() {
  talk.turn += 1;
  state.spoken = false;
  setVoiceMode(false);
  dropRecording();
}

// Stops and throws away a recording in progress: used on sign-out and when the page is left.
function abandonTalking() {
  leaveVoiceMode();
  stopSpeaking();
}

// One thing done in voice mode: do it, let the reply be read out, then listen again.
async function takeTurn(action) {
  talk.turn += 1;
  const turn = talk.turn;
  const stale = () => turn !== talk.turn || !talk.mode;
  setPhase("working");
  try {
    await action();
  } catch (error) {
    if (!stale()) showCommandMessage("Something went wrong. Check the week before saying it again.");
  }
  if (stale()) return;
  setPhase("speaking");
  await speechDone();
  if (stale()) return;
  talk.idleSince = Date.now();
  listen();
}

async function transcribe(blob) {
  try {
    const reply = await fetch("/transcribe", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": blob.type },
      body: blob,
    });
    const body = await reply.json().catch(() => ({}));
    return { ok: reply.ok, status: reply.status, json: async () => body };
  } catch (error) {
    return { ok: false, status: 0, json: async () => ({}) };
  }
}

async function sendRecording(blob, turn, heardFor) {
  const session = state.session;
  const stale = () => session !== state.session || turn !== talk.turn || !talk.mode;
  setPhase("working");
  const reply = await whileCommandBusy(() => transcribe(blob));
  if (stale()) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    const reason = await reasonFrom(reply);
    state.spoken = true;
    talk.failures += 1;
    if (talk.failures >= MAX_FAILURES) endVoiceMode(reason);
    else await takeTurn(async () => showCommandMessage(reason));
    return;
  }
  talk.failures = 0;
  const text = String((await reply.json()).text || "").trim();
  const words = plainWords(text);
  // Noise, or a yes or no with nothing waiting for it: keep listening, without putting off the time-out.
  if (NOISE_WORDS.has(words) || (!state.proposal && (YES_WORDS.has(words) || NO_WORDS.has(words)))) {
    if (Date.now() - talk.idleSince >= IDLE_MS) endIdle();
    else listen();
    return;
  }
  $("command-form").elements.text.value = text;
  state.spoken = true;
  await takeTurn(() => whileCommandBusy(() => answerSpoken(heardFor)));
}

// The microphone button enters voice mode; in it, it sends what has been said, or skips the reply being read.
talkButton().addEventListener("click", () => {
  primeSpeech();  // inside the tap, for iOS
  primeAudio();
  if (!talk.mode) enterVoiceMode();
  else if (talk.phase === "speaking") stopSpeaking();
  else stopTalking();
});

$("voice-exit").addEventListener("click", () => {
  abandonTalking();
  showNotice("");
  talkButton().focus();
});

window.addEventListener("pagehide", abandonTalking);

window.addEventListener("focus", refreshWhenBackInView);
document.addEventListener("visibilitychange", () => {
  // A page hidden while recording stops and throws away the recording, and releases the microphone.
  if (document.hidden) {
    abandonTalking();
  } else {
    refreshWhenBackInView();
  }
});

// Start: a browser that is already signed in opens on this week; otherwise the sign-in form is shown.
(async function start() {
  const reply = await call("GET", "/me");
  if (reply.status === 200) {
    const me = await reply.json();
    state.weekStart = mondayOf(new Date());
    enterApp(me.member);
  } else if (reply.status === 0) {
    showSignIn(NETWORK_DOWN);
  } else {
    showSignIn("");
  }
})();
