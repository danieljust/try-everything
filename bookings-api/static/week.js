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
  nextSpoken: false,  // set just before a transcript is sent, so the command it makes is marked spoken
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

  const [bookingReplies, memberReply, thingReply] = await Promise.all([
    Promise.all(days.map((day) => call("GET", `/bookings?date=${dayKey(day)}`))),
    call("GET", "/members"),
    call("GET", "/things"),
  ]);
  if (ticket !== state.ticket || session !== state.session) return "stop";
  const replies = [...bookingReplies, memberReply, thingReply];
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
  const lists = await Promise.all(bookingReplies.map((reply) => reply.json()));
  state.days = days.map((day, index) => ({ date: day, bookings: lists[index] }));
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
  state.nextSpoken = false;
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
  if (state.spoken) speakReply(understood);
}

// Replies are read aloud only with a voice on this device (localService). Any other voice would send the text,
// with the names in it, to a remote service, so without a local voice replies are shown only.
function localVoice() {
  if (!("speechSynthesis" in window)) return null;
  const local = window.speechSynthesis.getVoices().filter((voice) => voice.localService === true);
  return local.find((voice) => /^en/i.test(voice.lang)) || local[0] || null;
}

// iOS lets speech start only inside a tap, so the first tap of Talk or Send says nothing, to unlock it for later replies.
function primeSpeech() {
  if (!localVoice()) return;
  const silence = new SpeechSynthesisUtterance("");
  silence.volume = 0;
  window.speechSynthesis.speak(silence);
}

