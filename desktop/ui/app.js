// The page only draws. Texts, figures and errors come ready from the app's core, and all of it is
// put in as text: nothing that comes from data is ever read as HTML.
"use strict";

/** `told` gets the news of a command that takes long. */
function core(command, given = {}, told = () => {}) {
  const news = new window.__TAURI__.core.Channel();
  news.onmessage = told;
  return window.__TAURI__.core.invoke("call", { command, given, news });
}
const $ = (id) => document.getElementById(id);

let app = {};        // what "start" said: texts, languages, the address
let home = null;     // the company, its buttons and the favourites
let trail = [];      // the screens on the way here; the last one is shown
let talk = fresh();  // the conversation with the assistant; it is kept nowhere else
let waiting = 0;       // the findings there are to check, as last heard
let turn = 0;        // counts up with each screen, so that an answer that comes too late is dropped

const t = (key, values = {}) =>
  (app.texts?.[key] ?? "").replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "");

function el(tag, given = {}, ...children) {
  const made = document.createElement(tag);
  for (const [name, value] of Object.entries(given)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) made.addEventListener(name.slice(2), value);
    else if (name === "value" || name === "checked") made[name] = value;
    else made.setAttribute(name, value === true ? "" : value);
  }
  made.append(...children.flat().filter((child) => child !== null && child !== undefined));
  return made;
}

// -- from one screen to another -------------------------------------------------

const screens = { connect: drawConnect, settings: drawConnect, home: drawHome, actions: drawActions, department: drawDepartment, list: drawList,
                  company: drawCompany, document: drawDocument, assistant: drawAssistant, alerts: drawAlerts,
                  briefing: drawBriefing };

function show() {
  turn += 1;
  const now = trail.at(-1);
  document.body.dataset.screen = now.screen;
  drawWays(now);
  drawBar(now.screen);
  $("main").replaceChildren();
  $("main").className = "";
  screens[now.screen](now);
  if (!["connect", "settings"].includes(now.screen)) refreshSources();
  refreshCount();
}

function open(screen, given = {}) {
  if (trail.length) trail.at(-1).scroll = window.scrollY;
  if (screen === "home" || screen === "connect") trail = [];
  trail.push({ screen, ...given });
  window.scrollTo(0, 0);
  show();
}

function back() {
  if (trail.length < 2) return;
  trail.pop();
  show();
}

/** Puts the page where it was, once there is enough of it. */
function settle(now) {
  if (now.scroll) window.scrollTo(0, now.scroll);
  now.scroll = 0;
}

/** Runs a command, and gives its answer only if the same screen is still there. */
async function ask(command, given) {
  const mine = turn;
  try {
    const found = await core(command, given);
    return mine === turn ? { found } : null;
  } catch (failure) {
    return mine === turn ? { failure } : null;
  }
}

function failed(failure, again) {
  // A string is from the shell of the app and not from its core.
  const { code = "", message = String(failure), detail, request_id: id } = failure;
  // With the request id, whoever manages the server finds it in the log. A wrong key needs none.
  const more = [detail, code === "key" ? null : id].filter(Boolean).join(" · ");
  const key = code === "key" || code === "app.error.key_needed" || code === "app.error.keychain";
  return el("div", { class: "failure", role: "alert" }, icon("warn"), el("div", {}, el("p", {}, message),
    more ? el("small", {}, more) : null,
    el("div", { class: "do" },
      again ? el("button", { class: "plain", onclick: again }, t("app.again")) : null,
      again && (key || trail.at(-1).screen === "home")
        ? el("button", { class: "plain", onclick: () => open("settings") }, t("app.settings")) : null)));
}

let saying;
function say(text) {
  $("said").textContent = text;
  clearTimeout(saying);
  saying = setTimeout(() => { $("said").textContent = ""; }, 6000);
}

const title = (text) => el("h1", { tabindex: "-1" }, text);
/** Something drawn. `attributes` has numbers and names of classes: the page may set no style. */
function shape(tag, attributes = {}, ...children) {
  const made = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
  made.append(...children);
  return made;
}

/** How long a part is, of 100. What is there is never too short to be seen. */
const bar = (share) => shape("svg", { class: "bar", "aria-hidden": "true" },
  shape("rect", { class: "track", width: "100%", height: "100%", rx: 2 }),
  shape("rect", { class: "filled", width: `${share > 0 ? Math.max(share, 1) : 0}%`, height: "100%", rx: 2 }));

const loading = () => el("p", { class: "soft" }, t("app.loading"));

/** The name of a screen. `back`: it is reached from another one, and not from the side; "phone": only there. */
const head = (heading, { back: from, beside = [], under, right } = {}) => el("div", { class: "head" },
  from && trail.length > 1 ? el("button", { class: from === "phone" ? "quiet only-phone" : "quiet", title: t("app.back"), "aria-label": t("app.back"),
    onclick: back }, icon("back", 20)) : null,
  el("div", { class: "grow" }, el("div", { class: "named" }, heading, beside),
    under ? el("p", { class: "soft" }, under) : null),
  right);

const note = (text, warns, name) => el("div", { class: warns ? "note warning" : "note" },
  icon(warns ? "warn" : "info"), el("div", {}, name ? el("b", {}, name) : null, el("p", {}, text)));

// -- the way around: at the side, or at the bottom of a phone -------------------

/** What is marked as the current place. A list belongs to the department of its button. */
function placeOf({ screen, section, name }) {
  if (screen === "list") section = home.sections.findIndex((one) => one.buttons.some((b) => b.name === name));
  else if (screen !== "department") return screen;
  return section >= 0 ? `section ${section}` : "actions";
}

function drawWays(now) {
  if (now.screen === "connect") {
    $("rail").replaceChildren();
    $("tabs").replaceChildren();
    return;
  }
  const here = home ? placeOf(now) : now.screen;
  const place = (name, drawn, text, to, count) => el("button", { class: "place", title: text,
    "aria-current": here === name || (name === "actions" && here.startsWith("section")) ? "page" : null,
    onclick: to ?? (() => { if (here !== name || now.id) open(name); }) },
    icon(drawn, 20), el("span", {}, text), count ? counted() : null);
  const start = () => place("home", "home", t("app.home"));
  const settings = () => place("settings", "settings", t("app.settings"));
  $("rail").replaceChildren(el("div", { class: "mark", "aria-hidden": "true" }, "CD"), start(),
    ...(home?.sections ?? []).map((one, i) => place(`section ${i}`, one.icon, one.short,
      () => { if (now.screen !== "department" || now.section !== i) open("department", { section: i }); })),
    el("span", { class: "space" }),
    ...(home?.alerts ? [place("alerts", "warn", t("app.to_check"), null, true)] : []),
    ...(home?.briefing ? [place("briefing", "news", t("app.briefing"))] : []), settings());
  $("tabs").replaceChildren(start(),
    ...(home ? [place("actions", "grid", t("app.actions"))] : []),
    ...(home?.assistant ? [place("assistant", "chat", t("app.ask"))] : []),
    ...(home?.briefing ? [place("briefing", "news", t("app.briefing"))] : []), settings());
}

/** The number of open findings. All of them are filled in together. */
const counted = () => el("span", { class: "count", hidden: !waiting }, String(waiting));

// -- the look and the language --------------------------------------------------

const night = window.matchMedia("(prefers-color-scheme: dark)");
const isDark = () => app.theme ? app.theme === "dark" : night.matches;

function paint() {
  document.documentElement.dataset.theme = isDark() ? "dark" : "light";
  $("theme")?.replaceWith(themeButton());
  if ($("look")) $("look").value = app.theme;
}
night.addEventListener("change", paint);
paint();

/** What is chosen in the bar or in the settings is kept. Gives what went wrong, if anything did. */
async function choose(command, code) {
  let found;
  try {
    found = await core(command, { code });
  } catch (failure) {
    return failure;
  }
  started(found);
  if (command === "language") {
    // The titles of the buttons are in the language too, and so is what the panels had.
    if (home) home = await core("home").catch(() => ({ ...home, shown: {} }));
    show();
  }
  return null;
}
const chosen = async (command, code) => {
  const failure = await choose(command, code);
  if (failure) say(failure.message ?? String(failure));
};

function themeButton() {
  const text = t(isDark() ? "app.to_light" : "app.to_dark");
  return el("button", { class: "quiet", id: "theme", title: text, "aria-label": text, onclick: async () => {
    await chosen("theme", isDark() ? "light" : "dark");
    $("theme")?.focus();
  } }, icon(isDark() ? "sun" : "moon", 20));
}

/** The languages that the app has, whichever they are. */
function languageField() {
  if (app.languages.length < 2) return null;
  const field = el("select", { id: "tongue", "aria-label": t("app.language"), onchange: async () => {
    await chosen("language", field.value);
    $("tongue")?.focus();
  } }, app.languages.map((one) => el("option", { value: one.code }, one.name)));
  field.value = app.language;
  return el("label", { class: "tongue", title: t("app.language") }, el("span", { "aria-hidden": "true" }, app.language), field);
}

// -- the bar and the foot -------------------------------------------------------

