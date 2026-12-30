//! The commands of the page against a small server that answers as the real one does.

use std::{collections::VecDeque, sync::{Arc, atomic::{AtomicUsize, Ordering}}};

use tokio::{io::{AsyncReadExt, AsyncWriteExt}, net::TcpListener};

use super::*;

const KEY: &str = "a-key-that-nobody-else-has-0123456789";

#[derive(Default)]
struct Memory(Mutex<Option<String>>);

impl Vault for Arc<Memory> {
    fn read(&self) -> Result<Option<String>, String> {
        Ok(self.0.lock().unwrap().clone())
    }
    fn write(&self, key: &str) -> Result<(), String> {
        *self.0.lock().unwrap() = Some(key.into());
        Ok(())
    }
    fn erase(&self) -> Result<(), String> {
        *self.0.lock().unwrap() = None;
        Ok(())
    }
}

/// A server with fixed answers by path, which remembers what it was asked.
struct Fake {
    address: String,
    asked: Arc<Mutex<VecDeque<String>>>,
}

impl Fake {
    async fn new(answers: &[(&str, u16, Value)]) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let asked = Arc::new(Mutex::new(VecDeque::new()));
        let answers: Vec<_> =
            answers.iter().map(|(path, status, body)| (path.to_string(), *status, body.clone())).collect();
        let seen = asked.clone();
        tokio::spawn(async move {
            while let Ok((mut socket, _)) = listener.accept().await {
                let mut got = Vec::new();
                loop {
                    let mut part = [0; 4096];
                    let n = socket.read(&mut part).await.unwrap_or(0);
                    got.extend(&part[..n]);
                    let text = String::from_utf8_lossy(&got).to_string();
                    let Some((head, body)) = text.split_once("\r\n\r\n") else {
                        if n == 0 { break } else { continue }
                    };
                    let length = head.to_lowercase().lines()
                        .find_map(|l| l.strip_prefix("content-length: ")?.parse().ok()).unwrap_or(0);
                    if body.len() >= length || n == 0 {
                        break;
                    }
                }
                let text = String::from_utf8_lossy(&got).to_string();
                let Some(path) = text.split(' ').nth(1).map(String::from) else { continue };
                seen.lock().unwrap().push_back(text);
                let (status, body) = answers.iter().find(|(p, ..)| *p == path)
                    .map_or((404, json!({"error": {"code": "path", "message": "Nothing."}})),
                            |(_, status, body)| (*status, body.clone()));
                let body = match body { Value::String(raw) => raw, other => other.to_string() };
                let _ = socket.write_all(format!(
                    "HTTP/1.1 {status} X\r\nlocation: /elsewhere\r\ncontent-length: {}\r\n\
                     connection: close\r\n\r\n{body}", body.len()).as_bytes()).await;
            }
        });
        Self { address, asked }
    }

    fn last(&self) -> String {
        self.asked.lock().unwrap().back().cloned().unwrap_or_default()
    }

    fn body(&self) -> Value {
        serde_json::from_str(self.last().split_once("\r\n\r\n").unwrap().1).unwrap()
    }

    fn count(&self) -> usize {
        self.asked.lock().unwrap().len()
    }
}

fn company_param(required: bool) -> Value {
    json!({"name": "company", "type": "company", "title": "Company", "required": required})
}

fn briefing(id: u64) -> Value {
    json!({"id": id, "as_of": "2026-12-28", "model": null, "more": false, "notes": [], "sections": [],
           "actions": [], "all": [{"id": 5, "as_of": "2026-12-28"}, {"id": 3, "as_of": "2026-12-21"}]})
}

