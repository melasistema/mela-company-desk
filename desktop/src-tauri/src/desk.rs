//! Everything the page can ask for. It gets texts and names, and never the key.

use std::{collections::BTreeMap, path::{Path, PathBuf}, sync::Mutex};

use reqwest::Method;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Map, Value, json};
use tokio::sync::Notify;

use crate::{
    alerts::{self, Notice, Seen},
    briefing,
    chat::{self, May},
    client::{Client, Failure, Server, worded},
    home,
    i18n::{self, LANGUAGES, Language},
    settings::{self, Settings, Unusable, Vault},
    table::{self, text, time},
};

/// The buttons, as `GET /desk` describes them.
#[derive(Clone, Default, Deserialize)]
struct Layout {
    sections: Vec<Section>,
    company_page: Vec<Button>,
    companies: bool,
    /// Whether the text of a document can be opened. Not there on a server without documents.
    #[serde(default)]
    documents: bool,
    /// Whether there is a model, and this caller may use it.
    #[serde(default)]
    assistant: bool,
    /// Questions to start from. Not there on an older server.
    #[serde(default)]
    examples: Vec<Example>,
    /// Whether there is something for this caller in /alerts. Not there on an older server.
    #[serde(default)]
    alerts: bool,
    /// Whether there is a briefing that this caller may read. Not there on an older server.
    #[serde(default)]
    briefing: bool,
    /// The day of the latest.
    #[serde(default)]
    briefing_of: Option<String>,
    /// What is above the buttons. Not there if the company has not set it, or on an older server.
    #[serde(default)]
    home: Option<Home>,
}

#[derive(Clone, Deserialize, Serialize)]
struct Example {
    question: String,
    icon: Option<String>,
}

#[derive(Clone, Default, Deserialize)]
struct Home {
    /// The names of buttons.
    figures: Vec<String>,
    lead: Option<String>,
    lead_list: Option<String>,
}

#[derive(Clone, Deserialize)]
struct Section {
    title: String,
    /// For the bar at the side. An older server gives neither this nor an icon.
    #[serde(default)]
    short: Option<String>,
    #[serde(default)]
    icon: Option<String>,
    buttons: Vec<Button>,
    /// What its page shows besides the buttons. Not there on an older server.
    #[serde(default)]
    page: Vec<Panel>,
}

/// A part of the page of a department.
#[derive(Clone, Deserialize)]
struct Panel {
    /// "figure", "chart", "ranking", "table", "documents", "search" or "findings".
    #[serde(rename = "as")]
    look: String,
    /// The button whose list it is. What was found has none.
    #[serde(default)]
    show: Option<String>,
    #[serde(default)]
    title: Option<String>,
    /// In the narrow column, where there are two.
    #[serde(default)]
    beside: bool,
    /// Of what was found, the kinds that belong here.
    #[serde(default)]
    events: Vec<String>,
}

#[derive(Clone, Deserialize)]
struct Button {
    name: String,
    title: String,
    params: Vec<Param>,
    /// On the page of a company: "supplier" or "customer". None: for every company.
    #[serde(default)]
    side: Option<String>,
    /// There too: "figure", "chart", "documents", or else a table. An older server says nothing.
    #[serde(default, rename = "as")]
    look: Option<String>,
}

#[derive(Clone, Deserialize)]
struct Param {
    name: String,
    title: String,
    #[serde(rename = "type")]
    kind: String,
    required: bool,
    #[serde(default)]
    default: Value,
    #[serde(default)]
    min: Value,
    #[serde(default)]
    max: Value,
    #[serde(default)]
    choices: Vec<String>,
    /// What a choice is called, where the company has its own word for it.
    #[serde(default)]
    choice_titles: BTreeMap<String, String>,
    max_length: Option<usize>,
}

impl Layout {
    fn button(&self, name: &str) -> Option<&Button> {
        self.sections.iter().flat_map(|s| &s.buttons).chain(&self.company_page)
            .find(|button| button.name == name)
    }

    /// None: of a newer server, or without the button that it needs.
    fn panel(&self, panel: &Panel) -> Option<Value> {
        let button = panel.show.as_ref().and_then(|name| self.button(name));
        let there = match panel.look.as_str() {
            "findings" => self.alerts && !panel.events.is_empty(),
            "search" => self.search().is_some(),
            "figure" | "chart" | "ranking" | "table" | "documents" => button.is_some(),
            _ => false,
        };
        there.then(|| json!({
            "look": panel.look, "name": button.map(|b| &b.name), "beside": panel.beside, "events": panel.events,
            "title": panel.title.as_ref().or(button.map(|b| &b.title))}))
    }

    /// The button that searches the documents: a word typed at the top goes there too.
    fn search(&self) -> Option<&Button> {
        self.button("search_documents").filter(|b| b.params.iter().any(|p| p.name == "query"))
    }
}

#[derive(Deserialize)]
struct Info {
    company: String,
}

#[derive(Deserialize)]
struct Me {
    roles: Vec<String>,
}

#[derive(Deserialize)]
struct Sources {
    sources: Vec<Source>,
    load: Load,
}

#[derive(Deserialize)]
struct Source {
    name: String,
    status: String,
    synced_at: Option<String>,
    stale: bool,
}