function drawBar(screen) {
  if (screen === "connect" || !home) {
    $("bar").replaceChildren();
    return;
  }
  $("bar").replaceChildren(
    el("div", { class: "mark", "aria-hidden": "true" }, "CD"),
    el("div", { class: "who" }, el("b", { title: home.company }, home.company), el("span", {}, home.roles)),
    searchField({
      id: "search",
      label: t(home.search ? "app.search_all" : home.companies ? "app.search" : "app.search_actions"),
      actions: true, companies: home.companies, documents: home.search, assistant: home.assistant,
      pick: (kind, one) => {
        if (kind === "companies") open("company", { id: one.id });
        else if (kind !== "assistant") open("list", { name: one.name, arguments: one.arguments });
        else {
          talk.draft = one.text;
          if (screen === "assistant") show(); else open("assistant");
          if (!talk.working) question();
        }
      } }),
    el("div", { class: "looks" }, themeButton(), languageField()),
    home.assistant && screen !== "assistant" ? el("button", { class: "main", onclick: () => open("assistant") },
      icon("chat"), el("span", { class: "long" }, t("app.assistant")),
      el("span", { class: "brief" }, t("app.ask"))) : "");
}

/** What the app found on its own in the background, so nothing is asked here. */
async function refreshCount() {
  const count = await core("open_findings").catch(() => null);
  waiting = count ?? 0;
  for (const node of document.querySelectorAll(".count")) {
    node.textContent = String(waiting);
    node.hidden = !waiting;
  }
}
setInterval(refreshCount, 30000);

async function refreshSources() {
  let found;
  try {
    found = await core("sources");
  } catch {
    // The screen itself says what is wrong with the server.
    $("foot").replaceChildren();
    return;
  }
  $("foot").replaceChildren(
    ...found.lines.filter((line) => line.warn).map((line) => el("span", { class: "warn" }, line.text)),
    ...(found.fine.length ? [el("span", {}, t("app.data_from"))] : []),
    ...found.fine.map((one) => el("span", { class: one.stale ? "old" : null }, el("span", { class: "dot" }),
      el("span", { class: "code" }, one.source), one.stale ? t("app.late", { time: one.time }) : one.time)),
    ...found.lines.filter((line) => !line.warn).map((line) => el("span", {}, line.text)));
}

// What sticks to the bottom of the page stands above it.
new ResizeObserver(() => document.documentElement.style.setProperty("--foot", `${$("foot").offsetHeight}px`))
  .observe($("foot"));

// -- the search -----------------------------------------------------------------

/** A field with what it finds under it: arrows and Enter choose, Esc closes. */
function searchField({ id, label, actions, companies, documents, assistant, value = "", pick, cleared }) {
  const list = el("div", { class: "found", role: "listbox", id: `${id}-found` });
  let options = [], at = -1, round = 0, timer;
  const input = el("input", { type: "search", id, placeholder: label, "aria-label": label, value,
    autocomplete: "off", spellcheck: "false", role: "combobox", "aria-controls": list.id,
    "aria-expanded": "false" });

  const mark = (next) => {
    at = next;
    options.forEach((option, i) => option.node.setAttribute("aria-selected", i === at));
    options[at]?.node.scrollIntoView({ block: "nearest" });
    if (at >= 0) input.setAttribute("aria-activedescendant", options[at].node.id);
    else input.removeAttribute("aria-activedescendant");
  };
  const close = () => {
    round += 1;
    clearTimeout(timer);
    options = [];
    list.replaceChildren();
    input.setAttribute("aria-expanded", "false");
    mark(-1);
  };
  const choose = (option) => {
    close();
    input.value = "";
    pick(option.kind, option.one, input);
  };
  const draw = (groups) => {
    const chosen = options[at]?.key;
    options = [];
    list.replaceChildren(...groups.filter(([, found]) => found.length).flatMap(([kind, found]) => [
      el("div", { class: "group", role: "presentation" }, t(`app.${kind}`)),
      ...found.map((one) => {
        const option = { kind, one, key: `${kind} ${one.name ?? one.id}` };
        option.node = el("div", { class: "option", role: "option", id: `${id}-${options.length}`,
          // Not click: the field would lose the focus first, and close the list.
          onmousedown: (event) => { event.preventDefault(); choose(option); } },
          one.title, one.detail ? el("small", {}, one.detail) : null);
        options.push(option);
        return option.node;
      })]));
    input.setAttribute("aria-expanded", String(options.length > 0));
    const same = options.findIndex((option) => option.key === chosen);
    mark(same >= 0 ? same : options.length ? 0 : -1);
  };

  input.addEventListener("input", async () => {
    clearTimeout(timer);
    const mine = ++round;
    const text = input.value.trim();
    if (!text) {
      close();
      cleared?.();
      return;
    }
    const buttons = actions ? await core("actions", { text }) : [];
    if (mine !== round) return;
    const nothing = () => list.append(el("div", { class: "group" }, t("app.empty")));
    // Last, and only once the companies are there: Enter should not search for the name of one.
    const inside = documents && text.length > 1
      ? [{ name: documents, title: t("app.search_documents", { text }), arguments: { query: text } }] : [];
    // One or two words are a name, and not a question.
    const asked = assistant && text.split(/\s+/).length > 2
      ? [{ name: "assistant", title: t("app.ask_for", { text }), text }] : [];
    if (!companies || text.length < 2) {
      draw([["actions", buttons], ["documents", inside], ["assistant", asked]]);
      if (!options.length && !companies) nothing();
      return;
    }
    draw([["actions", buttons]]);
    timer = setTimeout(async () => {
      try {
        const found = await core("companies", { text });
        if (mine !== round) return;
        draw([["actions", buttons], ["companies", found], ["documents", inside], ["assistant", asked]]);
        if (!options.length) nothing();
      } catch (failure) {
        if (mine !== round) return;
        draw([["actions", buttons], ["documents", inside], ["assistant", asked]]);
        list.append(el("div", { class: "group" }, failure.message ?? String(failure)));
      }
    }, 180);
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!options.length) return;
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      mark((at + step + options.length) % options.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (options[at]) choose(options[at]);
    } else if (event.key === "Escape" && (input.value || list.childNodes.length)) {
      event.preventDefault();
      event.stopPropagation();
      input.value = value;
      close();
    }
  });
  input.addEventListener("blur", close);
  return el("div", { class: "search" }, icon("search"), input, list);
}

// -- the start page, and all actions --------------------------------------------

async function drawHome(now) {
  if (!home) {
    $("main").append(loading());
    const answer = await ask("home");
    if (!answer) return;
    if (answer.failure) {
      $("main").replaceChildren(failed(answer.failure, show));
      return;
    }
    home = answer.found;
    drawWays(now);
    drawBar("home");
  }
  const all = home.sections.flatMap((section) => section.buttons);
  const pinned = home.favourites.map((name) => all.find((b) => b.name === name)).filter(Boolean);
  // On a phone these are enough, with the way to all of them.
  $("main").className = pinned.length ? "has-pinned" : "";
  const parts = [
    home.lead ? part(now, "section", "panel lead", "lead", {}, drawLead) : null,
    home.alerts ? part(now, "section", "panel attention", "attention", {}, drawAttention)
      : home.briefing ? el("section", { class: "panel attention" }, drawAttention({ lines: [] })) : null,
    home.figures.length ? el("div", { class: "figures" }, home.figures.map((button) =>
      part(now, "div", "", "figure", { name: button.name }, (found) => drawFigure(button, found)))) : null,
  ].filter(Boolean);
  now.drawn = true;
  $("main").replaceChildren(
    ...(parts.length ? [el("div", { class: "today" }, parts)] : []),
    ...(pinned.length ? [el("section", { class: "department pinned" },
      el("div", { class: "top" }, icon("pin"), el("h2", {}, t("app.favourites")),
        el("button", { class: "link only-phone", onclick: () => open("actions") },
          t("app.all_actions", { count: all.length }))),
      el("div", { class: "tiles" }, pinned.map(tile)))] : []),
    departments());
  settle(now);
  // On a phone that would open the keyboard.
  if (window.matchMedia("(min-width: 600px)").matches) $("search")?.focus({ preventScroll: true });
}

/** One panel of the start page, or of the page of a company. Each asks for itself, so that a slow one holds up no other. What was
    there the last time stays until the new answer has come. `called`: what to name it if it fails. */
function part(now, tag, look, command, given, draw, called) {
  const node = el(tag, { class: look || null }, loading());
  const key = JSON.stringify([command, given]);
  const known = (home.shown ??= {})[key];
  if (known) node.replaceChildren(...draw(known));
  const load = async () => {
    const answer = await ask(command, given);
    if (!answer) return;
    if (answer.found) {
      home.shown[key] = answer.found;
      node.className = look;
      node.replaceChildren(...draw(answer.found));
      if (command === "attention") refreshCount();
    } else if (answer.failure.code === "missing") node.remove();
    else {
      delete home.shown[key];
      node.classList.add("panel");
      node.replaceChildren(...(called ? [el("h2", {}, called)] : []), failed(answer.failure, load));
    }
    settle(now);
  };
  // A pin was pushed: only the buttons change.
  if (!(known && now.drawn)) load();
  return node;
}

const amount = (value, currency) => [value, " ", el("small", {}, currency)];

/** An amount, and one line on what it means. */
const keyOf = (name, found) => [el("span", { class: "label" }, name),
  el("span", { class: "value" }, amount(found.value, found.currency ?? "")),
  el("span", { class: found.late ? "means late" : "means" }, found.late ? icon("warn", 14) : null,
    el("span", {}, [found.line, ...found.others].join(", ")))];

/** The total of a list, and the way to it. `about`: the company of the page. */
const drawFigure = (button, found, about = {}) => [el("button", { class: "panel key",
  onclick: () => open("list", { name: button.name, ...about }) }, keyOf(button.title, found),
  found.notes.map((text) => el("span", { class: "means" }, text)))];

