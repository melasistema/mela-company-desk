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

const screens = { connect: drawConnect, settings: drawConnect, home: drawHome, list: drawList,
                  company: drawCompany, document: drawDocument, assistant: drawAssistant, alerts: drawAlerts,
                  briefing: drawBriefing };

function show() {
  turn += 1;
  const now = trail.at(-1);
  drawBar(now.screen);
  $("main").replaceChildren();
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
  return el("div", { class: "failure", role: "alert" }, el("p", {}, message),
    more ? el("small", {}, more) : null,
    again ? el("button", { class: "plain", onclick: again }, t("app.again")) : null,
    again && (key || trail.at(-1).screen === "home")
      ? el("button", { class: "plain", onclick: () => open("settings") }, t("app.settings")) : null);
}

let saying;
function say(text) {
  $("said").textContent = text;
  clearTimeout(saying);
  saying = setTimeout(() => { $("said").textContent = ""; }, 6000);
}

const title = (text) => el("h1", { tabindex: "-1" }, text);

// -- the bar and the foot -------------------------------------------------------

function drawBar(screen) {
  if (screen === "connect" || !home) {
    $("bar").replaceChildren(...(trail.length > 1 ? [backButton()] : []));
    return;
  }
  $("bar").replaceChildren(
    ...(trail.length > 1 ? [backButton()] : []),
    el("button", { class: "who", title: t("app.home"), onclick: () => open("home") },
      el("b", {}, home.company), el("span", {}, home.roles)),
    searchField({
      id: "search", label: t(home.companies ? "app.search" : "app.search_actions"),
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
    home.assistant ? el("button", { class: "icon", onclick: () => {
      if (screen !== "assistant") open("assistant");
    } }, t("app.assistant")) : "",
    home.alerts ? el("button", { class: "icon", id: "to-check", onclick: () => {
      if (screen !== "alerts") open("alerts");
    } }, t("app.to_check")) : "",
    el("button", { class: "icon", onclick: () => { if (screen !== "settings") open("settings"); } },
      t("app.settings")));
}

const backButton = () =>
  el("button", { class: "icon", title: t("app.back"), "aria-label": t("app.back"), onclick: back }, "←");

/** What the app found on its own in the background, so nothing is asked here. */
async function refreshCount() {
  const count = await core("open_findings").catch(() => null);
  $("to-check")?.replaceChildren(t("app.to_check"), ...(count ? [" ", el("b", {}, String(count))] : []));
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
    ...found.fine.map((one) => el("span", { class: one.stale ? "old" : null }, `${one.source} ${one.time}`)),
    ...found.lines.filter((line) => !line.warn).map((line) => el("span", {}, line.text)));
}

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
  return el("div", { class: "search" }, input, list);
}

// -- the start page -------------------------------------------------------------

async function drawHome(now) {
  if (!home) {
    $("main").append(el("p", { class: "soft" }, t("app.loading")));
    const answer = await ask("home");
    if (!answer) return;
    if (answer.failure) {
      $("main").replaceChildren(failed(answer.failure, show));
      return;
    }
    home = answer.found;
    drawBar("home");
  }
  const all = home.sections.flatMap((section) => section.buttons);
  const favourites = home.favourites.map((name) => all.find((b) => b.name === name)).filter(Boolean);
  const department = (name, buttons) => el("section", { class: "department" }, el("h2", {}, name),
    el("div", { class: "tiles" }, buttons.map(tile)));
  $("main").replaceChildren(
    ...(home.briefing ? [el("button", { class: "plain briefing", onclick: () => open("briefing") },
      t("app.briefing"))] : []),
    ...(favourites.length ? [department(t("app.favourites"), favourites)] : []),
    ...home.sections.map((section) => department(section.title, section.buttons)),
    ...(all.length ? [] : [el("p", {}, t("app.no_buttons"))]));
  settle(now);
  $("search")?.focus({ preventScroll: true });
}