#[derive(Deserialize)]
struct Load {
    status: String,
    loaded_at: Option<String>,
}

#[derive(Deserialize)]
struct Found {
    companies: Vec<Hit>,
}

#[derive(Deserialize)]
struct Hit {
    company_id: i64,
    company: String,
    vat_id: Option<String>,
    city: Option<String>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Ask {
    name: String,
    arguments: Map<String, Value>,
    sort: Option<Sort>,
    page: Option<u64>,
    /// On the page of this company.
    company: Option<i64>,
    /// Only the columns that matter most, on that page.
    brief: bool,
    /// The same on the page of a department, where there are only a few rows.
    panel: bool,
}

#[derive(Deserialize, Serialize)]
struct Sort {
    column: String,
    descending: bool,
}

struct State {
    settings: Settings,
    /// None: the keychain has not been read yet.
    key: Option<Option<String>>,
    layout: Layout,
    seen: Seen,
    /// None: not asked yet.
    open: Option<usize>,
}

pub struct Desk {
    file: PathBuf,
    vault: Box<dyn Vault>,
    client: Client,
    state: Mutex<State>,
    /// Ends the question at work.
    stop: Notify,
}

type Answer = Result<Value, Failure>;

impl Desk {
    pub fn new(file: PathBuf, vault: Box<dyn Vault>) -> Self {
        let state = State {
            settings: Settings::load(&file), key: None, layout: Layout::default(),
            seen: Seen::load(&seen_file(&file)), open: None };
        Self { file, vault, client: Client::new(), state: Mutex::new(state), stop: Notify::new() }
    }

    /// The one entrance for the page.
    pub async fn call(&self, command: &str, given: Value) -> Answer {
        let word = |name: &str| given[name].as_str().unwrap_or_default().to_string();
        match command {
            "start" => self.start(),
            "connect" => self.connect(&word("server"), &word("key")).await,
            "disconnect" => self.disconnect(),
            "language" => self.set_language(&word("code")),
            "theme" => self.set_theme(&word("code")),
            "home" => self.home().await,
            "pin" => self.pin(&word("name"), given["on"] == true),
            "figure" => self.figure(&word("name"), given["company"].as_i64()).await,
            "chart" => self.chart(&word("name"), given["company"].as_i64()).await,
            "ranking" => self.ranking(&word("name")).await,
            "lead" => self.lead().await,
            "attention" => self.attention(&given["events"]).await,
            "sources" => self.sources().await,
            "alerts" => self.alerts().await,
            "briefing" => self.briefing(&given["id"]).await,
            "open_findings" => Ok(json!(self.open_findings())),
            "actions" => Ok(self.actions(&word("text"))),
            "companies" => self.companies(&word("text")).await,
            "company" => self.company(given["id"].as_i64().unwrap_or_default()).await,
            "company_findings" => self.company_findings(given["id"].as_i64().unwrap_or_default()).await,
            "document" => self.document(given).await,
            "list" => self.list(given).await,
            "fitting" => Ok(self.fitting(&word("text"))),
            "stop" => {
                self.stop.notify_waiters();
                Ok(Value::Null)
            }
            _ => Err(self.failure("error.path", &[])),
        }
    }

    // -- the state ------------------------------------------------------------

    fn state(&self) -> std::sync::MutexGuard<'_, State> {
        // Whatever panicked, what is remembered is still whole: each change is one assignment.
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn language(&self) -> &'static Language {
        let chosen = self.state().settings.language.clone();
        if chosen.is_empty() { i18n::of_the_system() } else { i18n::language(&chosen) }
    }

    fn failure(&self, key: &str, values: &[(&str, &str)]) -> Failure {
        Failure::new(self.language(), key, values)
    }

    fn change(&self, edit: impl FnOnce(&mut Settings)) -> Result<(), Failure> {
        let mut new = self.state().settings.clone();
        edit(&mut new);
        new.save(&self.file)
            .map_err(|e| self.failure("app.error.save", &[("reason", &e.to_string())]))?;
        self.state().settings = new;
        Ok(())
    }

    fn key(&self) -> Result<Option<String>, Failure> {
        // Locked while it reads: the window and the check in the background both start with this,
        // and the system should ask for its password once.
        let found = {
            let mut state = self.state();
            match state.key.clone() {
                Some(known) => return Ok(known),
                None => self.vault.read().inspect(|found| state.key = Some(found.clone())),
            }
        };
        found.map_err(|e| self.failure("app.error.keychain", &[("reason", &e)]))
    }

    fn server(&self) -> Result<Server, Failure> {
        let address = self.state().settings.server.clone();
        match self.key()? {
            // The file could have been changed by hand.
            Some(key) if settings::address(&address).as_deref() == Ok(&address) => {
                Ok(Server { address, key, language: self.language() })
            }
            _ => Err(self.failure("app.error.key_needed", &[])),
        }
    }

    fn read<T: DeserializeOwned>(&self, found: Value) -> Result<T, Failure> {
        serde_json::from_value(found).map_err(|_| self.too_different())
    }

    fn too_different(&self) -> Failure {
        self.failure("app.error.version", &[("app", env!("CARGO_PKG_VERSION"))])
    }

    // -- the start and the settings -------------------------------------------