function drawLead(found) {
  if (found.empty) return [el("h2", { class: "label" }, found.title), el("p", { class: "soft" }, found.empty)];
  const value = amount(found.value, found.currency);
  return [el("h2", { class: "label" }, found.title),
    el("p", { class: "display" }, found.opens
      ? el("button", { onclick: () => open("list", { ...found.opens }) }, value) : value),
    el("p", { class: "against" }, found.change ? el("span", { class: "badge" }, found.change) : null,
      el("span", {}, [found.before, ...found.others].join(", "))),
    ...found.notes.map((text) => el("p", { class: "soft small" }, text)),
    el("div", { class: "halves" },
      found.chart ? el("div", {}, el("h3", { class: "label" }, found.chart.title), drawChart(found.chart)) : null,
      found.suppliers.length ? el("div", {}, el("h3", { class: "label" }, found.suppliers_title),
        drawRanks(found.suppliers)) : null)];
}

/** Companies as bars, and the way to each. */
const drawRanks = (rows) => el("ul", { class: "ranks" }, rows.map((one) => el("li", {}, el("div", {},
  one.company === null ? el("span", {}, one.title)
    : el("button", { class: "link", onclick: () => open("company", { id: one.company }) }, one.title),
  el("b", {}, one.value)), bar(one.share))));

/** Bars from zero. Places are in percent, so it fits any width without being drawn again. */
function drawChart({ ticks, bars }) {
  const wide = 100 / bars.length;
  const lines = ticks.map(({ at }) => shape("line", { x1: 0, x2: "100%", y1: `${at}%`, y2: `${at}%` }));
  const drawn = bars.flatMap((one, i) => {
    const place = { x: `${wide * (i + 0.28)}%`, width: `${wide * 0.44}%` };
    const [top, tall] = [one.from, one.to - one.from];
    // Round only at the end that says how much: the other one reaches past the frame, which cuts it.
    const made = shape("g", {}, shape("title", {}, `${one.title}: ${one.value}`),
      shape("svg", { ...place, y: `${top}%`, height: `${tall}%`, class: one.below ? "column below" : "column" },
        shape("rect", { width: "100%", rx: 4 })),
      // All of its height answers to the pointer.
      shape("rect", { class: "touch", x: `${wide * i}%`, width: `${wide}%`, y: 0, height: "100%" }));
    if (!one.label) return [made];
    const said = shape("text", { x: `${wide * (i + 0.5)}%`, y: `${top}%`, dy: -8 });
    said.append(one.label);
    return [made, said];
  });
  const axis = shape("svg", { class: "axis", "aria-hidden": "true" }, ...ticks.map(({ at, title: text }) => {
    const said = shape("text", { x: "100%", y: `${at}%`, dy: 4 });
    said.append(text);
    return said;
  }));
  return el("div", { class: "chart", role: "img",
    "aria-label": bars.map((one) => `${one.title} ${one.value}`).join(", ") },
    axis, shape("svg", { class: "plot" }, ...lines, ...drawn),
    el("div", { class: "months", "aria-hidden": "true" }, bars.map((one) => el("span", {}, one.title))));
}

/** One line of what waits, and the way there. */
const waitingLine = (drawn, look, name, about, to) => el("li", {}, el("button", { onclick: () => open(to) },
  el("span", { class: `kind ${look}` }, icon(drawn)),
  el("span", { class: "grow" }, el("b", {}, name), el("span", { class: "soft" }, about)), icon("right")));

const waitingLines = (found) => found.lines.map((one) => {
  const [drawn, look] = KINDS[one.event] ?? ["warn", "warning"];
  return waitingLine(drawn, one.failed ? "warning" : look, one.title, one.about, "alerts");
});

/** What waits for somebody, and the latest briefing. */
function drawAttention(found) {
  const lines = waitingLines(found);
  if (home.briefing) {
    lines.push(waitingLine("news", "", home.briefing_of ?? t("app.briefing"), t("app.briefing_ready"), "briefing"));
  }
  return [el("div", { class: "top" }, el("h2", {}, t("app.attention")),
    found.count ? el("button", { class: "link", onclick: () => open("alerts") }, found.all) : null),
    home.alerts && !found.lines.length
      ? el("p", { class: "fine" }, icon("check"), t("app.nothing_waits")) : null,
    el("ul", { class: "waits" }, lines)].filter(Boolean);
}

/** The name of a department leads to its page, if that has more than these actions. */
const departments = () => home.sections.length
  ? el("div", { class: "departments" }, home.sections.map((one, i) => el("section", { class: "department" },
    el("div", { class: "top" }, icon(one.icon), el("h2", {}, one.page.length
      ? el("button", { class: "link", onclick: () => open("department", { section: i }) }, one.title, " ", icon("right"))
      : one.title)),
    el("div", { class: "tiles" }, one.buttons.map(tile)))))
  : el("p", {}, t("app.no_buttons"));

function drawActions(now) {
  const heading = title(t("app.actions"));
  $("main").replaceChildren(head(heading), departments());
  heading.focus({ preventScroll: true });
  settle(now);
}

// -- the page of a department ---------------------------------------------------

const roomy = window.matchMedia("(min-width: 1024px)");

/** Its figures, then what waits and its lists, then its actions. In two columns where there is room. */
function drawDepartment(now) {
  const section = home.sections[now.section];
  // The language or the roles may have changed since.
  if (!section) {
    open("home");
    return;
  }
  const heading = title(section.title);
  const of = (look) => section.page.filter((one) => one.look === look);
  const figures = of("figure").map((one) =>
    part(now, "div", "", "figure", { name: one.name }, (found) => drawFigure(one, found), one.title));
  const search = of("search").length ? drawSeek(now) : null;
  const panels = section.page.filter((one) => !["figure", "search"].includes(one.look))
    .map((one) => ({ beside: one.beside, first: one.look === "findings", node: drawPanel(now, one) }));
  const actions = section.buttons.filter((one) => !search || one.name !== home.search);
  const acts = actions.length ? el("section", { class: "department" },
    el("div", { class: "top" }, el("h2", {}, t("app.actions"))), el("div", { class: "tiles" }, actions.map(tile))) : null;
  now.drawn = true;

  const body = el("div", { class: "departed" });
  const top = figures.length ? el("div", { class: "figures" }, figures) : null;
  const nodes = (some) => some.map((one) => one.node);
  // The nodes move, so the keyboard goes through them in the order in which they are seen.
  const place = () => {
    const left = [top, ...nodes(panels.filter((one) => !one.beside))].filter(Boolean);
    const right = [...nodes(panels.filter((one) => one.beside)), acts].filter(Boolean);
    const two = roomy.matches && left.length > 0 && right.length > 0;
    body.className = two ? "sides" : left.length + right.length > 1 ? "stack" : "alone";
    body.replaceChildren(...(two ? [left, right].map((some) => el("div", { class: "stack" }, some))
      : [top, ...nodes(panels.filter((one) => one.first)), ...nodes(panels.filter((one) => !one.first)), acts].filter(Boolean)));
  };
  place();
  const moved = () => { if (trail.at(-1) === now && body.isConnected) place(); else roomy.removeEventListener("change", moved); };
  roomy.addEventListener("change", moved);
  $("main").replaceChildren(...[head(heading, { back: "phone" }), search, body].filter(Boolean));
  heading.focus({ preventScroll: true });
  settle(now);
}

function drawPanel(now, one) {
  const made = (look, command, given, draw) => part(now, "section", look, command, given, draw, one.title ?? t("app.to_check"));
  switch (one.look) {
    case "findings": return made("panel", "attention", { events: one.events }, drawToCheck);
    case "chart": return made("panel", "chart", { name: one.name }, (found) => drawTrend(one, found));
    case "ranking": return made("panel", "ranking", { name: one.name }, (found) => drawRanking(one, found));
    case "documents": return made("panel about", "list", { name: one.name }, ({ table }) => drawFiles(one, table));
    default: return made("panel about", "list", { name: one.name, panel: true }, ({ table }) => table.rows.length
      ? [headed(one, table.total), ...table.notes.map((text) => el("p", { class: "soft small aside" }, text)),
        ...drawRows({ ...table, notes: [] }, { most: FEW })] : [headed(one), ...nothing(table.notes)]);
  }
}

/** The name of a panel, and the way to its whole list. `count`: how many are in it. */
const headed = (one, count) => el("div", { class: "top" }, el("h2", {}, one.title), count === undefined ? null
  : wholeList(one.title, count === null ? t("app.show_all") : t("app.show", { count }), () => open("list", { name: one.name })));
const wholeList = (name, text, to) => el("button", { class: "link", "aria-label": `${name}: ${text}`, onclick: to },
  text, " ", icon("right"));

/** An empty list. With a note it is not known that there is nothing, and only that is said. */
const nothing = (notes) => notes.length ? notes.map((text) => note(text))
  : [el("p", { class: "soft nil" }, icon("check"), t("app.none_now"))];

const drawToCheck = (found) => [el("div", { class: "top" }, el("h2", {}, t("app.to_check")),
  wholeList(t("app.to_check"), t("app.show_all"), () => open("alerts"))),
  found.lines.length ? el("ul", { class: "waits" }, waitingLines(found)) : nothing([])[0]];