function tile(button) {
  const on = home.favourites.includes(button.name);
  const label = t(on ? "app.unpin" : "app.pin");
  return el("div", { class: "tile" },
    el("button", { class: "push", onclick: () => open("list", { name: button.name }) }, button.title),
    el("button", { class: "pin", title: label, "aria-label": `${label}: ${button.title}`,
      "aria-pressed": String(on), onclick: async () => {
        trail.at(-1).scroll = window.scrollY;
        try {
          home.favourites = await core("pin", { name: button.name, on: !on });
          show();
        } catch (failure) {
          say(failure.message ?? String(failure));
        }
      } }, on ? "★" : "☆"));
}

// -- a list ---------------------------------------------------------------------

const wanted = ({ name, arguments: given, sort, page, company }) =>
  ({ name, arguments: given ?? {}, sort, page, company });

async function drawList(now) {
  const heading = title(now.title ?? t("app.loading"));
  const exporting = el("button", { class: "plain", disabled: true, onclick: () => save(now, exporting) },
    t("app.export"));
  const fields = el("div", { class: "fields" });
  const result = el("div", { "aria-live": "polite" });
  $("main").append(el("div", { class: "head" },
    el("div", { class: "grow" }, heading, now.about ? el("p", { class: "soft" }, now.about) : null),
    exporting), fields, result);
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
      const typed = ["app.error.number", "app.error.amount"].includes(answer.failure.code);
      result.replaceChildren(failed(answer.failure, typed ? null : load));
      return;
    }
    const { found } = answer;
    heading.textContent = now.title = found.title;
    // Only once, so that a field does not lose the focus while somebody uses it.
    if (!drawn) {
      fields.replaceChildren(...found.fields.map((field) => control(field, now, load)));
      if (found.waits) fields.querySelector("input")?.focus();
    }
    drawn = true;
    exporting.disabled = Boolean(found.waits) || found.table.rows.length === 0;
    if (found.waits) {
      result.replaceChildren(el("p", { class: "soft" }, found.waits));
      return;
    }
    const turned = (page) => { now.page = page; window.scrollTo(0, 0); load(); };
    // What a search found is read, in the order of how well it fits. A list is compared.
    const hits = found.table.columns.some((column) => column.name === "excerpt");
    result.replaceChildren(...(hits ? drawHits(found.table, turned) : drawTable(found.table, {
      sort: now.sort, sorted: (sort) => { now.sort = sort; now.page = 1; load(); }, turned })),
    ...(found.see_also?.length ? [el("p", { class: "also" }, `${t("app.see_also")}: `,
      found.see_also.map((one, i) => [i ? ", " : null, documentLink(one.title, one.id)]).flat())] : []));
    settle(now);
  };
  load();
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
    return el("label", {}, field.title, searchField({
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
    return el("label", {}, el("input", { type: "checkbox", checked: field.value === true,
      onchange: (event) => set(event.target.checked) }), field.title);
  }
  if (field.choices.length) {
    return el("label", {}, field.title, el("select", { onchange: (event) => set(event.target.value) },
      field.choices.map((choice) => el("option", { value: choice.value,
        selected: choice.value === field.value }, choice.title))));
  }
  const figure = field.type === "integer" || field.type === "decimal";
  const words = field.type === "string";
  return el("label", {}, field.title, el("input", {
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
  const notes = table.notes.map((note) => el("p", { class: "note" }, note));
  if (!table.rows.length) return notes.length ? notes : [el("p", { class: "soft" }, t("app.empty"))];
  return [...notes, ...table.rows.map((row) => {
    const said = Object.fromEntries(table.columns.map((column, i) => [column.name, row.cells[i]]));
    const about = table.columns.filter(({ name }) => said[name] && !["title", "excerpt"].includes(name))
      .map(({ name, title }) => name === "page" ? t("app.document_page", { page: said.page })
        : name === "modified" ? `${title} ${said.modified}` : said[name]);
    return el("article", { class: "hit" },
      el("h2", {}, row.document === null ? said.title
        : documentLink(said.title, row.document, row.document_page)),
      el("p", { class: "soft" }, about.join(" · ")), el("p", {}, said.excerpt));
  }), drawPages(table, turned)].filter(Boolean);
}

/** `most`: only the first rows, on the page of a company. */
function drawTable(table, { sort, sorted, turned, most }) {
  const notes = table.notes.map((note) => el("p", { class: "note" }, note));
  if (!table.rows.length) return notes.length ? notes : [el("p", { class: "soft" }, t("app.empty"))];
  const head = table.columns.map((column) => {
    const mine = sort?.column === column.name;
    const next = { column: column.name, descending: mine ? !sort.descending : column.figure };
    return el("th", { scope: "col", class: column.figure ? "figure" : null,
      "aria-sort": mine ? (sort.descending ? "descending" : "ascending") : null },
      sorted ? el("button", { onclick: () => sorted(next) },
        column.title + (mine ? (sort.descending ? " ↓" : " ↑") : "")) : column.title);
  });
  const rows = table.rows.slice(0, most).map((row) => el("tr", {}, row.cells.map((cell, i) => {
    const column = table.columns[i];
    const shown = column.name === "company" && row.company !== null
      ? el("button", { class: "link", onclick: () => open("company", { id: row.company }) }, cell)
      : column.name === "title" && row.document !== null
        ? documentLink(cell, row.document, row.document_page) : cell;
    // A date or a number of a document stays on one line.
    return el("td", { class: column.figure ? "figure" : cell.length < 20 ? "short" : null }, shown);
  })));
  return [...notes,
    most && !table.totals.length ? null : el("div", { class: "summary" },
      most ? null : el("span", {}, table.count),
      table.totals.map((total) => el("span", {}, `${total.title} `, el("b", {}, total.value)))),
    el("div", { class: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, head)), el("tbody", {}, rows))),
    drawPages(table, turned)].filter(Boolean);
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

async function drawCompany(now) {
  $("main").append(el("p", { class: "soft" }, t("app.loading")));
  const answer = await ask("company", { id: now.id });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  const lists = found.lists.map((list) => ({ ...list, node: el("section", { class: "about" },
    el("h2", {}, list.title), el("p", { class: "soft" }, t("app.loading"))) }));
  const fact = (name, value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
  $("main").replaceChildren(
    el("div", { class: "head" }, el("div", { class: "grow" }, heading,
      el("p", { class: "soft" }, found.kinds))),
    ...found.notes.map((note) => el("p", { class: "note" }, note)),
    el("dl", { class: "facts" }, found.facts.map((one) => fact(one.title, one.value)),
      found.systems.length ? fact(found.systems_title,
        found.systems.map((one) => `${one.name} (${one.ids})`).join(", ")) : null),
    ...lists.map((list) => list.node));
  heading.focus({ preventScroll: true });
  await Promise.all(lists.map((list) => fill(list, now.id, found.title)));
  if (trail.at(-1) === now) settle(now);
}

// -- one document ---------------------------------------------------------------

/** Its text, as the search reads it. The file itself stays where the company keeps it. */
async function drawDocument(now) {
  $("main").append(el("p", { class: "soft" }, t("app.loading")));
  const answer = await ask("document", { id: now.id, part: now.part, page: now.page });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  const fact = (name, value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
  let there = null;
  const text = found.passages.flatMap((passage) => {
    const place = passage.place ? el("p", { class: "place" }, passage.place) : null;
    if (passage.page === now.page) there ??= place;
    return [place, passage.heading ? el("h2", {}, passage.heading) : null,
      el("p", { class: "text" }, passage.text)];
  });
  const turned = (part) => { now.part = part; now.page = undefined; window.scrollTo(0, 0); show(); };
  const pages = () => drawPages({ place: found.place, page: found.part, pages: found.parts }, turned);
  $("main").replaceChildren(...[
    el("div", { class: "head" }, el("div", { class: "grow" }, heading,
      found.description ? el("p", { class: "soft" }, found.description) : null)),
    ...found.notes.map((note) => el("p", { class: "note" }, note)),
    el("dl", { class: "facts" }, found.facts.map((one) => fact(one.title, one.value)),
      found.companies.length ? fact(t("app.document_companies"), el("span", {},
        found.companies.map((one, i) => [i ? ", " : null, home.companies ? el("button", { class: "link",
          onclick: () => open("company", { id: one.id }) }, one.title) : one.title]).flat()
          .filter(Boolean))) : null),
    pages(), found.passages.length ? el("article", { class: "paper" }, text) : null, pages(),
  ].filter(Boolean));
  heading.focus({ preventScroll: true });
  if (now.scroll) settle(now);
  // The first page is where it opens anyway, with what the document is above it.
  else if (there && now.page > 1) there.scrollIntoView();
}

// -- what there is to check -----------------------------------------------------

async function drawAlerts(now) {
  const heading = title(t("app.to_check"));
  const result = el("div", {}, el("p", { class: "soft" }, t("app.loading")));
  $("main").append(el("div", { class: "head" }, el("div", { class: "grow" }, heading,
    el("p", { class: "soft" }, t("app.to_check_hint")))), result);
  heading.focus({ preventScroll: true });
  const answer = await ask("alerts");
  if (!answer) return;
  if (answer.failure) {
    result.replaceChildren(failed(answer.failure, show));
    return;
  }
  refreshCount();
  const one = (found) => el("li", { class: "hit" },
    el("p", {}, found.document
      ? el("button", { class: "link", onclick: () => open("document", { id: found.document }) }, found.text)
      : found.company
        ? el("button", { class: "link", onclick: () => open("company", { id: found.company }) }, found.text)
        : found.text),
    found.to_do ? el("p", { class: "soft" }, found.to_do) : null);
  result.replaceChildren(...answer.found.checks.map((check) => el("section", { class: "department" },
    el("h2", {}, check.title),
    check.findings.length ? el("ul", { class: "findings" }, check.findings.map(one)) : null,
    check.note ? el("p", { class: check.failed ? "note" : "soft" }, check.note) : null)));
  settle(now);
}

// -- the briefing ---------------------------------------------------------------

/** `now.id`: an earlier one. */
async function drawBriefing(now) {
  $("main").append(el("p", { class: "soft" }, t("app.loading")));
  const answer = await ask("briefing", { id: now.id });
  if (!answer) return;
  if (answer.failure) {
    $("main").replaceChildren(failed(answer.failure, show));
    return;
  }
  const { found } = answer;
  const heading = title(found.title);
  const action = (one) => el("li", { class: "hit" },
    el("p", {}, el("span", { class: `severity ${one.severity}` }, one.label), " ",
      one.company ? el("button", { class: "link", onclick: () => open("company", { id: one.company }) }, one.title)
        : el("b", {}, one.title)),
    el("p", {}, one.text), one.to_do ? el("p", { class: "soft" }, one.to_do) : null);
  $("main").replaceChildren(...[
    el("div", { class: "head" }, el("div", { class: "grow" }, heading, el("p", { class: "soft" }, found.by))),
    ...found.notes.map((note) => el("p", { class: "note" }, note)),
    el("div", { class: "paper summed" }, found.sections.map((one) =>
      el("p", { class: "text" }, el("b", {}, one.title), ` ${one.text}`))),
    el("section", { class: "about" }, el("h2", {}, t("briefing.to_do")),
      found.actions.length ? el("ul", { class: "findings" }, found.actions.map(action))
        : el("p", { class: "soft" }, t("briefing.no_actions")),
      found.more ? el("p", { class: "soft" }, found.more) : null),
    ...found.sections.filter((one) => one.table).map((one) =>
      el("section", { class: "about" }, el("h2", {}, one.title), drawTable(one.table, { most: one.table.rows.length }))),
    found.earlier.length ? el("p", { class: "also" }, `${t("app.briefing_earlier")}: `,
      found.earlier.map((one, i) => [i ? ", " : null, el("button", { class: "link",
        onclick: () => open("briefing", { id: one.id }) }, one.title)]).flat()) : null,
  ].filter(Boolean));
  heading.focus({ preventScroll: true });
  settle(now);
}

const FEW = 8;

/** One list on the page of a company. An empty one takes one line, under the others. */
async function fill(list, company, about) {
  const answer = await ask("list", { name: list.name, company });
  if (!answer) return;
  const name = el("h2", { class: "grow" }, list.title);
  if (answer.failure) {
    list.node.replaceChildren(name, failed(answer.failure, () => fill(list, company, about)));
    return;
  }
  const { table } = answer.found;
  if (!table.rows.length) {
    list.node.className = "none";
    list.node.replaceChildren(el("b", {}, list.title), ` ${table.notes.join(" ") || t("app.empty")}`);
    return;
  }
  const more = table.rows.length > FEW || table.pages > 1 || answer.found.fields.length > 0;
  list.node.replaceChildren(el("div", { class: "head" }, name, more
    ? el("button", { class: "link", onclick: () => open("list", { name: list.name, company, about }) },
      `${table.count} →`) : null),
    ...drawTable(table, { most: FEW }));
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
  const heading = title(t("app.assistant"));
  const again = el("button", { class: "plain", id: "again", onclick: () => { forget(); show(); } },
    t("app.new_talk"));
  const fitting = el("p", { class: "fitting" });
  let round = 0;
  const field = el("textarea", { id: "question", rows: 2, maxlength: 4000, "aria-label": t("app.question"),
    oninput: async () => {
      talk.draft = field.value;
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
  const offer = (found) => fitting.replaceChildren(...(found.length ? [`${t("app.fitting")} `,
    ...found.flatMap((one, i) => [i ? ", " : "", el("button", { type: "button", class: "link",
      onclick: () => open("list", { name: one.name }) }, one.title)])] : []));
  const send = () => { round += 1; offer([]); question(); };
  $("main").replaceChildren(
    el("div", { class: "head" }, el("div", { class: "grow" }, heading), again),
    el("div", { id: "talk" }),
    el("form", { class: "ask", onsubmit: (event) => { event.preventDefault(); send(); } }, fitting,
      el("div", {}, field, el("button", { class: "plain main", id: "send" }, t("app.ask")),
        el("button", { type: "button", class: "plain", id: "stop",
          onclick: () => core("stop").catch(() => {}) }, t("app.stop")))));
  drawTalk();
  settle(now);
}

function drawTalk() {
  const field = $("question");
  if (!field) return;
  $("talk").replaceChildren(...(talk.items.length ? talk.items.map(drawItem)
    : [el("p", { class: "soft" }, t("app.assistant_hint")),
       el("p", { class: "soft" }, t("app.assistant_example"))]));
  $("again").hidden = !talk.items.length;
  $("send").hidden = Boolean(talk.working);
  $("stop").hidden = !talk.working;
  field.placeholder = t(talk.items.length ? "app.follow_up" : "app.question");
  field.value = talk.draft;
  field.focus({ preventScroll: true });
}

function drawItem(item) {
  item.node = el("article", { class: "item" }, el("h2", {}, item.text));
  if (item.failure) {
    // The same words again, unless another question is at work.
    item.node.append(failed(item.failure, talk.working ? null : () => {
      talk.draft = item.text;
      talk.items = talk.items.filter((one) => one !== item);
      question();
    }));
  } else if (item.stopped) item.node.append(el("p", { class: "soft" }, t("app.stopped")));
  else if (item.answer) item.node.append(...drawAnswer(item.answer));
  else item.node.append(drawSteps(item));
  return item.node;
}

const drawSteps = (item) => el("div", { class: "steps", role: "status" },
  item.steps.map((step, i) => el("p", { class: "soft" },
    `${i === item.steps.length - 1 && item.now === "tool" ? "…" : "✓"} ${step}`)),
  el("p", {}, item.now === "tool" ? null : `${t(`progress.${item.now}`)} `,
    // Not read aloud each second.
    el("span", { class: "soft waited", "aria-hidden": "true" }, waited(item))));

function drawAnswer(answer) {
  return [
    el("div", { class: answer.ok ? "answer" : "note" }, answer.nodes.map(drawNode)),
    answer.check ? el("p", { class: answer.check.warn ? "note" : "fine" },
      `${answer.check.warn ? "" : "✓ "}${answer.check.text}`) : null,
    answer.sources.length ? el("p", {}, `${t("ask.documents")} `, answer.sources.flatMap((one, i) => [
      i ? "; " : "", named(one), one.place ? `, ${one.place}` : ""])) : null,
    answer.used.length ? el("section", { class: "behind" }, el("h3", {}, t("app.behind")),
      answer.used.map((one) => el("details", { open: one.table?.rows.length <= FEW },
        el("summary", {}, one.title, one.about ? el("span", { class: "soft" }, ` ${one.about}`) : null),
        one.table ? drawTable(one.table, {}) : one.passages.map(drawPassage)))) : null,
    el("p", { class: "soft by" }, answer.by)].filter(Boolean);
}

const named = (one) => one.id ? documentLink(one.title, one.id, one.page ?? undefined) : one.title;

const drawPassage = (one) => el("div", { class: "hit" }, el("p", {}, named(one),
  one.place ? el("span", { class: "soft" }, ` ${one.place}`) : null), el("p", { class: "text" }, one.text));

/** What the assistant wrote. The app's core has made elements of a few kinds of it, or text. */
function drawNode(node) {
  if (typeof node === "string") return node;
  const made = el(node.tag, { start: node.start }, node.children.map(drawNode));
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
  const connect = el("button", { class: "plain main" }, t("app.connect"));
  const language = el("select", { onchange: async () => {
    const answer = await ask("language", { code: language.value });
    if (answer?.failure) problem.replaceChildren(failed(answer.failure));
    if (!answer?.found) return;
    started(answer.found);
    // The titles of the buttons are in the language too.
    if (home) {
      home = (await ask("home"))?.found ?? null;
      refreshSources();
    }
    show();
  } }, el("option", { value: "" }, t("app.language_system")),
    app.languages.map((one) => el("option", { value: one.code }, one.name)));
  language.value = app.chosen;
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

  $("main").append(el("form", { class: first ? "connect" : null, novalidate: true,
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
    title(t(first ? "app.connect_title" : "app.settings")),
    el("label", {}, el("b", {}, t("app.server")), server, hint(t("app.server_hint"))),
    el("label", {}, el("b", {}, t("app.key")), key,
      hint(t(app.connected ? "app.key_keep" : "app.key_hint"))),
    el("label", { class: "check" }, el("input", { type: "checkbox",
      onchange: (event) => { key.type = event.target.checked ? "text" : "password"; } }),
      t("app.key_show")),
    problem, connect,
    el("label", {}, el("b", {}, t("app.language")), language),
    first ? null : background,
    first ? null : el("div", { class: "field" },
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
    el("div", { class: "field" }, hint(`Mela Company Desk ${app.version}`))));
  if (app.problem) problem.append(failed(app.problem));
  (app.server ? key : server).focus();
}

function started(found) {
  app = found;
  document.documentElement.lang = app.language;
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
    // The buttons of the start page, as they stand on the screen.
    const all = [...document.querySelectorAll(".push")];
    const here = event.target.getBoundingClientRect();
    const next = {
      ArrowRight: () => all[all.indexOf(event.target) + 1],
      ArrowLeft: () => all[all.indexOf(event.target) - 1],
      ArrowDown: () => nearest(all.filter((b) => b.getBoundingClientRect().top > here.bottom - 1), here, 1),
      ArrowUp: () => nearest(all.filter((b) => b.getBoundingClientRect().bottom < here.top + 1), here, -1),
    }[event.key]?.();
    if (next) {
      event.preventDefault();
      next.focus();
    }
  }
});

function nearest(buttons, here, way) {
  const box = (button) => button.getBoundingClientRect();
  const row = Math.min(...buttons.map((b) => way * box(b).top));
  return buttons.filter((b) => Math.abs(way * box(b).top - row) < 2)
    .sort((a, b) => Math.abs(box(a).left - here.left) - Math.abs(box(b).left - here.left))[0];
}

core("start").then((found) => {
  started(found);
  open(app.connected ? "home" : "connect");
}, (failure) => { $("main").append(String(failure.message ?? failure)); });