    fn start(&self) -> Answer {
        let language = self.language();
        // A keychain that cannot be read is shown on the screen that asks for the key.
        let (has_key, problem) = match self.key() {
            Ok(key) => (key.is_some(), None),
            Err(failure) => (false, Some(failure)),
        };
        let settings = self.state().settings.clone();
        let languages: Vec<Value> = LANGUAGES.values()
            .map(|l| json!({"code": l.code, "name": l.name})).collect();
        Ok(json!({
            "language": language.code, "texts": language.texts, "chosen": settings.language,
            "theme": settings.theme,
            "languages": languages, "server": settings.server,
            "connected": has_key && !settings.server.is_empty(), "problem": problem,
            "version": env!("CARGO_PKG_VERSION")}))
    }

    async fn connect(&self, typed: &str, key: &str) -> Answer {
        let address = settings::address(typed).map_err(|e| self.failure(match e {
            Unusable::NotAnAddress => "app.error.address",
            Unusable::Insecure => "app.error.insecure",
        }, &[]))?;
        let given = key.trim();
        let key = if !given.is_empty() {
            if !given.bytes().all(|b| b.is_ascii_graphic()) {
                return Err(self.failure("app.error.key_characters", &[]));
            }
            // What is easily pasted instead of a key: the line of the server's .env, or the id.
            if given.contains(',') || given.starts_with("API_KEYS=") {
                return Err(self.failure("app.error.key_several", &[]));
            }
            if given.len() == 12 && given.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Err(self.failure("app.error.key_id", &[]));
            }
            given.to_string()
        } else if address == self.state().settings.server {
            self.key()?.ok_or_else(|| self.failure("app.error.key_needed", &[]))?
        } else {
            // The key of one server is not shown to another.
            return Err(self.failure("app.error.key_needed", &[]));
        };
        let server = Server { address: address.clone(), key: key.clone(), language: self.language() };
        let (layout, home) = self.look(&server).await?;
        let before = self.state().settings.server.clone();
        if before != address || self.key().ok().flatten().as_ref() != Some(&key) {
            self.forget();
        }
        if !given.is_empty() {
            self.vault.write(&key)
                .map_err(|e| self.failure("app.error.keychain", &[("reason", &e)]))?;
        }
        self.change(|settings| settings.server = address)?;
        let mut state = self.state();
        state.key = Some(Some(key));
        state.layout = layout;
        Ok(home)
    }

    /// What another key was shown says nothing about this one.
    fn forget(&self) {
        let mut state = self.state();
        state.seen = Seen::default();
        state.open = None;
        let _ = std::fs::remove_file(seen_file(&self.file));
    }

    fn disconnect(&self) -> Answer {
        self.vault.erase().map_err(|e| self.failure("app.error.keychain", &[("reason", &e)]))?;
        let mut state = self.state();
        state.key = Some(None);
        state.layout = Layout::default();
        drop(state);
        self.forget();
        self.start()
    }

    fn set_language(&self, code: &str) -> Answer {
        if !code.is_empty() && !LANGUAGES.contains_key(code) {
            return Err(self.failure("error.invalid", &[]));
        }
        self.change(|settings| settings.language = code.into())?;
        self.start()
    }

    fn set_theme(&self, code: &str) -> Answer {
        if !["", "light", "dark"].contains(&code) {
            return Err(self.failure("error.invalid", &[]));
        }
        self.change(|settings| settings.theme = code.into())?;
        self.start()
    }

    /// Empty: the one of the system.
    pub fn theme(&self) -> String {
        self.state().settings.theme.clone()
    }

    // -- the start page -------------------------------------------------------

    async fn home(&self) -> Answer {
        let (layout, home) = self.look(&self.server()?).await?;
        self.state().layout = layout;
        Ok(home)
    }

    async fn look(&self, server: &Server) -> Result<(Layout, Value), Failure> {
        let me: Me = self.read(self.client.get(server, "/me").await?)?;
        let info: Info = self.read(self.client.get(server, "/info").await?)?;
        let layout: Layout = self.read(self.client.get(server, "/desk").await?)?;
        let sections: Vec<Value> = layout.sections.iter()
            .map(|s| json!({
                "title": s.title, "short": s.short.as_ref().unwrap_or(&s.title), "icon": s.icon,
                "buttons": s.buttons.iter().map(shown).collect::<Vec<_>>(),
                "page": s.page.iter().filter_map(|panel| layout.panel(panel)).collect::<Vec<_>>()}))
            .collect();
        let home = json!({
            "company": info.company,
            "roles": server.language.with("app.roles", &[("roles", &me.roles.join(", "))]),
            "sections": sections, "companies": layout.companies, "assistant": layout.assistant,
            "examples": layout.examples,
            "alerts": layout.alerts, "briefing": layout.briefing,
            "briefing_of": layout.briefing_of.as_ref().map(|date|
                server.language.with("app.briefing_of", &[("date", date)])),
            "figures": layout.home.iter().flat_map(|home| &home.figures)
                .filter_map(|name| layout.button(name)).map(shown).collect::<Vec<_>>(),
            "lead": layout.home.as_ref().and_then(|home| home.lead.as_ref()),
            "search": layout.search().map(|button| &button.name),
            "favourites": self.state().settings.favourites});
        Ok((layout, home))
    }

    fn pin(&self, name: &str, on: bool) -> Answer {
        self.change(|settings| {
            settings.favourites.retain(|known| known != name);
            if on {
                settings.favourites.push(name.into());
            }
        })?;
        Ok(json!(self.state().settings.favourites))
    }

    /// One figure: the total of the list that its button opens. `company`: on the page of this one.
    async fn figure(&self, name: &str, company: Option<i64>) -> Answer {
        let (button, arguments) = self.asked(name, company)?;
        let server = self.server()?;
        let found = self.client.post(&server, &path(&button), &summary(&arguments)).await?;
        let mut shown = home::figure(&found, server.language).ok_or_else(|| self.too_different())?;
        // Nothing overdue is good to know, and what is not due yet too.
        if company.is_some() && found["count"] == 0
            && let Some((field, wider)) = self.wider(&button, &arguments).await
            && let Some(rest) = home::figure(&wider, server.language) {
            shown["line"] = json!(server.language.with("app.without_field", &[
                ("field", &field.title), ("what", rest["line"].as_str().unwrap_or_default())]));
        }
        Ok(shown)
    }

    /// The months of a list as bars, a chart for each currency.
    async fn chart(&self, name: &str, company: Option<i64>) -> Answer {
        let (button, arguments) = self.asked(name, company)?;
        let server = self.server()?;
        let found = self.client.post(&server, &path(&button), &body(&arguments, None, Some(1))).await?;
        home::charts(&found, server.language).ok_or_else(|| self.too_different())
    }

    /// The companies of a list as bars.
    async fn ranking(&self, name: &str) -> Answer {
        let (button, arguments) = self.asked(name, None)?;
        let server = self.server()?;
        let found = self.client.post(&server, &path(&button), &body(&arguments, None, Some(1))).await?;
        home::ranking(&found, server.language, self.may()).ok_or_else(|| self.too_different())
    }

    /// A button with what it asks from the start.
    fn asked(&self, name: &str, company: Option<i64>) -> Result<(Button, Map<String, Value>), Failure> {
        let button = self.button(name)?;
        // On the start page the server fills in what is not said.
        let arguments = match company {
            Some(_) => arguments(&button, &Ask { company, ..Ask::default() }, self.language())?,
            None => Map::new(),
        };
        Ok((button, arguments))
    }

    async fn lead(&self) -> Answer {
        let server = self.server()?;
        let found = self.client.get(&server, "/desk/lead").await?;
        let layout = self.state().layout.clone();
        let (lead, list) = layout.home.as_ref().map(|home| (home.lead.clone(), home.lead_list.clone()))
            .unwrap_or_default();
        // Another list would have another total.
        let opens = list.as_ref().and_then(|name| layout.button(name))
            .filter(|button| button.params.iter().any(|p| p.name == "months_back"));
        home::lead(&found, &lead.unwrap_or_default(), server.language, self.may())
            .map(|mut panel| {
                panel["opens"] = json!(opens.map(|button| json!({
                    "name": button.name, "arguments": {"months_back": found["window_months"]}})));
                panel
            })
            .ok_or_else(|| self.too_different())
    }

    /// What there is to check, in a few lines. Whoever sees it here needs no notification of it.
    /// `events`: only these kinds, on the page of a department.
    async fn attention(&self, events: &Value) -> Answer {
        let (mut found, _) = self.found(&self.server()?).await?;
        if let Some(events) = events.as_array() {
            found.only(&events.iter().filter_map(Value::as_str).collect::<Vec<_>>());
        }
        Ok(found.brief(self.language()))
    }

    /// How fresh the data is, in words. `warn`: what somebody has to know about every list.
    async fn sources(&self) -> Answer {
        let server = self.server()?;
        let found: Sources = self.read(self.client.get(&server, "/sources").await?)?;
        Ok(freshness(&found, server.language))
    }

    // -- what there is to check -----------------------------------------------

    /// Asks the server, and gives what to notify of. Nothing if there is no key yet, or if the
    /// server has no such thing for it.
    pub async fn check(&self) -> Result<Vec<Notice>, Failure> {
        let Ok(server) = self.server() else { return Ok(Vec::new()) };
        // The window may never have been open since the start.
        let layout: Layout = self.read(self.client.get(&server, "/desk").await?)?;
        if !layout.alerts {
            self.state().open = None;
            return Ok(Vec::new());
        }
        let (_, notices) = self.found(&server).await?;
        Ok(if self.state().settings.notifications { notices } else { Vec::new() })
    }

    /// The page. What it shows is not new any more.
    async fn alerts(&self) -> Answer {
        let (found, _) = self.found(&self.server()?).await?;
        let language = self.language();
        let layout = &self.state().layout;
        let mut page = found.page(language, layout.companies, layout.documents);
        // How many are in each, the page asks one by one.
        page["lists"] = found.lists.iter().filter_map(|name| layout.button(name)).map(|button| json!({
            "name": button.name, "title": button.title})).collect();
        Ok(page)
    }

    async fn found(&self, server: &Server) -> Result<(alerts::Found, Vec<Notice>), Failure> {
        let found: alerts::Found = self.read(self.client.get(server, "/alerts").await?)?;
        let mut state = self.state();
        // Somebody connected with another key while the server was working.
        if state.settings.server != server.address || state.key != Some(Some(server.key.clone())) {
            return Ok((found, Vec::new()));
        }
        let notices = state.seen.news(&found, server.language);
        state.open = Some(found.count());
        // If it cannot be kept, the worst is a notification that comes twice.
        let _ = state.seen.save(&seen_file(&self.file));
        Ok((found, notices))
    }

    /// Without asking the server.
    pub fn open_findings(&self) -> Option<usize> {
        self.state().open
    }

    pub fn notifications(&self, on: Option<bool>) -> Result<bool, Failure> {
        if let Some(on) = on {
            self.change(|settings| settings.notifications = on)?;
        }
        Ok(self.state().settings.notifications)
    }

    /// The first time somebody closes the window: where the app is now.
    pub fn first_time_closed(&self) -> Option<Notice> {
        if self.state().settings.told_of_tray {
            return None;
        }
        self.change(|settings| settings.told_of_tray = true).ok()?;
        let language = self.language();
        Some(Notice { title: language.t("app.tray_title").into(), body: language.t("app.tray_told").into() })
    }

    // -- the briefing ---------------------------------------------------------

    /// The latest, or the one with this id.
    async fn briefing(&self, id: &Value) -> Answer {
        let server = self.server()?;
        let path = id.as_u64().map_or("/briefing".into(), |id| format!("/briefing/{id}"));
        let found = self.client.get(&server, &path).await?;
        briefing::page(&found, server.language, self.may()).ok_or_else(|| self.too_different())
    }

    fn may(&self) -> May {
        let layout = &self.state().layout;
        May { companies: layout.companies, documents: layout.documents }
    }

    // -- the search -----------------------------------------------------------

    /// Buttons with every typed word in their title or in that of their department.
    fn actions(&self, typed: &str) -> Value {
        let wanted: Vec<String> = typed.to_lowercase().split_whitespace().map(simple).collect();
        let layout = self.state().layout.clone();
        let found: Vec<Value> = layout.sections.iter()
            .flat_map(|s| s.buttons.iter().map(move |b| (s, b)))
            .filter(|(section, button)| {
                let title = simple(format!("{} {}", button.title, section.title).to_lowercase());
                !wanted.is_empty() && wanted.iter().all(|word| title.contains(word.as_str()))
            })
            .take(6)
            .map(|(section, button)| json!({
                "name": button.name, "title": button.title, "detail": section.title}))
            .collect();
        json!(found)
    }

    async fn companies(&self, typed: &str) -> Answer {
        let typed: String = typed.trim().chars().take(200).collect();
        if typed.chars().count() < 2 || !self.state().layout.companies {
            return Ok(json!([]));
        }
        let found: Found = self.read(self.client.post(
            &self.server()?, "/tools/find_company/invoke",
            &json!({"query": typed, "limit": 8})).await?)?;
        Ok(found.companies.iter().map(|hit| json!({
            "id": hit.company_id, "title": hit.company,
            "detail": joined([&hit.vat_id, &hit.city].into_iter().flatten().cloned())})).collect())
    }

    // -- the assistant --------------------------------------------------------

    /// The buttons whose title a question has in it: they answer at once, and without a model.
    fn fitting(&self, typed: &str) -> Value {
        let asked = simple(typed.to_lowercase());
        let layout = self.state().layout.clone();
        layout.sections.iter().flat_map(|section| &section.buttons)
            .filter(|button| chat::fits(&asked, &simple(button.title.to_lowercase())))
            .take(3).map(shown).collect()
    }

    /// Asks the model. `tell` gets each step as it happens. It ends at once on "stop", and the
    /// server then stops too, because nobody is on the line any more.
    pub async fn chat(&self, given: Value, tell: impl Fn(Value) + Send + Sync) -> Answer {
        let server = self.server()?;
        let may = self.may();
        let body = json!({"question": given["question"], "previous": given["previous"]});
        let work = self.client.lines(&server, "/chat", &body, |line| match line["event"].as_str() {
            Some("answer") => Some(chat::answer(&line["answer"], server.language, may)
                .ok_or_else(|| self.too_different())),
            Some("error") => Some(Err(worded(&line).unwrap_or_else(|| self.too_different()))),
            Some("alive") => None,
            _ => {
                tell(line);
                None
            }
        });
        tokio::select! {
            found = work => found,
            () = self.stop.notified() => Err(self.failure("app.stopped", &[])),
        }
    }

    // -- one company ----------------------------------------------------------

    async fn company(&self, id: i64) -> Answer {
        let server = self.server()?;
        let found = self.client.get(&server, &format!("/companies/{id}")).await?;
        let layout = self.state().layout.clone();
        card(&found, server.language)
            .map(|mut card| {
                card["id"] = json!(id);
                arrange(&mut card, &found, &layout.company_page, server.language);
                card
            })
            .ok_or_else(|| self.too_different())
    }

    /// What there is to check about this company: the same as on that page, and nothing else.
    async fn company_findings(&self, id: i64) -> Answer {
        if !self.state().layout.alerts {
            return Ok(json!([]));
        }
        let (found, _) = self.found(&self.server()?).await?;
        Ok(found.about(id, self.language()))
    }

    // -- one document ---------------------------------------------------------

    async fn document(&self, given: Value) -> Answer {
        let server = self.server()?;
        let id = given["id"].as_u64().unwrap_or_default();
        let place = match (given["part"].as_u64(), given["page"].as_u64()) {
            (Some(part), _) => format!("?part={part}"),
            (None, Some(page)) => format!("?with_page={page}"),
            _ => String::new(),
        };
        let found = self.client.get(&server, &format!("/documents/{id}{place}")).await?;
        document(&found, server.language).ok_or_else(|| self.too_different())
    }

    // -- one list -------------------------------------------------------------

    fn button(&self, name: &str) -> Result<Button, Failure> {
        // On its own line: the state is locked until the end of it, and a failure reads the state.
        let found = self.state().layout.button(name).cloned();
        found.ok_or_else(|| self.failure("error.missing", &[]))
    }

    async fn list(&self, given: Value) -> Answer {
        let ask: Ask = self.read(given)?;
        let button = self.button(&ask.name)?;
        let language = self.language();
        let arguments = arguments(&button, &ask, language)?;
        let fields: Vec<Value> = button.params.iter()
            .filter(|p| !(ask.company.is_some() && p.kind == "company"))
            .map(|p| field(p, arguments.get(&p.name), language)).collect();
        let mut shown = json!({"name": button.name, "title": button.title, "fields": fields,
                               "arguments": arguments});
        if let Some(missing) = button.params.iter()
            .find(|p| p.required && !arguments.contains_key(&p.name)) {
            shown["waits"] = json!(language.t(
                if missing.kind == "company" { "app.pick_company" } else { "app.fill_in" }));
            return Ok(shown);
        }
        let body = body(&arguments, ask.sort.as_ref(), Some(ask.page.unwrap_or(1)));
        let found = self.client.post(&self.server()?, &path(&button), &body).await?;
        let mut table = table::table(&found, language, ask.company.is_some())
            .ok_or_else(|| self.too_different())?;
        if !self.state().layout.documents {
            table.rows.iter_mut().for_each(|row| row.document = None);
        } else if let Some(about) = found["reference_documents"].as_array() {
            shown["see_also"] = about.iter().map(|one| json!({
                "id": one["document_id"], "title": text(&one["title"])})).collect();
        }
        if ask.brief {
            table.shorten();
        }
        if ask.panel {
            table.only_what_matters();
        } else if table.rows.is_empty() {
            shown["hint"] = self.without_filter(&button, &arguments).await;
        }
        shown["table"] = json!(table);
        Ok(shown)
    }

    /// Of an empty list: what is there without the box that somebody ticked, or that was ticked
    /// from the start. Null if that is empty too.
    async fn without_filter(&self, button: &Button, arguments: &Map<String, Value>) -> Value {
        let Some((field, found)) = self.wider(button, arguments).await else { return Value::Null };
        let language = self.language();
        json!({"field": field.name, "text": language.with("app.filter_empty", &[
            ("field", &field.title),
            ("count", &language.count(found["count"].as_u64().unwrap_or_default(), home::noun(&found)))])})
    }

    /// The box, and the totals without it. None if there is no such box, or nothing without it.
    async fn wider<'a>(&self, button: &'a Button, arguments: &Map<String, Value>) -> Option<(&'a Param, Value)> {
        let field = button.params.iter()
            .find(|p| p.kind == "boolean" && arguments.get(&p.name) == Some(&Value::Bool(true)))?;
        let mut wider = arguments.clone();
        wider.insert(field.name.clone(), json!(false));
        // A hint is worth no error.
        let found = self.client.post(&self.server().ok()?, &path(button), &summary(&wider)).await.ok()?;
        (found["count"].as_u64()? > 0).then_some((field, found))
    }

    /// A list as CSV, with the name for its file.
    pub async fn export(&self, given: Value) -> Result<(String, Vec<u8>), Failure> {
        let ask: Ask = self.read(given)?;
        let button = self.button(&ask.name)?;
        let arguments = arguments(&button, &ask, self.language())?;
        let body = body(&arguments, ask.sort.as_ref(), None);
        let (_, csv) = self.client.send(
            &self.server()?, Method::POST, &format!("{}/export", path(&button)), Some(&body)).await?;
        Ok((file_name(&button.title), csv))
    }

    pub fn saved(&self, written: std::io::Result<()>, file: &str) -> Answer {
        match written {
            Ok(()) => Ok(json!(self.language().with("app.saved", &[("file", file)]))),
            Err(e) => Err(self.failure("app.error.save", &[("reason", &e.to_string())])),
        }
    }
}