/** The months in one currency, which the heading names. Those in another one are in the list. */
function drawTrend(one, { charts: [own], notes }) {
  if (!own) return [headed(one), ...nothing(notes)];
  return [headed({ ...one, title: `${one.title}, ${own.currency}` }, null),
    ...notes.map((text) => el("p", { class: "soft small" }, text)), drawChart(own.chart)];
}

const drawRanking = (one, found) => found.rows.length ? [headed(one, found.count),
  el("p", { class: "soft small" }, found.about), ...found.notes.map((text) => el("p", { class: "soft small" }, text)),
  drawRanks(found.rows)] : [headed(one), ...nothing(found.notes)];

/** Documents: what each is, and beside it what there is to do or how it stands. */
function drawFiles(one, table) {
  if (!table.rows.length) return [headed(one), ...nothing(table.notes)];
  const named = ({ cells }, name) => cells[table.columns.findIndex((column) => column.name === name)] || null;
  const review = table.columns.some((column) => column.name === "to_do");
  const version = table.columns.find((column) => column.name === "version")?.title;
  return [headed(one, table.total), ...table.notes.map((text) => el("p", { class: "soft small aside" }, text)),
    el("ul", { class: "files" }, table.rows.slice(0, FEW).map((row) => {
      const about = review ? [named(row, "folder"), named(row, "owner")]
        : one.beside ? [named(row, "version") && `${version} ${named(row, "version")}`, named(row, "owner")]
          : [named(row, "type"), named(row, "folder")];
      const said = review ? named(row, "to_do") : one.beside ? null : named(row, "state");
      const inside = [icon("file"), el("span", { class: "what" }, el("b", {}, named(row, "title")),
        el("span", { class: "soft small" }, about.filter(Boolean).join(", "))), said ? el("span", { class: "state" }, said) : null];
      return el("li", {}, row.document === null ? el("p", { class: "file" }, inside)
        : el("button", { class: "file", onclick: () => open("document", { id: row.document }) }, inside, icon("right")));
    }))];
}

/** The search in the documents, in large. */
function drawSeek(now) {
  const field = el("input", { type: "search", id: "seek", placeholder: t("app.look_for"), "aria-label": t("app.look_for"),
    "aria-describedby": "seek-hint", maxlength: 500, autocomplete: "off", value: now.typed ?? "", oninput: () => { now.typed = field.value; } });
  return el("form", { class: "seek", role: "search", onsubmit: (event) => {
    event.preventDefault();
    const query = field.value.trim();
    if (query) open("list", { name: home.search, arguments: { query } });
    else field.focus();
  } }, el("div", { class: "box" }, icon("search", 20), field, el("button", { class: "plain" }, t("app.search_now"))),
    el("p", { class: "soft small", id: "seek-hint" }, t("app.look_for_hint")));
}

const tile = (button) => el("div", { class: "tile" },
  el("button", { class: "push", onclick: () => open("list", { name: button.name }) }, button.title),
  pin(button, "pin", () => {
    trail.at(-1).scroll = window.scrollY;
    show();
  }));

/** `done`: what to do once it is pinned, or not any more. */
function pin(button, look, done) {
  const on = home.favourites.includes(button.name);
  const label = t(on ? "app.unpin" : "app.pin");
  return el("button", { class: look, title: label, "aria-label": `${label}: ${button.title}`,
    "aria-pressed": String(on), onclick: async (event) => {
      const pushed = event.currentTarget;
      try {
        home.favourites = await core("pin", { name: button.name, on: !on });
        done(pushed);
      } catch (failure) {
        say(failure.message ?? String(failure));
      }
    } }, icon("pin"));
}

// -- a list ---------------------------------------------------------------------

const wanted = ({ name, arguments: given, sort, page, company }) =>
  ({ name, arguments: given ?? {}, sort, page, company });

async function drawList(now) {
  const heading = title(now.title ?? t("app.loading"));
  const exporting = el("button", { class: "plain", disabled: true, onclick: () => save(now, exporting) },
    icon("download"), el("span", {}, t("app.export")));
  // What is on the page of a company only cannot be pinned.
  const button = home.sections.flatMap((section) => section.buttons).find((one) => one.name === now.name);
  const pinning = () => pin(button, "quiet", (old) => {
    const next = pinning();
    old.replaceWith(next);
    next.focus();
  });
  const summed = el("div", { class: "sums" });
  const sorting = el("div", { class: "sorting only-phone" });
  const rows = el("p", { class: "soft" });
  const fields = el("div", { class: "fields" });
  const result = el("div", { "aria-live": "polite" });
  $("main").append(head(heading, { back: true, beside: button ? [pinning()] : [], under: now.about,
    right: exporting }), summed,
    el("div", { class: "filters" }, fields, rows), sorting, result);
  heading.focus({ preventScroll: true });

  let drawn = false, round = 0;
  const load = async () => {
    const mine = ++round;
    result.classList.add("busy");
    const answer = await ask("list", wanted(now));
    if (!answer || mine !== round) return;
    result.classList.remove("busy");
    if (answer.failure) {
      exporting.disabled = true;
      summed.replaceChildren();
      rows.textContent = "";
      const typed = ["app.error.number", "app.error.amount"].includes(answer.failure.code);
      result.replaceChildren(failed(answer.failure, typed ? null : load));
      return;
    }
    const { found } = answer;
    heading.textContent = now.title = found.title;
    // Only once, so that a field does not lose the focus while somebody uses it.
    if (!drawn) {
      fields.replaceChildren(...found.fields.map((field) => control(field, now, load)));
      if (found.table?.rows.length) sorting.replaceChildren(...sorter(found.table, now, load));
      if (found.waits) fields.querySelector("input")?.focus();
    }
    drawn ||= Boolean(found.waits || found.table.rows.length);
    exporting.disabled = Boolean(found.waits) || found.table.rows.length === 0;
    summed.replaceChildren(...(found.waits ? [] : drawTotals(found.table, true)));
    rows.textContent = found.waits || !found.table.rows.length ? "" : found.table.count;
    if (found.waits) {
      result.replaceChildren(el("p", { class: "soft" }, found.waits));
      return;
    }
    if (found.hint) {
      const wider = () => {
        now.arguments = { ...now.arguments, [found.hint.field]: false };
        drawn = false;  // the box has to follow
        load();
      };
      result.replaceChildren(el("div", { class: "panel nothing" }, icon("info", 20), el("p", {}, found.hint.text),
        el("button", { class: "plain", onclick: wider }, t("app.filter_off"))));
      return;
    }
    const turned = (page) => { now.page = page; window.scrollTo(0, 0); load(); };
    // What a search found is read, in the order of how well it fits. A list is compared.
    const hits = found.table.columns.some((column) => column.name === "excerpt");
    result.replaceChildren(...(hits ? drawHits(found.table, turned) : drawRows(found.table, {
      sort: now.sort, sorted: (sort) => { now.sort = sort; now.page = 1; load(); }, turned })),
    ...(found.see_also?.length ? [el("div", { class: "also" }, el("span", { class: "soft" }, t("app.see_also")),
      found.see_also.map((one) => documentLink([icon("file"), " ", one.title], one.id)))] : []));
    settle(now);
  };
  load();
}

/** On a phone there are no headings to push. */
function sorter(table, now, load) {
  if (table.columns.some((column) => column.name === "excerpt")) return [];
  const turn = el("button", { class: "quiet", title: t("app.sort_turn"), "aria-label": t("app.sort_turn"),
    onclick: () => sorted({ ...now.sort, descending: !now.sort.descending }) });
  const mark = () => {
    turn.disabled = !now.sort;
    turn.replaceChildren(icon(now.sort?.descending ? "down" : "up", 20));
  };
  const sorted = (sort) => { now.sort = sort; now.page = 1; mark(); load(); };
  mark();
  return [el("label", {}, el("span", {}, t("app.sort")), el("select", { onchange: ({ target }) => {
    const column = table.columns.find((one) => one.name === target.value);
    sorted(column && { column: column.name, descending: column.figure });
  } }, el("option", { value: "" }, t("app.sort_usual")), table.columns.map((column) =>
    el("option", { value: column.name, selected: now.sort?.column === column.name }, column.title)))), turn];
}

/** One setting of a list. Changing it loads the list again. */
function control(field, now, load) {
  const set = (value) => {
    now.arguments = { ...now.arguments, [field.name]: value };
    now.page = 1;
    load();
  };
  if (field.type === "company") {
    const label = t(field.required ? "app.search_company" : "app.all_companies");
    now.names ??= {};
    return el("label", {}, el("span", {}, field.title), searchField({
      id: `field-${field.name}`, label, companies: true, value: now.names[field.name],
      pick: (_, one, input) => {
        input.value = now.names[field.name] = one.title;
        set(one.id);
      },
      cleared: () => {
        delete now.names[field.name];
        set("");
      } }));
  }
  if (field.type === "boolean") {
    return el("label", { class: "check" }, el("input", { type: "checkbox", checked: field.value === true,
      onchange: (event) => set(event.target.checked) }), el("span", {}, field.title));
  }
  if (field.choices.length) {
    return el("label", {}, el("span", {}, field.title), el("select", { onchange: (event) => set(event.target.value) },
      field.choices.map((choice) => el("option", { value: choice.value,
        selected: choice.value === field.value }, choice.title))));
  }
  const figure = field.type === "integer" || field.type === "decimal";
  const words = field.type === "string";
  return el("label", {}, el("span", {}, field.title), el("input", {
    type: field.type === "date" ? "date" : words ? "search" : "text",
    class: figure ? "number" : words ? "words" : null, maxlength: field.max_length,
    inputmode: figure ? "decimal" : null, value: field.value ?? "", autocomplete: "off",
    onchange: (event) => set(event.target.value) }));
}