fn answers() -> Vec<(&'static str, u16, Value)> {
    let list = json!({"columns": [{"name": "net", "type": "number", "title": "Net"}],
        "rows": [{"net": "1234.50"}], "count": 1, "page": 1, "pages": 1, "totals": []});
    vec![
        ("/me", 200, json!({"key_id": "ab", "roles": ["finance", "management"]})),
        ("/info", 200, json!({"company": "Officina Demo", "version": "0.1.0"})),
        ("/desk", 200, json!({"companies": true, "sections": [{"title": "Amministrazione", "short": "Ammin.",
            "icon": "invoice", "buttons": [
            {"name": "to_pay", "title": "Da pagare", "params": [
                company_param(false),
                {"name": "days", "type": "integer", "title": "Days", "required": false,
                 "default": 30, "min": 0, "max": 3650},
                {"name": "above", "type": "decimal", "title": "Above", "required": false},
                {"name": "late", "type": "boolean", "title": "Late", "required": false,
                 "default": true}]},
            {"name": "attivita", "title": "Attività", "params": []}],
            "page": [{"show": "to_pay", "as": "figure", "title": "Entro 30 giorni", "beside": false},
                     {"as": "findings", "events": ["shared_iban"], "beside": true}, {"show": "to_pay", "as": "table"},
                     {"show": "search_documents", "as": "search"}, {"show": "to_pay", "as": "of a newer server"},
                     {"show": "gone", "as": "table"}]},
            {"title": "Documenti", "buttons": [{"name": "search_documents", "title": "Cerca", "params": [
                {"name": "query", "type": "string", "title": "Cosa", "required": true, "max_length": 500},
                {"name": "type", "type": "string", "title": "Tipo", "required": false,
                 "choices": ["policy"], "choice_titles": {"policy": "Regolamento"}}]}]}],
            "documents": true, "assistant": true, "alerts": true, "briefing": true,
            "company_page": [
                {"name": "about", "title": "About", "params": [company_param(true)]},
                {"name": "spend", "title": "Spend", "params": [company_param(true)], "side": "supplier", "as": "figure"},
                {"name": "by_month", "title": "By month", "params": [company_param(false)], "side": "supplier", "as": "chart"},
                {"name": "overdue", "title": "Overdue", "side": "customer", "as": "figure", "params": [company_param(false),
                    {"name": "late", "type": "boolean", "title": "Only late", "required": false, "default": true}]},
                {"name": "papers", "title": "Papers", "params": [company_param(false)], "side": null, "as": "documents"}]})),
        ("/desk/by_month", 200, json!({"notes": [], "rows": [
            {"month": "2026-11-01", "currency": "EUR", "net": "10.00"}, {"month": "2026-12-01", "currency": "EUR", "net": "20.00"},
            {"month": "2026-11-01", "currency": "USD", "net": "5.00"}, {"month": "2026-12-01", "currency": "USD", "net": "0"},
            {"month": "2026-12-01", "currency": "CHF", "net": "0"}]})),
        ("/desk/overdue", 200, json!({"title": "Overdue", "count": 0, "columns": [], "totals": []})),
        ("/desk/search_documents", 200, json!({"columns": [
            {"name": "document_id", "type": "document", "title": "Id"},
            {"name": "title", "type": "text", "title": "Title"},
            {"name": "page", "type": "integer", "title": "Page"},
            {"name": "excerpt", "type": "text", "title": "Found"}],
            "rows": [{"document_id": 5, "title": "Policy", "page": 1200, "excerpt": "<b>20 EUR</b>"},
                     {"document_id": 6, "title": "Mail", "page": null, "excerpt": "x"}],
            "count": 2, "page": 1, "pages": 1, "totals": [],
            "reference_documents": [{"document_id": 9, "title": "How to pay", "version": "2"}]})),
        ("/documents/5?with_page=1200", 200, json!({"document": {"document_id": 5, "title": "Policy",
            "type": "Regolamento", "state": null, "path": "a/b.pdf", "description": null,
            "companies": [{"company_id": 7, "company": "Test S.r.l."}]}, "part": 2, "parts": 3,
            "passages": [{"page": 1200, "heading": "Meals", "text": "# Meals\nLunch"},
                         {"page": 1200, "heading": "Meals", "text": "Meals are paid\nDinner"},
                         {"page": 1201, "heading": null, "text": "Hotels"}]})),
        ("/desk/to_pay", 200, list.clone()),
        ("/desk/about", 200, list),
        ("/desk/to_pay/export", 200, json!("\u{feff}Net\r\n1234.50\r\n")),
        ("/desk/attivita", 503, json!({"error": {"code": "database", "message": "Later.",
                                                 "request_id": "f00"}})),
        ("/tools/find_company/invoke", 200, json!({"companies": [
            {"company_id": 7, "company": "Test S.r.l.", "vat_id": null, "city": "Cremona"}]})),
        ("/companies/7", 200, json!({"company_id": 7, "company": "Test S.r.l.", "vat_id": "IT1",
            "tax_id": "IT1", "city": null, "is_supplier": true, "is_customer": true, "email": "info@test.example",
            "contacts": [{"name": "Person 1", "job_title": "Owner", "email": "info@test.example", "phone": "+39 1"}],
            "systems": [{"name": "erp", "ids": ["V001", "V009"]}, {"name": "crm", "ids": ["A1"]}]})),
        ("/desk/lead", 200, json!({"window_months": 3, "months": [], "trend": {"suppliers": [], "all_suppliers": [
            {"currency": "EUR", "periods": [{"period": "current", "net": "1000.00"}]}]}})),
        ("/briefing", 200, briefing(5)),
        ("/briefing/3", 200, briefing(3)),
        ("/alerts", 200, json!({"checks": [
            {"event": "duplicate_invoice", "title": "Possible duplicate invoices", "ok": true,
             "complete": true, "findings": [{"finding": "invoices:1-2", "text": "Test S.r.l.: 9 EUR",
                "to_do": "Call them", "company_id": 7, "document_id": null}]},
            {"event": "shared_iban", "title": "Shared", "ok": false, "complete": false,
             "findings": []}], "lists": ["attivita", "of a newer server"]})),
        ("/sources", 200, json!({"load": {"status": "ok", "loaded_at": "2026-12-29T09:15:00+01:00"},
            "sources": [
                {"name": "erp", "status": "ok", "synced_at": "2026-12-29T09:12:33+01:00", "stale": false},
                {"name": "crm", "status": "failed", "synced_at": "2026-12-27T09:12:33+01:00", "stale": true},
                {"name": "sdi", "status": "failed", "synced_at": null, "stale": false},
                {"name": "nas", "status": "never", "synced_at": null, "stale": false}]})),
    ]
}

struct Try {
    desk: Desk,
    vault: Arc<Memory>,
    file: PathBuf,
}

impl Drop for Try {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.file);
        let _ = std::fs::remove_file(seen_file(&self.file));
    }
}