function speakReply(text) {
  const voice = localVoice();
  if (!voice || state.muted) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.voice = voice;
  utterance.lang = voice.lang;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

function stopSpeaking() {
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
}

function updateSpeechNote() {
  $("speech-note").hidden = localVoice() !== null;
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
  const controls = COMMAND_CONTROLS.map((id) => $(id));
  controls.forEach((control) => { control.disabled = true; });
  try {
    return await action();
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
}

$("command-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  primeSpeech();  // inside the tap that sent it
  // A transcript from Talk is marked spoken; a typed command is not, and a new command sets this afresh.
  state.spoken = state.nextSpoken;
  state.nextSpoken = false;
  whileCommandBusy(async () => {
    const session = state.session;
    // A new command replaces the old proposal, which then cannot be confirmed from this page.
    state.proposal = null;
    $("command-proposal").hidden = true;
    const reply = await call("POST", "/commands", { text: form.elements.text.value });
    if (session !== state.session) return;
    if (reply.status === 401) {
      showSignIn(SESSION_ENDED);
      return;
    }
    if (!reply.ok) {
      showCommandMessage(await reasonFrom(reply));
      return;
    }
    const body = await reply.json();
    if (!body.refused) form.elements.text.value = "";  // a refusal keeps what was typed, to be fixed and sent again
    if (body.proposal) {
      showProposal(body.proposal);
      return;
    }
    state.proposal = null;
    $("command-proposal").hidden = true;
    showCommandMessage(body.answer);
  });
});

$("command-confirm").addEventListener("click", () => {
  const id = state.proposal;
  if (!id) return;
  whileCommandBusy(async () => {
    const session = state.session;
    const reply = await call("POST", `/commands/${encodeURIComponent(id)}/confirm`);
    if (session !== state.session) return;
    if (reply.status === 401) {
      showSignIn(SESSION_ENDED);
      return;
    }
    state.proposal = null;  // used, refused or expired: a proposal is only ever confirmed once
    $("command-proposal").hidden = true;
    if (!reply.ok) {
      showCommandMessage(await reasonFrom(reply));
      return;
    }
    showCommandMessage((await reply.json()).answer);
    await loadWeek();
  });
});

$("command-cancel").addEventListener("click", () => {
  const id = state.proposal;
  if (!id) return;
  whileCommandBusy(async () => {
    const session = state.session;
    const reply = await call("POST", `/commands/${encodeURIComponent(id)}/cancel`);
    if (session !== state.session) return;
    if (reply.status === 401) {
      showSignIn(SESSION_ENDED);
      return;
    }
    state.proposal = null;
    $("command-proposal").hidden = true;
    showCommandMessage(reply.ok ? (await reply.json()).answer : await reasonFrom(reply));
  });
});

// Talk: tap to start, tap to stop. The recording goes to the laptop, which turns it into text; the text goes into the
// command box and through the same flow as typed commands, so a proposal still waits for Confirm.
const MAX_TALK_MS = 60000;  // the laptop takes at most 60 seconds of recording
const NOT_SECURE = "Talking needs the secure (https) address of this app. Type the command instead.";
const NO_RECORDER = "This browser cannot record here. Type the command instead.";
const MIC_BLOCKED = "The microphone is blocked for this site. Allow it in the browser settings, then tap Talk again, " +
  "or type the command.";
const NO_MIC = "No microphone was found on this device. Type the command instead.";
const MIC_FAILED = "The microphone could not be opened. Type the command instead.";
const NOTHING_HEARD = "Nothing was heard. Tap Talk and speak again.";
const talk = { recorder: null, stream: null, chunks: [], timer: null, starting: false, discard: false, type: "" };

function talkButton() {
  return $("talk");
}

function setTalkButton(recording) {
  const button = talkButton();
  button.textContent = recording ? "Stop talking" : "Talk";
  button.setAttribute("aria-pressed", String(recording));
}

// The first type this browser records, preferring what the laptop's model reads best. Empty means the browser's own.
function recordingType() {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") return "";
  return ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((type) => MediaRecorder.isTypeSupported(type)) || "";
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

async function startTalking() {
  if (talk.recorder || talk.starting) return;
  if (!window.isSecureContext) {
    showNotice(NOT_SECURE);
    return;
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function" ||
      typeof MediaRecorder === "undefined") {
    showNotice(NO_RECORDER);
    return;
  }
  const session = state.session;
  talk.starting = true;
  talkButton().disabled = true;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    talk.starting = false;
    talkButton().disabled = false;
    showNotice(microphoneProblem(error));
    return;
  }
  talk.starting = false;
  talkButton().disabled = false;
  if (session !== state.session) {  // signed out while the browser asked for the microphone
    stream.getTracks().forEach((track) => track.stop());
    return;
  }
  const type = recordingType();
  let recorder;
  try {
    recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    showNotice(NO_RECORDER);
    return;
  }
  recorder.addEventListener("dataavailable", (event) => {
    if (event.data && event.data.size > 0) talk.chunks.push(event.data);
  });
  recorder.addEventListener("stop", finishTalking);
  try {
    recorder.start();
  } catch (error) {  // a browser may refuse to start a recorder even when it exists
    stream.getTracks().forEach((track) => track.stop());
    showNotice(NO_RECORDER);
    return;
  }
  talk.stream = stream;
  talk.recorder = recorder;
  talk.chunks = [];
  talk.type = type;
  talk.discard = false;
  setTalkButton(true);
  showNotice("Listening. Tap Stop talking when you are done.");
  talk.timer = setTimeout(() => {
    showNotice("Recording stopped at 60 seconds.");
    stopTalking();
  }, MAX_TALK_MS);
}

function stopTalking() {
  clearTimeout(talk.timer);
  talk.timer = null;
  if (talk.recorder && talk.recorder.state === "recording") talk.recorder.stop();
}

// The recorder has stopped: release the microphone, then send what was said unless it was abandoned.
function finishTalking() {
  const recorder = talk.recorder;
  const chunks = talk.chunks;
  talk.recorder = null;
  talk.chunks = [];
  releaseMicrophone();
  setTalkButton(false);
  if (talk.discard || !recorder) return;
  const blob = new Blob(chunks, { type: recorder.mimeType || talk.type || "audio/webm" });
  sendRecording(blob);
}

// Stops and throws away a recording in progress: used on sign-out and when the page is left.
function abandonTalking() {
  talk.discard = true;
  clearTimeout(talk.timer);
  talk.timer = null;
  if (talk.recorder && talk.recorder.state === "recording") talk.recorder.stop();
  releaseMicrophone();
  talk.recorder = null;
  talk.chunks = [];
  setTalkButton(false);
}

async function transcribe(blob) {
  try {
    const reply = await fetch("/transcribe", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": blob.type },
      body: blob,
    });
    return { ok: reply.ok, status: reply.status, json: () => reply.json() };
  } catch (error) {
    return { ok: false, status: 0, json: async () => ({}) };
  }
}

async function sendRecording(blob) {
  const session = state.session;
  const reply = await whileCommandBusy(() => transcribe(blob));
  if (session !== state.session) return;
  if (reply.status === 401) {
    showSignIn(SESSION_ENDED);
    return;
  }
  if (!reply.ok) {
    showNotice(await reasonFrom(reply));
    return;
  }
  const text = String((await reply.json()).text || "").trim();
  if (!text) {
    showNotice(NOTHING_HEARD);
    return;
  }
  // The transcript goes into the box. The Member reads it and taps Send, which is what sends it; that command's
  // reply is spoken, because it began as a recording.
  $("command-form").elements.text.value = text;
  state.nextSpoken = true;
  showNotice("Check what was heard, then tap Send.");
}

talkButton().addEventListener("click", () => {
  primeSpeech();  // inside the tap, for iOS
  if (talk.recorder && talk.recorder.state === "recording") {
    stopTalking();
  } else {
    startTalking();
  }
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