const documentLink = (text, id, page) =>
  el("button", { class: "link", onclick: () => open("document", { id, page }) }, text);

function drawPages(table, turned) {
  return turned && table.place ? el("nav", { class: "pages" }, el("span", { class: "soft" }, table.place),
    el("button", { class: "plain", disabled: table.page <= 1,
      onclick: () => turned(table.page - 1) }, t("app.previous")),
    el("button", { class: "plain", disabled: table.page >= table.pages,
      onclick: () => turned(table.page + 1) }, t("app.next"))) : null;
}

/** What a search in the documents found: the title, where it is, and the words around it. */
function drawHits(table, turned) {
  const notes = table.notes.map((text) => note(text));
  if (!table.rows.length) return notes.length ? notes : [el("p", { class: "soft" }, t("app.empty"))];
  return [...notes, el("div", { class: "panel items" }, table.rows.map((row) => {
    const said = Object.fromEntries(table.columns.map((column, i) => [column.name, row.cells[i]]));
    const about = table.columns.filter(({ name }) => said[name] && !["title", "excerpt"].includes(name))
      .map(({ name, title }) => name === "page" ? t("app.document_page", { page: said.page })
        : name === "modified" ? `${title} ${said.modified}` : said[name]);
    return el("article", {}, icon("file"), el("div", { class: "grow" },
      el("h2", {}, row.document === null ? said.title
        : documentLink(said.title, row.document, row.document_page)),
      el("p", { class: "soft" }, about.join(" · ")), el("p", {}, said.excerpt)));
  })), drawPages(table, turned)].filter(Boolean);
}

/** The totals of the whole list, which the server worked out: one panel for each currency. `whole`: at
    the top of its own page, with how late it is. */
const drawTotals = (table, whole) => table.rows.length ? table.totals.map((total, i) =>
  el("div", { class: whole ? "panel sum" : "sum" },
    el("div", {}, el("p", { class: "label" }, total.title),
      el("p", { class: whole && !i ? "display" : "value" }, amount(total.value, total.currency)),
      el("p", { class: "soft" }, [total.about, ...total.more.map(([name, value]) => `${name} ${value}`)].join(", "))),
    whole && total.ages.length ? el("ul", { class: "ages" }, total.ages.map((age) => el("li", {},
      el("span", { class: "label" }, age.title), el("b", {}, age.value), bar(age.share),
      el("span", { class: "soft number" }, age.count)))) : null)) : [];

/** `most`: only the first rows, on the page of a company. */
function drawRows(table, { sort, sorted, turned, most }) {
  const notes = table.notes.map((text) => note(text));
  if (!table.rows.length) return notes.length ? notes : [el("p", { class: "soft" }, t("app.empty"))];
  const heads = table.columns.map((column) => {
    const mine = sort?.column === column.name;
    const next = { column: column.name, descending: mine ? !sort.descending : column.figure };
    return el("th", { scope: "col", class: [column.figure ? "figure" : "", column.spare ? "spare" : ""].join(" "),
      "aria-sort": mine ? (sort.descending ? "descending" : "ascending") : null },
      sorted ? el("button", { onclick: () => sorted(next) },
        mine ? icon(sort.descending ? "down" : "up", 14) : null, column.title) : column.title);
  });
  const rows = table.rows.slice(0, most).map((row) => el("tr", {}, row.cells.map((cell, i) => {
    const column = table.columns[i];
    const shown = column.name === "company" && row.company !== null
      ? el("button", { class: "link", onclick: () => open("company", { id: row.company }) }, cell)
      : column.name === "title" && row.document !== null
        ? documentLink(cell, row.document, row.document_page)
        : column.place === "late" ? drawLate(row, cell) : cell;
    // A date or a number of a document stays on one line.
    return el("td", { class: [column.figure ? "figure" : cell.length < 20 ? "short" : "", `at-${column.place}`,
      column.spare ? "spare" : ""].join(" ") }, shown);
  })));
  const cards = el("ul", { class: "cards only-phone" }, table.rows.slice(0, most).map((row) => card(table, row)));
  return [...notes, cards, el("div", { class: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, heads)), el("tbody", {}, rows))),
    drawPages(table, turned)].filter(Boolean);
}

/** How late it is, or that it is paid: never by the colour alone. */
const drawLate = (row, cell) => row.late ? el("span", { class: "badge critical" }, cell)
  : row.paid ? el("span", { class: "paid" }, icon("check", 14), cell) : cell;

/** A row on a phone: two lines, and a push opens the rest in place. */
function card(table, row) {
  const at = (place) => table.columns.map((column, i) => ({ ...column, cell: row.cells[i] }))
    .filter((one) => one.place === place && one.cell);
  const [head] = at("head"), [sum] = at("amount"), [currency] = at("currency"), [late] = at("late");
  const [line, rest] = [at("line"), at("rest")];
  const said = [el("b", { class: "name" }, head?.cell ?? "–"),
    sum ? el("span", { class: "value" }, amount(sum.cell, currency?.cell ?? "")) : null,
    // A date alone does not say which it is.
    line.length || late ? el("span", { class: "soft line" }, line.flatMap((one, i) => [i ? " · " : "",
      el("span", { class: "short" }, /^\d{4}-\d\d-\d\d$/.test(one.cell) ? [`${one.title} `, el("span", { class: "whole" }, one.cell)] : one.cell)])) : null,
    late ? el("span", { class: row.late ? "late" : "soft late" }, drawLate(row, late.cell)) : null];
  const ways = [row.company === null ? null : [t("app.open_company"), "company", { id: row.company }],
    row.document === null ? null : [t("app.open_document"), "document", { id: row.document, page: row.document_page }],
  ].filter(Boolean).map(([text, screen, given]) => el("button", { class: "link", onclick: () => open(screen, given) },
    el("span", {}, text), icon("right")));
  if (!rest.length && !ways.length) return el("li", {}, el("div", { class: "row" }, said));
  const more = el("div", { class: "more", hidden: true }, rest.length ? el("dl", {}, rest.map((one) =>
    el("div", {}, el("dt", {}, one.title), el("dd", {}, one.cell)))) : null, ways);
  return el("li", {}, el("button", { class: "row", "aria-expanded": "false", onclick: ({ currentTarget }) => {
    more.hidden = !more.hidden;
    currentTarget.setAttribute("aria-expanded", String(!more.hidden));
  } }, said), more);
}

async function save(now, button) {
  button.disabled = true;
  try {
    const said = await core("export", wanted(now));
    if (said) say(said);
  } catch (failure) {
    say(failure.message ?? String(failure));
  }
  button.disabled = false;
}

// -- one company ----------------------------------------------------------------

/** What is known about a company or a document, beside the rest. */
const drawFacts = (facts) => el("section", { class: "panel first" }, el("h2", {}, t("app.details")),
  el("dl", { class: "facts" }, facts.map(([name, value]) => el("div", {}, el("dt", {}, name),
    el("dd", {}, value)))));

/** What it is as a supplier, then as a customer. Who it is stands beside the first of the two. */
async function drawCompany(now) {
  $("main").append(loading());
  const answer = await ask("company", { id: now.id });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  const about = { company: now.id, about: found.title };
  const facts = found.facts.map((one) => [one.title, one.value]);
  if (found.contacts.length) {
    facts.push([found.contacts_title, found.contacts.map((one) => el("span", {}, one.name,
      one.reach.map((way) => el("span", { class: "soft" }, way))))]);
  }
  if (found.systems.length) {
    facts.push([found.systems_title, found.systems.map((one) => el("span", {}, one.name, " ",
      el("span", { class: "code" }, one.ids)))]);
  }
  const tables = [];
  // What is said at the top of the page is not said again.
  const unsaid = (one) => ({ ...one, notes: one.notes.filter((text) => !found.notes.includes(text)) });
  const panel = (one) => {
    if (one.chart) return part(now, "section", "panel", "chart", { name: one.name, company: now.id }, (months) => drawMonths(one, unsaid(months), about));
    const list = { ...one, unsaid, node: el("section", { class: "panel about" }, el("h2", {}, one.title), loading()) };
    tables.push(list);
    return list.node;
  };
  const beside = el("div", { class: "stack" }, drawFacts(facts), found.documents.map((one) =>
    part(now, "section", "panel", "list", { name: one.name, company: now.id }, (papers) => drawPapers(one, papers, about))));
  const groups = found.groups.flatMap((group, i) => [
    group.title ? el("h2", {}, group.title) : null,
    group.figures.length ? el("div", { class: "figures" }, group.figures.map((button) =>
      part(now, "div", "", "figure", { name: button.name, company: now.id }, (figure) => drawFigure(button, unsaid(figure), about)))) : null,
    group.panels.length || !i ? el("div", { class: "sides" }, el("div", { class: "stack" }, group.panels.map(panel)),
      i ? null : beside) : null]);
  if (!groups.length) {
    groups.push(el("div", { class: "sides" }, found.empty ? el("p", { class: "panel soft" }, found.empty) : null, beside));
  }
  const waits = el("div", { class: "waiting" });
  $("main").replaceChildren(
    head(heading, { back: true, beside: found.kinds.map((kind) => el("span", { class: "badge" }, kind)) }),
    ...found.notes.map((text) => note(text, true)), waits, el("div", { class: "stack company" }, groups));
  heading.focus({ preventScroll: true });
  if (home?.alerts) drawWaiting(waits, now.id);
  await Promise.all(tables.map((list) => fill(list, now.id, found.title)));
  if (trail.at(-1) === now) settle(now);
}