fn app() -> Try {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let file = std::env::temp_dir().join(format!(
        "mela-desk-{}-{}.json", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
    let settings = Settings { language: "en".into(), ..Settings::default() };
    settings.save(&file).unwrap();
    let vault = Arc::new(Memory::default());
    Try { desk: Desk::new(file.clone(), Box::new(vault.clone())), vault, file }
}

async fn connected() -> (Try, Fake) {
    let (it, fake) = (app(), Fake::new(&answers()).await);
    it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    (it, fake)
}

#[tokio::test]
async fn the_first_start() {
    let (it, fake) = (app(), Fake::new(&answers()).await);
    let start = it.desk.call("start", json!({})).await.unwrap();
    assert_eq!((&start["connected"], &start["language"]), (&json!(false), &json!("en")));
    let home = it.desk.call("connect", json!({"server": format!(" {}/ ", fake.address),
                                              "key": format!(" {KEY}\n")})).await.unwrap();
    assert_eq!(home["company"], "Officina Demo");
    assert_eq!(home["roles"], "as finance, management");
    let looks = |i: usize| (home["sections"][i]["short"].clone(), home["sections"][i]["icon"].clone());
    // The second is as an older server gives it.
    assert_eq!((looks(0), looks(1)), ((json!("Ammin."), json!("invoice")), (json!("Documenti"), Value::Null)));
    assert_eq!(home["sections"][0]["buttons"][0], json!({"name": "to_pay", "title": "Da pagare"}));
    assert!(fake.last().to_lowercase().contains("accept-language: en"));
    assert_eq!(it.desk.call("start", json!({})).await.unwrap()["connected"], true);
}

#[tokio::test]
async fn the_page_of_a_department() {
    let (it, fake) = connected().await;
    let home = it.desk.call("home", json!({})).await.unwrap();
    let page = &home["sections"][0]["page"];
    // What this app cannot draw, and what has no button, is left out.
    assert_eq!(page.as_array().unwrap().iter().map(|p| (p["look"].as_str().unwrap(), p["title"].clone())).collect::<Vec<_>>(), [
        ("figure", json!("Entro 30 giorni")), ("findings", Value::Null), ("table", json!("Da pagare")), ("search", json!("Cerca"))]);
    assert_eq!((&page[1]["events"], &page[1]["beside"], &page[2]["name"]), (&json!(["shared_iban"]), &json!(true), &json!("to_pay")));
    assert_eq!(home["sections"][1]["page"], json!([]));

    let all = it.desk.call("attention", json!({})).await.unwrap();
    let some = it.desk.call("attention", json!({"events": ["shared_iban"]})).await.unwrap();
    assert_eq!((all["lines"].as_array().unwrap().len(), &all["count"]), (2, &json!(1)));
    assert_eq!((some["lines"].as_array().unwrap().len(), &some["count"], &some["lines"][0]["event"]), (1, &json!(0), &json!("shared_iban")));
    // The number in the rail is that of all kinds.
    assert_eq!(it.desk.open_findings(), Some(1));

    // The list of a panel starts as the one that its heading opens.
    let panel = it.desk.call("list", json!({"name": "to_pay", "panel": true})).await.unwrap();
    assert_eq!(fake.body(), json!({"arguments": {"days": 30, "late": true}, "page": 1}));
    assert_eq!(panel["table"]["rows"][0]["cells"], json!(["1,234.50"]));
    assert_eq!(it.desk.call("ranking", json!({"name": "to_pay"})).await.unwrap()["about"], "net");
}

#[tokio::test]
async fn the_latest_briefing_and_an_earlier_one() {
    let (it, fake) = connected().await;
    assert_eq!(it.desk.call("home", json!({})).await.unwrap()["briefing"], true);
    let latest = it.desk.call("briefing", json!({})).await.unwrap();
    assert_eq!((&latest["title"], &latest["earlier"][0]["id"]), (&json!("Briefing of 2026-12-28"), &json!(3)));
    assert!(fake.last().starts_with("GET /briefing HTTP"));
    assert_eq!(it.desk.call("briefing", json!({"id": 3})).await.unwrap()["earlier"], json!([]));
    // Nothing but a number gets into the path.
    it.desk.call("briefing", json!({"id": "../me"})).await.unwrap();
    assert!(fake.last().starts_with("GET /briefing HTTP"));
}

#[tokio::test]
async fn the_key_reaches_the_keychain_and_nothing_else() {
    let (it, fake) = connected().await;
    assert_eq!(it.vault.0.lock().unwrap().as_deref(), Some(KEY));
    assert!(fake.last().contains(KEY));
    assert!(!std::fs::read_to_string(&it.file).unwrap().contains(KEY));
    for command in ["start", "home", "sources"] {
        let said = it.desk.call(command, json!({})).await.unwrap();
        assert!(!said.to_string().contains(KEY), "{command}");
    }
    it.desk.call("disconnect", json!({})).await.unwrap();
    assert_eq!(*it.vault.0.lock().unwrap(), None);
    let asked = fake.count();
    let failure = it.desk.call("home", json!({})).await.unwrap_err();
    assert_eq!((failure.code.as_str(), fake.count()), ("app.error.key_needed", asked));
}

#[tokio::test]
async fn a_kept_key_is_not_shown_to_another_server() {
    let (it, _) = connected().await;
    let other = Fake::new(&answers()).await;
    let failure = it.desk.call("connect", json!({"server": other.address, "key": ""})).await.unwrap_err();
    assert_eq!((failure.code.as_str(), other.count()), ("app.error.key_needed", 0));
}

#[tokio::test]
async fn a_redirect_is_not_followed() {
    let (it, fake) = (app(), Fake::new(&[("/me", 302, json!(""))]).await);
    let failure = it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap_err();
    assert_eq!((failure.code.as_str(), fake.count()), ("app.error.answer", 1));
}

#[tokio::test]
async fn what_goes_wrong_at_the_first_start_is_said_and_nothing_is_kept() {
    let refused = json!({"error": {"code": "key", "message": "This key is not valid."}});
    let wrong = Fake::new(&[("/me", 401, refused)]).await;
    let older = Fake::new(&[("/me", 200, json!({"roles": []})), ("/info", 200, json!({"company": "X"})),
                            ("/desk", 200, json!({"sections": [], "company_page": []}))]).await;
    let page = Fake::new(&[("/me", 200, json!("<html>Welcome</html>"))]).await;
    // Nobody listens there any more.
    let gone = format!("http://{}", TcpListener::bind("127.0.0.1:0").await.unwrap().local_addr().unwrap());
    for (server, key, code) in [
        (wrong.address.as_str(), KEY, "key"),
        (&older.address, KEY, "app.error.version"),
        (&page.address, KEY, "app.error.answer"),
        (&gone, KEY, "app.error.unreachable"),
        ("http://desk.example.com", KEY, "app.error.insecure"),
        ("not an address", KEY, "app.error.address"),
        (&wrong.address, "", "app.error.key_needed"),
        (&wrong.address, "a key\u{e9}", "app.error.key_characters"),
        (&wrong.address, "0123456789abcdef0123,fedcba98765432100123", "app.error.key_several"),
        (&wrong.address, "API_KEYS=0123456789abcdef0123", "app.error.key_several"),
        (&wrong.address, "0123456789ab", "app.error.key_id"),
    ] {
        let it = app();
        let failure = it.desk.call("connect", json!({"server": server, "key": key})).await.unwrap_err();
        assert_eq!(failure.code, code);
        assert!(failure.message.len() > 10 && !failure.message.contains('{'), "{}", failure.message);
        assert_eq!(*it.vault.0.lock().unwrap(), None);
        assert_eq!(Settings::load(&it.file).server, "");
    }
}

#[tokio::test]
async fn a_list_is_asked_with_what_was_typed_or_the_default() {
    let (it, fake) = connected().await;
    let found = it.desk.call("list", json!({"name": "to_pay", "arguments": {}})).await.unwrap();
    assert_eq!(fake.body(), json!({"arguments": {"days": 30, "late": true}, "page": 1}));
    assert_eq!(found["table"]["rows"][0]["cells"][0], "1,234.50");
    assert_eq!(found["fields"][1]["value"], "30");

    it.desk.call("language", json!({"code": "it"})).await.unwrap();
    let asked = json!({"name": "to_pay", "page": 2, "sort": {"column": "net", "descending": true},
        "arguments": {"company": 7, "days": " 1.200 ", "above": "1.000,5", "late": false}});
    let found = it.desk.call("list", asked.clone()).await.unwrap();
    assert_eq!(fake.body(), json!({
        "arguments": {"company": 7, "days": 1200, "above": "1000.5", "late": false},
        "page": 2, "sort": {"column": "net", "descending": true}}));
    assert!(fake.last().to_lowercase().contains("accept-language: it"));
    assert_eq!((&found["fields"][1]["value"], &found["fields"][2]["value"]),
               (&json!("1.200"), &json!("1.000,5")));

    let (name, csv) = it.desk.export(asked).await.unwrap();
    assert_eq!((name.as_str(), String::from_utf8(csv).unwrap().as_str()),
               ("Da pagare.csv", "\u{feff}Net\r\n1234.50\r\n"));
    assert_eq!(fake.body().get("page"), None);

    // An emptied field is the default again.
    it.desk.call("list", json!({"name": "to_pay", "arguments": {"days": "", "company": ""}})).await.unwrap();
    assert_eq!(fake.body()["arguments"], json!({"days": 30, "late": true}));
}

#[tokio::test]
async fn the_look_is_the_one_of_the_system_until_somebody_chooses() {
    let (it, _) = connected().await;
    assert_eq!(it.desk.call("start", json!({})).await.unwrap()["theme"], "");
    for code in ["dark", "light", ""] {
        assert_eq!(it.desk.call("theme", json!({"code": code})).await.unwrap()["theme"], code);
        assert_eq!((it.desk.theme(), Settings::load(&it.file).theme), (code.into(), code.into()));
    }
    assert!(it.desk.call("theme", json!({"code": "green"})).await.is_err());
}

/// With the answer for one path changed.
async fn connected_to(path: &str, edit: impl FnOnce(&mut Value)) -> (Try, Fake) {
    let mut answers = answers();
    edit(&mut answers.iter_mut().find(|(known, ..)| *known == path).unwrap().2);
    let (it, fake) = (app(), Fake::new(&answers).await);
    it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    (it, fake)
}

#[tokio::test]
async fn an_empty_list_says_what_there_is_without_its_filter() {
    let (it, fake) = connected_to("/desk/to_pay", |list| {
        list["rows"] = json!([]);
        list["count"] = json!(4);  // what the second question gets
    }).await;
    let found = it.desk.call("list", json!({"name": "to_pay", "arguments": {"company": 7}})).await.unwrap();
    assert_eq!(found["hint"], json!({"field": "late", "text": "There is nothing with “Late”. Without it: 4 rows."}));
    assert_eq!(fake.body(), json!({"arguments": {"company": 7, "days": 30, "late": false}, "summary": true}));
    // Without a filter there is nothing to say, and nothing to ask.
    let asked = fake.count();
    let found = it.desk.call("list", json!({"name": "to_pay", "arguments": {"late": false}})).await.unwrap();
    assert_eq!((&found["hint"], fake.count()), (&Value::Null, asked + 1));
}

#[tokio::test]
async fn the_figures_of_the_start_page() {
    let (it, fake) = connected_to("/desk", |desk| {
        desk["home"] = json!({"figures": ["to_pay", "gone"], "lead": "supplier_spend", "lead_list": "to_pay"});
        desk["briefing_of"] = json!("2026-12-28");
        desk["examples"] = json!([{"question": "Who owes us?", "icon": null}]);
        desk["sections"][0]["buttons"][0]["params"][1]["name"] = json!("months_back");
    }).await;
    let home = it.desk.call("home", json!({})).await.unwrap();
    assert_eq!(home["figures"], json!([{"name": "to_pay", "title": "Da pagare"}]));
    assert_eq!((&home["lead"], &home["briefing_of"]), (&json!("supplier_spend"), &json!("Briefing of 2026-12-28")));
    assert_eq!(home["examples"], json!([{"question": "Who owes us?", "icon": null}]));
    // Without arguments, so that the list it opens has the same total.
    let failed = it.desk.call("figure", json!({"name": "to_pay"})).await.unwrap_err();
    assert_eq!(fake.body(), json!({"arguments": {}, "summary": true}));
    assert_eq!(failed.code, "app.error.version");  // the list of the test has no title
    let lead = it.desk.call("lead", json!({})).await.unwrap();
    assert_eq!(lead["value"], "1,000.00");
    assert_eq!(lead["opens"], json!({"name": "to_pay", "arguments": {"months_back": 3}}));
    let lines = it.desk.call("attention", json!({})).await.unwrap();
    assert_eq!((&lines["count"], lines["lines"].as_array().unwrap().len()), (&json!(1), 2));
    assert!(it.desk.check().await.unwrap().is_empty());
}

#[tokio::test]
async fn a_company_that_has_not_set_a_start_page() {
    let (it, _fake) = connected().await;
    let home = it.desk.call("home", json!({})).await.unwrap();
    assert_eq!((&home["figures"], &home["lead"], &home["briefing_of"]), (&json!([]), &Value::Null, &Value::Null));
    assert_eq!(home["examples"], json!([]));  // an older server says nothing about them
}

#[tokio::test]
async fn a_wrong_entry_is_said_before_the_server_is_asked() {
    let (it, fake) = connected().await;
    let asked = fake.count();
    for (name, typed) in [("days", "many"), ("days", "9999"), ("days", "1.5"), ("above", "lots")] {
        let given = json!({"name": "to_pay", "arguments": {name: typed}});
        let failure = it.desk.call("list", given).await.unwrap_err();
        assert!(failure.message.to_lowercase().starts_with(name), "{}", failure.message);
    }
    assert_eq!(fake.count(), asked);
    let failure = it.desk.call("list", json!({"name": "../me"})).await.unwrap_err();
    assert_eq!((failure.code.as_str(), fake.count()), ("error.missing", asked));
}

#[tokio::test]
async fn a_list_about_a_company_waits_for_one() {
    let (it, fake) = connected().await;
    let asked = fake.count();
    let found = it.desk.call("list", json!({"name": "about"})).await.unwrap();
    assert_eq!((&found["waits"], fake.count()), (&json!("Choose a company to see the list."), asked));
    let found = it.desk.call("list", json!({"name": "about", "company": 7})).await.unwrap();
    assert_eq!(fake.body()["arguments"], json!({"company": 7}));
    assert_eq!(found["fields"], json!([]));
}

#[tokio::test]
async fn a_search_in_the_documents() {
    let (it, fake) = connected().await;
    assert_eq!(it.desk.call("home", json!({})).await.unwrap()["search"], "search_documents");
    let asked = fake.count();
    let found = it.desk.call("list", json!({"name": "search_documents"})).await.unwrap();
    assert_eq!((&found["waits"], fake.count()), (&json!("Enter what to look for."), asked));
    assert_eq!(found["fields"][0]["max_length"], 500);
    assert_eq!(found["fields"][1]["choices"], json!([{"value": "", "title": "Any"},
                                                     {"value": "policy", "title": "Regolamento"}]));
    let found = it.desk.call("list", json!({
        "name": "search_documents", "arguments": {"query": " meals ", "type": ""}})).await.unwrap();
    assert_eq!(fake.body()["arguments"], json!({"query": "meals"}));
    assert_eq!(found["table"]["columns"].as_array().unwrap().len(), 3);
    let row = &found["table"]["rows"][0];
    assert_eq!((&row["document"], &row["document_page"]), (&json!(5), &json!(1200)));
    assert_eq!(row["cells"], json!(["Policy", "1,200", "<b>20 EUR</b>"]));
    assert_eq!(found["table"]["rows"][1]["document_page"], Value::Null);
    assert_eq!(found["see_also"], json!([{"id": 9, "title": "How to pay"}]));
}

#[tokio::test]
async fn the_text_of_a_document() {
    let (it, fake) = connected().await;
    let found = it.desk.call("document", json!({"id": 5, "page": 1200})).await.unwrap();
    assert_eq!((&found["title"], &found["place"]), (&json!("Policy"), &json!("Part 2 of 3")));
    assert_eq!(found["facts"], json!([{"title": "Type", "value": "Regolamento"},
                                      {"title": "File", "value": "a/b.pdf"}]));
    assert_eq!(found["companies"], json!([{"id": 7, "title": "Test S.r.l."}]));
    // Said once, where the page starts.
    let places: Vec<&Value> = found["passages"].as_array().unwrap().iter().map(|p| &p["place"]).collect();
    assert_eq!(places, [&json!("Page 1,200"), &Value::Null, &json!("Page 1,201")]);
    let said: Vec<_> = found["passages"].as_array().unwrap().iter().map(|p| (&p["heading"], &p["text"])).collect();
    assert_eq!(said, [(&json!("Meals"), &json!("Lunch")), (&Value::Null, &json!("Meals are paid\nDinner")),
                      (&Value::Null, &json!("Hotels"))]);
    let failure = it.desk.call("document", json!({"id": "../me"})).await.unwrap_err();
    assert_eq!(failure.code, "path");
    assert!(fake.last().starts_with("GET /documents/0 "));
}

#[tokio::test]
async fn an_error_of_the_server_is_passed_on() {
    let (it, _) = connected().await;
    let failure = it.desk.call("list", json!({"name": "attivita"})).await.unwrap_err();
    assert_eq!((failure.message.as_str(), failure.request_id.as_deref()), ("Later.", Some("f00")));
}

#[tokio::test]
async fn the_search() {
    let (it, fake) = connected().await;
    let titles = |found: Value| found.as_array().unwrap().iter()
        .map(|one| text(&one["title"])).collect::<Vec<_>>();
    for (typed, wanted) in [("ATTIVITA", vec!["Attività"]), ("pag amm", vec!["Da pagare"]),
                            ("amministrazione", vec!["Da pagare", "Attività"]), (" ", vec![]),
                            ("about", vec![])] {
        assert_eq!(titles(it.desk.call("actions", json!({"text": typed})).await.unwrap()), wanted);
    }
    let asked = fake.count();
    assert_eq!(it.desk.call("companies", json!({"text": "t"})).await.unwrap(), json!([]));
    assert_eq!(fake.count(), asked);
    assert_eq!(it.desk.call("companies", json!({"text": "test"})).await.unwrap(),
               json!([{"id": 7, "title": "Test S.r.l.", "detail": "Cremona"}]));
}

fn said(lines: &[Value]) -> Value {
    json!(lines.iter().map(|line| format!("{line}\n")).collect::<String>())
}

/// A server that answers a question with these lines, and what the app makes of it.
async fn asked(lines: Value) -> (Answer, Vec<Value>, Fake) {
    let mut all = answers();
    all.push(("/chat", 200, lines));
    let (it, fake) = (app(), Fake::new(&all).await);
    it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    let told = Mutex::new(Vec::new());
    let found = it.desk.chat(json!({"question": "And 2025?", "previous": [{"question": "q", "answer": "a"}]}),
                             |event| told.lock().unwrap().push(event)).await;
    (found, told.into_inner().unwrap(), fake)
}

#[tokio::test]
async fn a_question_and_its_steps() {
    let tool = json!({"event": "tool", "name": "x", "title": "Spend", "company": "Società Test"});
    let (found, told, fake) = asked(said(&[
        json!({"event": "thinking"}), json!({"event": "alive"}), tool.clone(),
        json!({"event": "answer", "answer": {"stop": "answered", "text": "Yes.", "model": "m",
            "seconds": 3.2, "check": {"checked": 0, "figures": [], "dates": []}}})])).await;
    assert_eq!(told, [json!({"event": "thinking"}), tool]);
    let found = found.unwrap();
    assert_eq!((&found["ok"], &found["kept"]), (&json!(true), &json!("Yes.")));
    assert_eq!(fake.body(), json!({"question": "And 2025?", "previous": [{"question": "q", "answer": "a"}]}));
    assert!(fake.last().to_lowercase().contains("accept: application/x-ndjson"));
}

#[tokio::test]
async fn a_question_that_fails() {
    let error = json!({"code": "model", "message": "No model.", "request_id": "f00"});
    let (found, ..) = asked(said(&[json!({"event": "thinking"}), json!({"event": "error", "error": error})])).await;
    let failure = found.unwrap_err();
    assert_eq!((&*failure.code, &*failure.message, failure.request_id.as_deref()),
               ("model", "No model.", Some("f00")));
    for (lines, code) in [
        (said(&[json!({"event": "thinking"})]), "app.error.unreachable"),
        (said(&[json!({"event": "answer", "answer": {}})]), "app.error.version"),
        (json!("<html>\n"), "app.error.answer"),
    ] {
        assert_eq!(asked(lines).await.0.unwrap_err().code, code);
    }
}

#[tokio::test]
async fn a_stopped_question_hangs_up() {
    let (it, _) = connected().await;
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    it.desk.state().settings.server = format!("http://{}", listener.local_addr().unwrap());
    let hung_up = async {
        let (mut socket, _) = listener.accept().await.unwrap();
        let mut part = [0; 4096];
        assert!(socket.read(&mut part).await.unwrap() > 0);
        let line = "{\"event\": \"thinking\"}\n";
        socket.write_all(format!("HTTP/1.1 200 X\r\ntransfer-encoding: chunked\r\n\r\n{:x}\r\n{line}\r\n",
                                 line.len()).as_bytes()).await.unwrap();
        // Until the other side closes.
        while socket.read(&mut part).await.is_ok_and(|n| n > 0) {}
    };
    let (told, news) = tokio::sync::oneshot::channel();
    let told = Mutex::new(Some(told));
    let question = it.desk.chat(json!({"question": "q", "previous": []}),
                                |_| { told.lock().unwrap().take().unwrap().send(()).unwrap(); });
    let stop = async {
        news.await.unwrap();
        it.desk.call("stop", json!({})).await.unwrap();
    };
    let (found, (), ()) = tokio::join!(question, stop, hung_up);
    assert_eq!(found.unwrap_err().code, "app.stopped");
}

#[tokio::test]
async fn the_buttons_that_fit_a_question() {
    let mut all = answers();
    all.retain(|(path, ..)| *path != "/desk");
    all.push(("/desk", 200, json!({"companies": true, "company_page": [], "sections": [
        {"title": "X", "buttons": [{"name": "unpaid", "title": "Fatture clienti insolute", "params": []}]}]})));
    let (it, fake) = (app(), Fake::new(&all).await);
    let home = it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    assert_eq!(home["assistant"], false);  // the server says nothing about it
    let found = it.desk.call("fitting", json!({"text": "Quali clienti hanno FATTURE insolute?"})).await.unwrap();
    assert_eq!(found, json!([{"name": "unpaid", "title": "Fatture clienti insolute"}]));
}

#[tokio::test]
async fn the_page_of_a_company() {
    let (it, _) = connected().await;
    let found = it.desk.call("company", json!({"id": 7})).await.unwrap();
    assert_eq!((&found["title"], &found["kinds"]),
               (&json!("Test S.r.l."), &json!(["Supplier", "Customer"])));
    // The tax code is the same number, and there is no city.
    assert_eq!(found["facts"], json!([{"title": "VAT number", "value": "IT1"},
                                      {"title": "E-mail", "value": "info@test.example"}]));
    assert_eq!(found["systems"][0], json!({"name": "erp", "ids": "V001, V009"}));
    assert_eq!(found["contacts"], json!([{"name": "Person 1, Owner", "reach": ["+39 1"]}]));
    assert_eq!(found["groups"], json!([
        {"title": "As a supplier", "figures": [{"name": "spend", "title": "Spend"}],
         "panels": [{"name": "by_month", "title": "By month", "chart": true}]},
        {"title": "As a customer", "figures": [{"name": "overdue", "title": "Overdue"}], "panels": []},
        {"title": null, "figures": [], "panels": [{"name": "about", "title": "About", "chart": false}]}]));
    assert_eq!((&found["documents"], &found["empty"]), (&json!([{"name": "papers", "title": "Papers"}]), &Value::Null));
}

#[test]
fn a_company_has_the_sides_that_it_is() {
    let page: Vec<Button> = serde_json::from_value(json!([
        {"name": "a", "title": "A", "params": [], "side": "supplier", "as": "figure"},
        {"name": "b", "title": "B", "params": [], "side": "customer", "as": "table"}])).unwrap();
    let of = |supplier: bool, customer: bool, page: &[Button]| {
        let mut card = json!({});
        arrange(&mut card, &json!({"is_supplier": supplier, "is_customer": customer}), page, i18n::language("en"));
        card
    };
    let one = of(false, true, &page);
    // With one side its name says nothing.
    assert_eq!((&one["groups"][0]["title"], &one["groups"][0]["panels"][0]["name"]), (&Value::Null, &json!("b")));
    assert_eq!(one["groups"].as_array().unwrap().len(), 1);
    let none = of(false, false, &page);
    assert_eq!((&none["groups"], &none["empty"]),
               (&json!([]), &json!("There are no invoices or orders with this company yet.")));
    // An older server, or a company that has not set the sides.
    let plain: Vec<Button> = serde_json::from_value(json!([{"name": "a", "title": "A", "params": []}])).unwrap();
    let old = of(false, false, &plain);
    assert_eq!((&old["groups"][0]["panels"][0]["chart"], &old["empty"]), (&json!(false), &Value::Null));
}

#[tokio::test]
async fn the_figures_and_months_of_a_company() {
    let (it, fake) = connected().await;
    let found = it.desk.call("chart", json!({"name": "by_month", "company": 7})).await.unwrap();
    assert_eq!(fake.body()["arguments"], json!({"company": 7}));
    let charts = found["charts"].as_array().unwrap();
    // One for each currency, and none for one without an amount.
    assert_eq!(charts.iter().map(|c| c["about"].as_str().unwrap()).collect::<Vec<_>>(), ["2 months, EUR", "2 months, USD"]);
    // Nothing is late, so it asks what there is besides.
    let asked = fake.count();
    let found = it.desk.call("figure", json!({"name": "overdue", "company": 7})).await.unwrap();
    assert_eq!((&found["value"], &found["line"]), (&json!("0"), &json!("Nothing here.")));
    assert_eq!((fake.count(), &fake.body()["arguments"]), (asked + 2, &json!({"company": 7, "late": false})));
}

#[tokio::test]
async fn what_there_is_to_check_about_a_company() {
    let (it, _) = connected().await;
    let found = it.desk.call("company_findings", json!({"id": 7})).await.unwrap();
    assert_eq!(found, json!([{"event": "duplicate_invoice", "title": "Possible duplicate invoices",
                              "text": "Test S.r.l.: 9 EUR", "to_do": "Call them"}]));
    assert_eq!(it.desk.call("company_findings", json!({"id": 8})).await.unwrap(), json!([]));
}

#[tokio::test]
async fn old_data_is_said_to_be_old() {
    let (it, _) = connected().await;
    let found = it.desk.call("sources", json!({})).await.unwrap();
    assert_eq!(found["fine"], json!([{"source": "erp", "time": "2026-12-29 09:12", "stale": false}]));
    let lines: Vec<(bool, String)> = found["lines"].as_array().unwrap().iter()
        .map(|line| (line["warn"] == true, text(&line["text"]))).collect();
    assert_eq!(lines, [
        (true, "crm: the last sync failed, so this is the data of 2026-12-27 09:12".into()),
        (true, "sdi: the sync failed, so there is no data from it".into()),
        (false, "nas: not synced yet".into())]);
}

#[tokio::test]
async fn favourites_are_kept() {
    let (it, _) = connected().await;
    for (name, on) in [("to_pay", true), ("attivita", true), ("to_pay", true), ("attivita", false)] {
        it.desk.call("pin", json!({"name": name, "on": on})).await.unwrap();
    }
    assert_eq!(it.desk.call("home", json!({})).await.unwrap()["favourites"], json!(["to_pay"]));
    assert_eq!(Settings::load(&it.file).favourites, ["to_pay"]);
}

#[test]
fn a_file_name_is_one_on_every_system() {
    assert_eq!(file_name("Da pagare: 1/2 \"oggi\""), "Da pagare- 1-2 -oggi-.csv");
    assert_eq!(file_name("../../etc"), "-..-etc.csv");
}

#[test]
fn the_app_has_the_version_of_the_server() {
    let project = include_str!("../../../pyproject.toml");
    let version = format!("version = \"{}\"", env!("CARGO_PKG_VERSION"));
    // By line: Git on Windows may have given the file other line endings.
    assert!(project.lines().any(|line| line == version));
}

#[tokio::test]
async fn what_is_new_is_told_once_on_this_computer() {
    let (it, fake) = connected().await;
    assert_eq!(it.desk.open_findings(), None);
    let notices = it.desk.check().await.unwrap();
    assert_eq!(notices.iter().map(|n| n.title.as_str()).collect::<Vec<_>>(), ["Possible duplicate invoices"]);
    assert_eq!(it.desk.open_findings(), Some(1));
    assert!(it.desk.check().await.unwrap().is_empty());
    // Neither after the next start.
    let again = Desk::new(it.file.clone(), Box::new(it.vault.clone()));
    assert!(again.check().await.unwrap().is_empty());
    // The same key again changes nothing, and after another one all is new.
    again.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    assert!(again.check().await.unwrap().is_empty());
    again.call("connect", json!({"server": fake.address, "key": format!("{KEY}x")})).await.unwrap();
    assert_eq!(again.check().await.unwrap().len(), 1);
    again.call("disconnect", json!({})).await.unwrap();
    assert!(!seen_file(&it.file).exists() && again.open_findings().is_none());
    let asked = fake.count();
    assert!(again.check().await.unwrap().is_empty());
    assert_eq!(fake.count(), asked);
}

#[tokio::test]
async fn what_the_page_showed_is_not_new() {
    let (it, _fake) = connected().await;
    let page = it.desk.call("alerts", json!({})).await.unwrap();
    assert_eq!((&page["count"], &page["checks"][0]["findings"][0]["company"]), (&json!(1), &json!(7)));
    assert_eq!(page["checks"][1]["failed"], true);
    assert_eq!(page["lists"], json!([{"name": "attivita", "title": "Attività"}]));
    assert!(it.desk.check().await.unwrap().is_empty());
}

#[tokio::test]
async fn notifications_can_be_switched_off() {
    let (it, _fake) = connected().await;
    assert_eq!(it.desk.notifications(Some(false)), Ok(false));
    assert!(it.desk.check().await.unwrap().is_empty());
    assert_eq!(it.desk.open_findings(), Some(1));
    // What was open meanwhile is no news.
    it.desk.notifications(Some(true)).unwrap();
    assert!(it.desk.check().await.unwrap().is_empty());
}

#[tokio::test]
async fn a_server_without_alerts_is_not_asked_for_them() {
    let old: Vec<_> = answers().into_iter().map(|(path, status, mut body)| {
        if path == "/desk" {
            body.as_object_mut().unwrap().remove("alerts");
        }
        (path, status, body)
    }).collect();
    let (it, fake) = (app(), Fake::new(&old).await);
    let home = it.desk.call("connect", json!({"server": fake.address, "key": KEY})).await.unwrap();
    assert_eq!(home["alerts"], false);
    assert!(it.desk.check().await.unwrap().is_empty());
    assert!(!fake.last().starts_with("GET /alerts"));
}

#[tokio::test]
async fn where_the_app_goes_is_told_once() {
    let (it, _fake) = connected().await;
    assert!(it.desk.first_time_closed().is_some());
    assert!(it.desk.first_time_closed().is_none());
}