/// Beside the settings.
fn seen_file(settings: &Path) -> PathBuf {
    settings.with_extension("seen.json")
}

fn shown(button: &Button) -> Value {
    json!({"name": button.name, "title": button.title})
}

/// The names come from the server and are letters, digits and `_`. Anything else would be
/// another path.
fn path(button: &Button) -> String {
    let name: String = button.name.chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_').collect();
    format!("/desk/{name}")
}

fn body(arguments: &Map<String, Value>, sort: Option<&Sort>, page: Option<u64>) -> Value {
    let mut body = json!({"arguments": arguments});
    if let Some(sort) = sort {
        body["sort"] = json!(sort);
    }
    if let Some(page) = page {
        body["page"] = json!(page);
    }
    body
}

/// Only the count and the totals.
fn summary(arguments: &Map<String, Value>) -> Value {
    json!({"arguments": arguments, "summary": true})
}

/// What the server is asked: what was typed, else the default. Empty means left out.
fn arguments(button: &Button, ask: &Ask, language: &Language)
             -> Result<Map<String, Value>, Failure> {
    let mut found = Map::new();
    for param in &button.params {
        let given = match (param.kind.as_str(), ask.company) {
            ("company", Some(id)) => json!(id),
            _ => ask.arguments.get(&param.name).cloned().unwrap_or(param.default.clone()),
        };
        let value = match given {
            Value::Null => continue,
            Value::String(typed) if typed.trim().is_empty() => param.default.clone(),
            Value::String(typed) => read(param, typed.trim(), language)?,
            other => other,
        };
        if !value.is_null() {
            found.insert(param.name.clone(), value);
        }
    }
    Ok(found)
}