/** What the checks found about this company, before anybody pays it. Without an answer the page is as it was. */
async function drawWaiting(node, id) {
  const answer = await ask("company_findings", { id });
  if (!answer?.found) return;
  node.replaceChildren(...answer.found.map((one) => {
    const [drawn, look] = KINDS[one.event] ?? ["warn", "warning"];
    return el("button", { class: `note ${look}`, onclick: () => open("alerts") }, icon(drawn),
      el("span", { class: "grow" }, el("b", {}, one.title), el("span", {}, one.text),
        one.to_do ? el("span", { class: "soft" }, one.to_do) : null), icon("right"));
  }));
  refreshCount();
}

/** The months as bars, one chart for each currency, and the way to the amounts. */
function drawMonths(one, { charts, notes }, about) {
  const top = el("div", { class: "top" }, el("h2", {}, one.title), charts.length === 1 ? el("span", { class: "soft small" }, charts[0].about) : null,
    charts.length ? el("button", { class: "link", onclick: () => open("list", { name: one.name, ...about }) },
      t("app.as_list"), icon("right")) : null);
  if (!charts.length) return [top, el("p", { class: "soft" }, notes[0] ?? t("app.empty"))];
  return [top, ...notes.map((text) => el("p", { class: "soft small" }, text)), ...charts.flatMap((each) => [
    charts.length > 1 ? el("p", { class: "soft small" }, each.about) : null, drawChart(each.chart)]).filter(Boolean)];
}

/** The documents that name this company. */
function drawPapers(one, { table }, about) {
  const at = (name) => table.columns.findIndex((column) => column.name === name);
  const [name, folder] = [at("title"), at("folder")];
  const all = table.pages > 1 ? el("button", { class: "link", onclick: () => open("list", { name: one.name, ...about }) },
    table.count, icon("right")) : null;
  return [el("div", { class: "top" }, el("h2", {}, one.title), all),
    ...(table.rows.length ? [first(table.rows.map((row) => el("li", {}, el("button", { class: "way", onclick: () =>
      open("document", { id: row.document }) }, icon("file"), el("span", { class: "grow" }, el("b", {}, row.cells[name]),
      folder < 0 ? null : el("span", { class: "soft small" }, row.cells[folder])), icon("right", 14)))), "ways")].flat()
      : [el("p", { class: "soft" }, t("app.no_document_names"))])];
}

// -- one document ---------------------------------------------------------------

/** Its text, as the search reads it. The file itself stays where the company keeps it. */
async function drawDocument(now) {
  $("main").append(loading());
  const answer = await ask("document", { id: now.id, part: now.part, page: now.page });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  let there = null;
  const text = found.passages.flatMap((passage) => {
    const place = passage.place ? el("p", { class: "place-in" }, passage.place) : null;
    if (passage.page === now.page) there ??= place;
    return [place, passage.heading ? el("h2", {}, passage.heading) : null,
      passage.text ? el("p", { class: "text" }, passage.text) : null];
  });
  const turned = (part) => { now.part = part; now.page = undefined; window.scrollTo(0, 0); show(); };
  const pages = () => drawPages({ place: found.place, page: found.part, pages: found.parts }, turned);
  const facts = found.facts.map((one) => [one.title, one.value]);
  if (found.companies.length) {
    facts.push([t("app.document_companies"), found.companies.map((one) => el("span", {}, home.companies
      ? el("button", { class: "link", onclick: () => open("company", { id: one.id }) }, one.title) : one.title))]);
  }
  $("main").replaceChildren(head(heading, { back: true, under: found.description }),
    ...found.notes.map((text) => note(text, true)),
    el("div", { class: "sides" }, el("div", {},
      found.passages.length ? el("article", { class: "panel paper" }, text) : null, pages()),
      drawFacts(facts)));
  heading.focus({ preventScroll: true });
  if (now.scroll) settle(now);
  // The first page is where it opens anyway, with what the document is above it.
  else if (there && now.page > 1) there.scrollIntoView();
}

// -- what there is to check -----------------------------------------------------

/** How each kind looks. One of a newer server is a warning. */
const KINDS = { duplicate_invoice: ["copy", "critical"], shared_iban: ["bank", "critical"],
                knowledge_overdue: ["file", "warning"] };

async function drawAlerts(now) {
  const heading = title(t("app.to_check"));
  const result = el("div", {}, loading());
  // At the side it has a place of its own. A phone gets here from the start page.
  $("main").append(head(heading, { back: "phone", under: t("app.to_check_hint") }), result);
  heading.focus({ preventScroll: true });
  const answer = await ask("alerts");
  if (!answer) return;
  if (answer.failure) {
    result.replaceChildren(failed(answer.failure, show));
    return;
  }
  refreshCount();
  const { checks, lists } = answer.found;
  const documents = checks.filter((check) => check.event === "knowledge_overdue");
  const rest = checks.filter((check) => !documents.includes(check));
  const beside = [...documents.map(drawCheck), lists.length ? drawWholeLists(lists) : null,
    rest.some((check) => check.findings.length) ? note(t("note.leads"), false, t("app.leads")) : null].filter(Boolean);
  result.replaceChildren(el("div", { class: rest.length && beside.length ? "sides" : "stack" },
    [rest.map(drawCheck), beside].filter((some) => some.length).map((some) => el("div", { class: "stack" }, some))));
  settle(now);
}

/** One kind of finding, with what to do about it. */
function drawCheck(check) {
  const [drawn, look] = KINDS[check.event] ?? ["warn", "warning"];
  const many = check.findings.length;
  return el("section", { class: "panel" }, el("div", { class: "top" },
    el("span", { class: `kind ${many ? look : ""}` }, icon(drawn)), el("h2", {}, check.title),
    many ? el("span", { class: look === "critical" ? "badge critical" : "badge high" }, String(many)) : null),
    many ? first(check.findings.map(drawFinding), "items") : null,
    check.to_do ? el("p", { class: "soft advice" }, check.to_do) : null,
    !check.note ? null : check.failed ? note(check.note, true)
      : many ? el("p", { class: "soft" }, check.note) : el("p", { class: "fine" }, icon("check"), check.note));
}

/** What a finding says side by side. One without that, from another server, is a line of text. */
function drawFinding(one) {
  const company = one.company && (() => open("company", { id: one.company }));
  const paper = one.document && (() => open("document", { id: one.document }));
  const inside = one.compare
    ? [way(one.title, company), el("table", { class: "compare" }, el("tbody", {}, one.compare.map((row) => el("tr", {},
      el("th", { scope: "row" }, row.title), el("td", {}, row.one), el("td", {}, row.two),
      el("td", { class: "said" }, el("span", { class: row.same ? "badge high" : "soft" }, row.said))))))]
    : one.companies
      ? one.companies.map((each) => way(each.title, each.id && (() => open("company", { id: each.id })), one.iban))
      : one.what
        ? [way(one.title, paper), el("p", { class: "soft" }, one.where), el("p", {}, one.what)]
        : [way(one.text, paper || company)];
  return el("li", {}, one.what ? icon("file") : null,
    el("div", { class: "grow" }, inside, one.to_do ? el("p", { class: "soft" }, one.to_do) : null));
}

/** The name of something, over the whole width, and the way to it if there is one. */
const way = (name, to, code) => {
  const inside = [el("b", {}, name), code ? el("span", { class: "code soft" }, code) : null];
  return to ? el("button", { class: "way", onclick: to }, inside, icon("right", 14)) : el("p", { class: "way" }, inside);
};

const MANY = 5;

/** A list of which the first ones are enough, with the way to all of them. */
function first(items, look) {
  const list = el("ul", { class: look }, items.slice(0, MANY));
  if (items.length <= MANY) return list;
  const all = el("button", { class: "link all", onclick: () => {
    list.append(...items.slice(MANY));
    all.remove();
    list.children[MANY].querySelector("button")?.focus();
  } }, t("app.all_actions", { count: items.length }));
  return [list, all];
}

/** The lists behind these findings, which have more kinds. How many are in one is asked for each. */
const drawWholeLists = (lists) => el("section", { class: "panel" }, el("h2", {}, t("app.whole_lists")),
  el("ul", { class: "ways" }, lists.map(({ name, title: text }) => {
    const count = el("span", { class: "soft small" });
    ask("figure", { name }).then((answer) => { count.textContent = answer?.found?.count ?? ""; });
    return el("li", {}, el("button", { class: "way", onclick: () => open("list", { name }) },
      el("b", {}, text), count, icon("right", 14)));
  })));

// -- the briefing ---------------------------------------------------------------

/** `now.id`: an earlier one. */
async function drawBriefing(now) {
  $("main").append(loading());
  const answer = await ask("briefing", { id: now.id });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  const task = (one) => el("li", { class: "task" }, el("span", { class: `badge ${one.severity}` }, one.label),
    el("div", { class: "grow" }, way(one.title, one.company && (() => open("company", { id: one.company }))),
      el("p", {}, one.text), one.to_do ? el("p", { class: "soft" }, one.to_do) : null));
  const lists = found.sections.filter((one) => one.table).map((one) => ({ name: one.name,
    node: el("details", { class: "panel about" },
      el("summary", {}, el("h2", {}, one.title), icon("right", 14)),
      drawRows(one.table, { most: one.table.rows.length })) }));
  // It opens the list of that day, further down. The one of today has another total.
  const key = (one) => {
    const list = lists.find(({ name }) => name === one.name)?.node;
    const inside = keyOf(one.title, one);
    return el("div", {}, list ? el("button", { class: "panel key", onclick: () => {
      list.open = true;
      list.scrollIntoView();
      list.querySelector("summary").focus({ preventScroll: true });
    } }, inside) : el("div", { class: "panel key" }, inside));
  };
  $("main").replaceChildren(
    head(heading, { back: Boolean(now.id), under: found.by }),
    ...found.notes.map((text) => note(text, true)),
    el("div", { class: "stack" },
      found.figures.length ? el("div", { class: "figures" }, found.figures.map(key)) : null,
      el("div", { class: "sides briefing" },
        el("section", { class: "panel" }, el("div", { class: "top" }, el("h2", {}, t("briefing.to_do")),
          found.actions.length && !found.more ? el("span", { class: "soft" }, String(found.actions.length)) : null),
          found.actions.length ? el("ul", { class: "items" }, found.actions.map(task))
            : el("p", { class: "fine" }, icon("check"), t("briefing.no_actions")),
          found.more ? el("p", { class: "soft advice" }, found.more) : null),
        el("div", { class: "stack" },
          el("section", { class: "panel words" }, el("h2", {}, t("app.briefing_words")),
            found.sections.flatMap((one) => [el("h3", {}, one.title), el("p", {}, one.text)])),
          found.earlier.length ? el("section", { class: "panel" }, el("h2", {}, t("app.briefing_earlier")),
            first(found.earlier.map((one) => el("li", {}, el("button", { class: "way plainly",
              onclick: () => open("briefing", { id: one.id }) }, icon("news"), el("b", {}, one.title), icon("right", 14)))),
            "ways")) : null)),
      lists.length ? el("div", { class: "stack folded" }, lists.map((one) => one.node)) : null));
  heading.focus({ preventScroll: true });
  settle(now);
}

const FEW = 5;

/** One list on the page of a company. An empty one takes one line, under the others. */
async function fill(list, company, about) {
  const answer = await ask("list", { name: list.name, company, brief: true });
  if (!answer) return;
  const name = el("h2", {}, list.title);
  if (answer.failure) {
    list.node.replaceChildren(name, failed(answer.failure, () => fill(list, company, about)));
    return;
  }
  const table = list.unsaid(answer.found.table);
  if (!table.rows.length) {
    list.node.className = "none soft";
    list.node.replaceChildren(el("b", {}, list.title), ` ${table.notes.join(" ") || t("app.empty")}`);
    return;
  }
  const more = table.rows.length > FEW || table.pages > 1 || table.cut || answer.found.fields.length > 0;
  list.node.replaceChildren(el("div", { class: "top" }, name, more
    ? el("button", { class: "link", onclick: () => open("list", { name: list.name, company, about }) },
      table.count, icon("right")) : null),
    ...drawTotals(table), ...drawRows(table, { most: FEW }));
}

// -- the assistant --------------------------------------------------------------

/** `items`: each question with its steps, and then its `answer`, `failure` or `stopped`. */
function fresh() {
  return { items: [], working: null, draft: "" };
}

function forget() {
  if (talk.working) core("stop").catch(() => {});
  talk = fresh();
}

/** Puts what is in the field to the assistant. It goes on while somebody looks at a list. */
async function question() {
  const mine = talk;
  const text = mine.draft.trim();
  if (!text || mine.working) return;
  const item = { text, steps: [], now: "thinking", since: Date.now() };
  const previous = mine.items.filter((one) => one.answer?.ok).slice(-3)
    .map((one) => ({ question: one.text, answer: one.answer.kept }));
  mine.items.push(item);
  mine.working = item;
  mine.draft = "";
  redraw(item, true);
  const clock = setInterval(() => tick(item), 1000);
  try {
    item.answer = await core("chat", { question: text, previous }, (event) => {
      if (event.event === "tool") item.steps.push([event.title, event.company].filter(Boolean).join(": "));
      item.now = event.event;
      if (!item.answer) redraw(item);
    });
  } catch (failure) {
    if (failure.code === "app.stopped") item.stopped = true;
    else item.failure = failure;
  }
  clearInterval(clock);
  mine.working = null;
  if (mine === talk) redraw(item, true);
}

const here = () => trail.at(-1)?.screen === "assistant";

/** Draws one question again, if it is on the screen. `all`: also the field under it. */
function redraw(item, all = false) {
  if (!here()) return;
  if (all) {
    drawTalk();
    // The question at the top, so that a long answer is read from its start.
    const last = $("talk")?.lastElementChild;
    if (talk.items.at(-1) === item) last?.scrollIntoView({ block: "start" });
  } else item.node?.querySelector(".steps")?.replaceWith(drawSteps(item));
}

function tick(item) {
  const shown = item.node?.querySelector(".waited");
  if (shown) shown.textContent = waited(item);
}

const waited = (item) => t("app.waited", { seconds: Math.round((Date.now() - item.since) / 1000) });

function drawAssistant(now) {
  const heading = title(t("app.assistant_title"));
  const again = el("button", { class: "plain words-stay", id: "again", onclick: () => { forget(); show(); } },
    el("span", {}, t("app.new_talk")));
  const fitting = el("div", { class: "fitting" });
  let round = 0;
  const field = el("textarea", { id: "question", rows: 1, maxlength: 4000, "aria-label": t("app.question"),
    oninput: async () => {
      talk.draft = field.value;
      grow(field);
      const mine = ++round;
      const found = await core("fitting", { text: field.value }).catch(() => []);
      if (mine === round) offer(field.value.trim() ? found : []);
    },
    onkeydown: (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      if (!talk.working) send();
    } });
  // A list is there at once and costs nothing, so it is offered before the question is asked.
  const offer = (found) => fitting.replaceChildren(...(found.length ? [t("app.fitting"),
    ...found.map((one) => el("button", { type: "button", class: "push",
      onclick: () => open("list", { name: one.name }) }, one.title))] : []));
  const send = () => { round += 1; offer([]); question(); };
  $("main").replaceChildren(
    head(heading, { right: again }),
    el("div", { id: "talk" }),
    el("form", { class: "ask", onsubmit: (event) => { event.preventDefault(); send(); } }, fitting,
      el("div", { class: "box" }, field, el("button", { class: "main", id: "send" }, icon("chat"), t("app.ask")),
        el("button", { type: "button", class: "plain", id: "stop",
          onclick: () => core("stop").catch(() => {}) }, t("app.stop")))));
  drawTalk();
  settle(now);
}

/** As many lines as the question has, up to five. */
function grow(field) {
  field.rows = 1;
  while (field.rows < 5 && field.scrollHeight > field.clientHeight) field.rows += 1;
}

function drawTalk() {
  const field = $("question");
  if (!field) return;
  $("talk").replaceChildren(...(talk.items.length ? talk.items.map(drawItem)
    : [el("p", { class: "soft" }, t("app.assistant_hint")),
       home.examples.length ? drawExamples() : el("p", { class: "soft" }, t("app.assistant_example"))]));
  $("again").hidden = !talk.items.length;
  $("send").hidden = Boolean(talk.working);
  $("stop").hidden = !talk.working;
  field.placeholder = t(talk.items.length ? "app.follow_up" : "app.question");
  field.value = talk.draft;
  grow(field);
  field.focus({ preventScroll: true });
}

/** A click writes the question in the field, as if somebody had typed it. It is not sent: it can be
    changed first, and a list that answers it is offered above the field. */
const drawExamples = () => el("section", { class: "panel examples" }, el("h2", {}, t("app.examples")),
  el("ul", { class: "waits" }, home.examples.map((one) => el("li", {}, el("button", { onclick: () => {
    const field = $("question");
    field.value = one.question;
    field.dispatchEvent(new Event("input"));
    field.focus({ preventScroll: true });
  } }, icon(one.icon ?? "chat"), el("span", { class: "grow" }, one.question), icon("right"))))));

function drawItem(item) {
  // What is behind the answer stands beside it, or under it where the window is narrow.
  const said = el("div", { class: "turn" }, el("h2", {}, item.text));
  item.node = el("article", { class: "item" }, said);
  if (item.failure) {
    // The same words again, unless another question is at work.
    said.append(failed(item.failure, talk.working ? null : () => {
      talk.draft = item.text;
      talk.items = talk.items.filter((one) => one !== item);
      question();
    }));
  } else if (item.stopped) said.append(el("p", { class: "soft" }, t("app.stopped")));
  else if (item.answer) {
    said.append(...drawAnswer(item.answer));
    if (item.answer.used.length) item.node.append(drawBehind(item.answer.used));
  } else said.append(drawSteps(item));
  return item.node;
}

const drawSteps = (item) => el("div", { class: "steps", role: "status" },
  item.steps.map((step, i) => el("p", { class: "soft" },
    i === item.steps.length - 1 && item.now === "tool"
      ? el("span", { class: "now" }, "…") : icon("check"), step)),
  el("p", {}, item.now === "tool" ? null : `${t(`progress.${item.now}`)} `,
    // Not read aloud each second.
    el("span", { class: "soft waited", "aria-hidden": "true" }, waited(item))));