fn read(param: &Param, typed: &str, language: &Language) -> Result<Value, Failure> {
    // A default comes back here as the server wrote it, with a point.
    if param.default == typed {
        return Ok(json!(typed));
    }
    match param.kind.as_str() {
        "integer" => language.typed(typed).and_then(|t| t.parse::<i64>().ok())
            .filter(|n| param.min.as_i64().is_none_or(|min| *n >= min)
                        && param.max.as_i64().is_none_or(|max| *n <= max))
            .map(|n| json!(n))
            .ok_or_else(|| Failure::new(language, "app.error.number", &[
                ("field", &param.title), ("min", &language.number(&text(&param.min))),
                ("max", &language.number(&text(&param.max)))])),
        "decimal" => language.typed(typed).map(Value::from)
            .ok_or_else(|| Failure::new(language, "app.error.amount", &[("field", &param.title)])),
        _ => Ok(json!(typed)),
    }
}

fn field(param: &Param, value: Option<&Value>, language: &Language) -> Value {
    let value = value.cloned().unwrap_or_default();
    let shown = match param.kind.as_str() {
        "integer" | "decimal" => json!(language.number(&text(&value))),
        _ => value,
    };
    let mut choices: Vec<Value> = param.choices.iter()
        .map(|choice| json!({"value": choice, "title": param.choice_titles.get(choice).cloned()
            .unwrap_or_else(|| language.value(choice))})).collect();
    // Without a default, nothing is chosen until somebody does.
    if !choices.is_empty() && param.default.is_null() {
        choices.insert(0, json!({"value": "", "title": language.t("app.any")}));
    }
    json!({"name": param.name, "title": param.title, "type": param.kind,
           "required": param.required, "value": shown, "choices": choices, "max_length": param.max_length})
}

/// What the page of a company shows, and where. A side is only there for a company that is one, and
/// whoever is both has the two one after the other.
fn arrange(card: &mut Value, found: &Value, page: &[Button], language: &Language) {
    let is = |side: &str| found[format!("is_{side}")] == true;
    let sided = page.iter().any(|b| b.side.is_some());
    let both = is("supplier") && is("customer");
    let group = |side: Option<&str>| {
        let of: Vec<&Button> = page.iter()
            .filter(|b| b.side.as_deref() == side && b.look.as_deref() != Some("documents")).collect();
        let (figures, panels): (Vec<&Button>, Vec<&Button>) =
            of.iter().partition(|b| b.look.as_deref() == Some("figure"));
        (!of.is_empty()).then(|| json!({
            "title": side.filter(|_| both).map(|side| language.t(&format!("app.as_{side}")).to_string()),
            "figures": figures.into_iter().map(shown).collect::<Vec<_>>(),
            "panels": panels.into_iter().map(|b| json!({
                "name": b.name, "title": b.title, "chart": b.look.as_deref() == Some("chart")})).collect::<Vec<_>>()}))
    };
    let sides = ["supplier", "customer"].into_iter().filter(|side| is(side)).map(Some);
    card["groups"] = sides.chain([None]).filter_map(group).collect();
    card["documents"] = page.iter().filter(|b| b.look.as_deref() == Some("documents")).map(shown).collect();
    card["empty"] = json!((sided && !is("supplier") && !is("customer")).then(|| language.t("app.no_dealings")));
}