function drawAnswer(answer) {
  return [
    answer.ok ? el("div", { class: "answer" }, answer.nodes.map(drawNode))
      : el("div", { class: "note warning" }, icon("warn"), el("div", {}, answer.nodes.map(drawNode))),
    !answer.check ? null : answer.check.warn ? note(answer.check.text, true)
      : el("p", { class: "fine" }, icon("check"), answer.check.text),
    answer.sources.length ? el("p", {}, `${t("ask.documents")} `, answer.sources.flatMap((one, i) => [
      i ? "; " : "", named(one), one.place ? `, ${one.place}` : ""])) : null,
    el("p", { class: "soft by" }, answer.by)].filter(Boolean);
}

const drawBehind = (used) => el("section", { class: "behind" }, el("h3", {}, t("app.behind")), used.map((one) =>
  one.quotes ? drawSource(one) : one.facts ? drawResult(one) : drawFound(one)));

const toCompany = (one) => one.company == null ? null : () => open("company", { id: one.company });

/** What it is and what it is about, and the way there if there is one. */
function drawName(look, name, about, to) {
  const inside = [icon(look), el("span", { class: "grow" }, el("b", {}, name),
    about.filter(Boolean).map((text) => el("span", { class: "soft" }, text)))];
  return to ? el("button", { class: "way", onclick: to }, inside, icon("right", 14)) : el("p", { class: "way" }, inside);
}

/** A result of one row. */
const drawResult = (one) => el("div", { class: "panel" },
  drawName("invoice", one.title, one.about, toCompany(one)
    ?? (one.document === null ? null : () => open("document", { id: one.document, page: one.document_page ?? undefined }))),
  one.notes.map((text) => note(text)),
  el("dl", {}, one.facts.map(([name, value, currency]) => el("div", {}, el("dt", {}, name),
    el("dd", {}, currency ? amount(value, currency) : value)))));

/** A document that the answer names, with what it says. */
const drawSource = (one) => el("div", { class: "panel" },
  drawName("file", one.title, [[one.folder, one.place].filter(Boolean).join(", ")],
    one.id ? () => open("document", { id: one.id, page: one.page ?? undefined }) : null),
  one.quotes.map(drawQuote));

/** A list, or what else was read. */
const drawFound = (one) => el("details", { open: one.table?.rows.length <= FEW },
  el("summary", {}, icon(one.table ? "invoice" : "file"), el("span", { class: "grow" }, el("b", {}, one.title),
    (one.about ?? []).map((text) => el("span", { class: "soft" }, text))), icon("right", 14)),
  one.table ? drawRows(one.table, { most: one.table.rows.length })
    : el("div", { class: "items" }, one.passages.map(drawPassage)),
  toCompany(one) ? el("button", { class: "way to", onclick: toCompany(one) }, el("b", {}, t("app.open_company")),
    icon("right", 14)) : null);

/** The start of a passage, and the rest of it with a push. Whether there is a rest depends on the width. */
const lengths = new ResizeObserver((seen) => seen.forEach(({ target }) => {
  target.parentNode.nextElementSibling.hidden = target.scrollHeight <= target.clientHeight + 1;
}));
function drawQuote(text) {
  const quote = el("p", { class: "cut" }, text);
  const all = el("button", { class: "link", hidden: true, onclick: () => {
    lengths.unobserve(quote);
    quote.classList.remove("cut");
    quote.tabIndex = -1;
    quote.focus({ preventScroll: true });
    all.remove();
  } }, t("app.whole_passage"));
  lengths.observe(quote);
  return el("div", { class: "quoted" }, el("div", { class: "quote" }, quote), all);
}

const named = (one) => one.id ? documentLink(one.title, one.id, one.page ?? undefined) : one.title;

const drawPassage = (one) => el("article", {}, icon("file"), el("div", { class: "grow" }, el("p", {}, named(one),
  one.place ? el("span", { class: "soft" }, ` ${one.place}`) : null), drawQuote(one.text)));

/** What the assistant wrote. The app's core has made elements of a few kinds of it, or text. */
function drawNode(node) {
  if (typeof node === "string") return node;
  const made = el(node.tag, { start: node.start }, node.children.map(drawNode));
  // A figure or a date in a table stays on one line, and the table scrolls if it has to.
  if (node.tag === "td" && made.textContent.length < 20) made.className = "whole";
  return node.tag === "table" ? el("div", { class: "scroll" }, made) : made;
}

// -- the first start, and the settings ------------------------------------------

function drawConnect(now) {
  const first = now.screen === "connect";
  const problem = el("div");
  const server = el("input", { value: now.server ?? app.server, required: true, autocomplete: "off",
    spellcheck: "false", autocapitalize: "off", oninput: () => { now.server = server.value; } });
  // Not type=password with a name: no browser part should offer to keep it.
  const key = el("input", { type: "password", autocomplete: "off", spellcheck: "false" });
  const connect = el("button", { class: first ? "main" : "plain" }, t("app.connect"));
  const choice = (command, now, options) => {
    const field = el("select", { onchange: async () => {
      const failure = await choose(command, field.value);
      if (failure) problem.replaceChildren(failed(failure));
    } }, el("option", { value: "" }, t("app.language_system")),
      options.map(([code, name]) => el("option", { value: code }, name)));
    field.value = now;
    return field;
  };
  const language = choice("language", app.chosen, app.languages.map((one) => [one.code, one.name]));
  const theme = choice("theme", app.theme, [["light", t("app.theme_light")], ["dark", t("app.theme_dark")]]);
  theme.id = "look";
  const hint = (text) => el("small", {}, text);

  // What the app does without its window.
  const background = el("div");
  const drawBackground = async (given = {}) => {
    const answer = await ask("background", given);
    if (answer?.failure) problem.replaceChildren(failed(answer.failure));
    if (!answer?.found) return;
    background.replaceChildren(...["notifications", "autostart"].map((name) => el("div", { class: "field" },
      el("label", { class: "check" }, el("input", { type: "checkbox", checked: answer.found[name],
        onchange: (event) => drawBackground({ [name]: event.target.checked }) }), t(`app.${name}`)),
      hint(t(`app.${name}_hint`)))));
  };
  if (!first) drawBackground();

  const form = el("form", { class: "panel", novalidate: true,
    onsubmit: async (event) => {
      event.preventDefault();
      connect.disabled = true;
      const answer = await ask("connect", { server: server.value, key: key.value });
      if (!answer) return;
      connect.disabled = false;
      if (answer.failure) {
        problem.replaceChildren(failed(answer.failure));
        return;
      }
      home = answer.found;
      forget();
      started(await core("start"));
      open("home");
    } },
    el("label", {}, el("b", {}, t("app.server")), server, hint(t("app.server_hint"))),
    el("label", {}, el("b", {}, t("app.key")), key,
      hint(t(app.connected ? "app.key_keep" : "app.key_hint"))),
    el("label", { class: "check" }, el("input", { type: "checkbox",
      onchange: (event) => { key.type = event.target.checked ? "text" : "password"; } }),
      t("app.key_show")),
    problem, connect);
  const languages = el("section", { class: "panel" }, el("label", {}, el("b", {}, t("app.language")), language),
    el("label", {}, el("b", {}, t("app.theme")), theme),
    first ? null : background);
  const heading = title(t(first ? "app.connect_title" : "app.settings"));
  $("main").append(el("div", { class: "settings stack" },
    first ? el("div", { class: "welcome" }, el("div", { class: "mark", "aria-hidden": "true" }, "CD"), heading)
      : head(heading),
    form, languages,
    first ? null : el("section", { class: "panel" },
      el("button", { type: "button", class: "plain", onclick: async () => {
        const answer = await ask("disconnect");
        if (answer?.failure) problem.replaceChildren(failed(answer.failure));
        if (!answer?.found) return;
        home = null;
        forget();
        started(answer.found);
        $("foot").replaceChildren();
        open("connect");
      } }, t("app.disconnect")), hint(t("app.disconnect_hint"))),
    hint(`Mela Company Desk ${app.version}`)));
  if (app.problem) problem.append(failed(app.problem));
  if (first) (app.server ? key : server).focus();
  else heading.focus({ preventScroll: true });
}

function started(found) {
  app = found;
  document.documentElement.lang = app.language;
  paint();
}

// -- the keyboard ---------------------------------------------------------------

document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    $("search")?.select();
    $("search")?.focus();
  } else if (event.key === "Escape") {
    back();
  } else if (event.key.startsWith("Arrow") && event.target.classList?.contains("push")) {
    const next = nearest([...document.querySelectorAll(".push")].filter((one) => one.offsetParent), event.target, event.key);
    if (next) {
      event.preventDefault();
      next.focus();
    }
  }
});

/** The next action in the direction of an arrow, as they stand on the screen. */
function nearest(buttons, from, key) {
  const here = from.getBoundingClientRect();
  const far = (button) => {
    const box = button.getBoundingClientRect();
    const [ahead, aside] = {
      ArrowRight: [box.left - here.right, box.top - here.top],
      ArrowLeft: [here.left - box.right, box.top - here.top],
      ArrowDown: [box.top - here.bottom, box.left - here.left],
      ArrowUp: [here.top - box.bottom, box.left - here.left],
    }[key];
    // What is straight ahead comes before what is closer, but in another column.
    return ahead < -1 ? Infinity : ahead + 4 * Math.abs(aside);
  };
  const found = buttons.map((button) => [far(button), button]).sort((a, b) => a[0] - b[0])[0];
  return found && found[0] < Infinity ? found[1] : undefined;
}

core("start").then((found) => {
  started(found);
  open(app.connected ? "home" : "connect");
}, (failure) => { $("main").append(String(failure.message ?? failure)); });