/// Somebody at the company: what is said of the company itself is not said again.
fn person(one: &Value, company: &Value) -> Value {
    let own = |name: &str| Some(text(&one[name])).filter(|said| !said.is_empty() && *said != text(&company[name]));
    let name = own("job_title").iter().fold(text(&one["name"]), |name, title| format!("{name}, {title}"));
    let reach: Vec<String> = [own("email"), own("phone")].into_iter().flatten().collect();
    json!({"name": name, "reach": reach})
}

/// The head of a company's page. None: not the answer of a server that this app knows.
fn card(found: &Value, language: &Language) -> Option<Value> {
    let kinds: Vec<String> = ["is_supplier", "is_customer"].into_iter()
        .filter(|name| found[*name] == true).map(|name| language.column(name)).collect();
    let facts: Vec<Value> = ["vat_id", "tax_id", "city", "country", "email", "phone", "crm_owner",
                             "crm_status"].into_iter()
        .filter(|name| !text(&found[*name]).is_empty())
        // In most countries they are the same number.
        .filter(|name| *name != "tax_id" || found["tax_id"] != found["vat_id"])
        .map(|name| json!({"title": language.column(name), "value": text(&found[name])})).collect();
    let mut systems = Vec::new();
    for system in found["systems"].as_array()? {
        let ids = system["ids"].as_array()?.iter().map(text);
        systems.push(json!({"name": system["name"].as_str()?, "ids": ids.collect::<Vec<_>>().join(", ")}));
    }
    let contacts: Vec<Value> = found["contacts"].as_array().into_iter().flatten()
        .map(|one| person(one, found)).collect();
    Some(json!({
        "title": found["company"].as_str()?, "kinds": kinds, "facts": facts,
        "contacts_title": language.t(if contacts.len() == 1 { "app.contact" } else { "app.contacts" }),
        "contacts": contacts,
        "systems": systems, "systems_title": language.column("systems"),
        "notes": found["notes"].as_array().cloned().unwrap_or_default()}))
}

/// A document, or a part of a long one. None: not the answer of a server that this app knows.
fn document(found: &Value, language: &Language) -> Option<Value> {
    let about = &found["document"];
    let facts: Vec<Value> = ["type", "state", "version", "owner", "review_by", "modified", "folder",
                             "path"].into_iter()
        .filter(|name| !text(&about[*name]).is_empty())
        .map(|name| json!({"title": language.column(name), "value": text(&about[name])})).collect();
    let companies: Vec<Value> = about["companies"].as_array().into_iter().flatten()
        .map(|one| json!({"id": one["company_id"], "title": text(&one["company"])})).collect();
    let (mut last, mut under) = (None, None);
    let mut passages = Vec::new();
    for passage in found["passages"].as_array()? {
        // Only where a page starts.
        let page = passage["page"].as_u64().filter(|page| last != Some(*page));
        last = page.or(last);
        // The text has its heading as a line of its own. It is said once, and not again where a long
        // chapter goes on in the next passage.
        let heading = passage["heading"].as_str();
        let whole = passage["text"].as_str()?;
        let (line, rest) = whole.split_once('\n').unwrap_or((whole, ""));
        let text = if heading.is_some_and(|one| line.trim_start_matches('#').trim() == one) { rest.trim_start() }
            else { whole };
        let new = heading.filter(|_| under != heading);
        under = heading;
        passages.push(json!({
            "page": page, "heading": new, "text": text,
            "place": page.map(|page| language.with("app.document_page", &[
                ("page", &language.number(&page.to_string()))]))}));
    }
    let (part, parts) = (found["part"].as_u64()?, found["parts"].as_u64()?);
    Some(json!({
        "title": about["title"].as_str()?, "description": about["description"].as_str(),
        "facts": facts, "companies": companies, "passages": passages,
        "notes": found["notes"].as_array().cloned().unwrap_or_default(),
        "part": part, "parts": parts, "place": (parts > 1).then(|| language.with(
            "app.document_part", &[("part", &part.to_string()), ("parts", &parts.to_string())]))}))
}

fn freshness(found: &Sources, language: &Language) -> Value {
    let mut lines = Vec::new();
    let mut fine = Vec::new();
    if found.load.status == "failed" {
        lines.push(json!({"warn": true, "text": match &found.load.loaded_at {
            Some(at) => language.with("app.load_failed", &[("time", &time(at))]),
            None => language.t("app.load_failed_first").into(),
        }}));
    }
    for source in &found.sources {
        let at = source.synced_at.as_deref().map(time);
        let name = ("source", source.name.as_str());
        match (source.status.as_str(), at) {
            ("failed", Some(at)) => lines.push(json!({"warn": true,
                "text": language.with("app.sync_failed", &[name, ("time", &at)])})),
            ("failed", None) => lines.push(json!({"warn": true,
                "text": language.with("app.sync_failed_first", &[name])})),
            (_, Some(at)) => fine.push(json!({
                "source": source.name, "time": at, "stale": source.stale})),
            (_, None) => lines.push(json!({"warn": false,
                "text": language.with("app.never_synced", &[name])})),
        }
    }
    json!({"fine": fine, "lines": lines})
}

fn joined(parts: impl Iterator<Item = String>) -> String {
    parts.collect::<Vec<_>>().join(" · ")
}

/// So that "attivita" finds "attività".
fn simple(text: impl AsRef<str>) -> String {
    text.as_ref().chars().map(|c| match c {
        'à' | 'á' | 'â' | 'ä' | 'ã' => 'a',
        'è' | 'é' | 'ê' | 'ë' => 'e',
        'ì' | 'í' | 'î' | 'ï' => 'i',
        'ò' | 'ó' | 'ô' | 'ö' | 'õ' => 'o',
        'ù' | 'ú' | 'û' | 'ü' => 'u',
        'ç' => 'c',
        'ñ' => 'n',
        other => other,
    }).collect()
}

fn file_name(title: &str) -> String {
    let name: String = title.chars()
        .map(|c| if c.is_control() || r#"/\:*?"<>|"#.contains(c) { '-' } else { c }).collect();
    format!("{}.csv", name.trim_matches(['.', ' ']))
}

#[cfg(test)]
#[path = "desk_tests.rs"]
mod tests;
