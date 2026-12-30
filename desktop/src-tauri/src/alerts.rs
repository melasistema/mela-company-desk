//! What there is to check, and what of it this computer has shown before.

use std::{collections::{BTreeMap, BTreeSet}, fs, io, path::Path};

use serde::Deserialize;
use serde_json::{Value, json};

use crate::i18n::Language;

#[derive(Deserialize)]
pub struct Found {
    pub checks: Vec<Check>,
    /// The buttons that have the whole lists. An older server does not say.
    #[serde(default)]
    pub lists: Vec<String>,
}

#[derive(Deserialize)]
pub struct Check {
    event: String,
    /// "Possible duplicate invoices".
    title: String,
    ok: bool,
    /// What is not in it is gone.
    complete: bool,
    findings: Vec<Finding>,
}

#[derive(Deserialize)]
struct Finding {
    /// Made of ids, such as `invoices:12-34`.
    finding: String,
    /// "Possible duplicate invoice", and whom it is about. An older server gives neither.
    title: Option<String>,
    about: Option<String>,
    text: String,
    to_do: Option<String>,
    company_id: Option<i64>,
    document_id: Option<i64>,
    facts: Option<Facts>,
}

/// What `text` says, in fields. An older server has only the text.
#[derive(Deserialize)]
#[serde(untagged)]
enum Facts {
    Pair { company: String, invoices: [Bill; 2], gross: String, currency: String, same_number: bool, days_apart: u64 },
    Shared { companies: Vec<Named>, iban: String },
    Document { title: String, folder: String, owner: Option<String>, what: String },
    /// Of a newer server: the text says it too.
    Other {},
}

#[derive(Deserialize)]
struct Bill {
    number: String,
    date: String,
}

#[derive(Deserialize)]
struct Named {
    company_id: Option<i64>,
    company: String,
}

impl Finding {
    fn is_about(&self, company: i64) -> bool {
        self.company_id == Some(company) || matches!(&self.facts, Some(Facts::Shared { companies, .. })
            if companies.iter().any(|one| one.company_id == Some(company)))
    }

    /// Without the name that is at the top of the page.
    fn said_there(&self, company: i64, language: &Language) -> String {
        match &self.facts {
            Some(Facts::Pair { invoices: [one, two], gross, currency, .. }) => format!(
                "{} ({}){}{} ({}): {} {currency}", one.number, one.date, language.t("common.and"), two.number,
                two.date, language.number(gross)),
            Some(Facts::Shared { companies, iban }) => format!("{iban}: {}", companies.iter()
                .filter(|one| one.company_id != Some(company)).map(|one| &*one.company)
                .collect::<Vec<_>>().join(", ")),
            _ => self.text.clone(),
        }
    }
}

impl Facts {
    fn shown(&self, language: &Language, companies: bool) -> Value {
        match self {
            Self::Pair { company, invoices: [one, two], gross, currency, same_number, days_apart } => {
                let row = |column: &str, one: &str, two: &str, same: bool, said: String| json!({
                    "title": language.column(column), "one": one, "two": two, "same": same, "said": said});
                let alike = |same: bool| language.t(if same { "app.same" } else { "app.different" }).to_string();
                let gross = format!("{} {currency}", language.number(gross));
                let apart = match days_apart {
                    0 => alike(true),
                    days => language.with("app.apart", &[("days", &language.count(*days, "day"))]),
                };
                json!({"title": company, "compare": [
                    row("number", &one.number, &two.number, *same_number, alike(*same_number)),
                    row("invoice_date", &one.date, &two.date, *days_apart == 0, apart),
                    // Two invoices with other amounts are no finding.
                    row("gross", &gross, &gross, true, alike(true))]})
            }
            Self::Shared { companies: all, iban } => json!({"iban": iban, "companies": all.iter().map(|one| json!({
                "id": one.company_id.filter(|_| companies), "title": one.company})).collect::<Vec<_>>()}),
            Self::Document { title, folder, owner, what } => json!({"title": title, "what": what,
                "where": owner.iter().fold(folder.clone(), |place, owner| format!("{place}, {owner}"))}),
            Self::Other {} => json!({}),
        }
    }
}

/// Goes to the notification center, which also shows on a locked screen. So it says what kind of
/// thing there is and how many, and no name and no amount.
#[derive(Clone, Debug, PartialEq)]
pub struct Notice {
    pub title: String,
    pub body: String,
}

/// By event, what was shown on this computer. Ids only.
#[derive(Default)]
pub struct Seen(BTreeMap<String, BTreeSet<String>>);

impl Seen {
    /// A file that is missing or cannot be read is a new start.
    pub fn load(path: &Path) -> Self {
        Self(fs::read(path).ok().and_then(|text| serde_json::from_slice(&text).ok()).unwrap_or_default())
    }

    pub fn save(&self, path: &Path) -> io::Result<()> {
        let new = path.with_extension("new");
        fs::write(&new, serde_json::to_vec(&self.0)?)?;
        fs::rename(new, path)
    }

    /// One notice for each kind that has something new, and from now on it is not new any more.
    /// What is gone is forgotten, so that it is new when it comes back; but only if the check
    /// worked and gave all there is.
    pub fn news(&mut self, found: &Found, language: &Language) -> Vec<Notice> {
        let mut notices = Vec::new();
        for check in found.checks.iter().filter(|check| check.ok) {
            let known = self.0.entry(check.event.clone()).or_default();
            let now: BTreeSet<String> = check.findings.iter().map(|f| f.finding.clone()).collect();
            let new = now.difference(known).count();
            if check.complete {
                *known = now;
            } else {
                known.extend(now);
            }
            if new > 0 {
                notices.push(Notice {
                    title: check.title.clone(),
                    body: language.with("app.notice", &[("count", &language.number(&new.to_string()))]),
                });
            }
        }
        notices
    }
}

/// Of one kind on the start page. More than these become one line with their number.
const FEW: usize = 2;

impl Found {
    /// Leaves out the other kinds. What is notified of, and counted, was all of them.
    pub fn only(&mut self, events: &[&str]) {
        self.checks.retain(|check| events.contains(&check.event.as_str()));
    }

    /// For the start page: a line for each, and the rest is on the page of its own.
    pub fn brief(&self, language: &Language) -> Value {
        let mut lines = Vec::new();
        for check in &self.checks {
            let about = |one: &Finding| one.about.clone().unwrap_or_else(|| one.text.clone());
            let mut line = |title: &str, about: String| lines.push(json!({
                "event": check.event, "title": title, "about": about, "failed": !check.ok}));
            match check.findings.as_slice() {
                _ if !check.ok => line(&check.title, language.t("app.check_failed").into()),
                [first, rest @ ..] if rest.len() >= FEW => line(&check.title, format!(
                    "{}, {}", about(first), language.with("alert.more", &[
                        ("count", &language.number(&rest.len().to_string()))]))),
                few => for one in few {
                    line(one.title.as_ref().unwrap_or(&check.title), about(one));
                },
            }
        }
        json!({"lines": lines, "count": self.count(),
               "all": language.with("app.all_actions", &[("count", &language.number(&self.count().to_string()))])})
    }

    /// On the page of this company.
    pub fn about(&self, company: i64, language: &Language) -> Value {
        self.checks.iter().flat_map(|check| check.findings.iter().map(move |one| (check, one)))
            .filter(|(_, one)| one.is_about(company))
            .map(|(check, one)| json!({
                "event": check.event, "title": one.title.as_ref().unwrap_or(&check.title),
                "text": one.said_there(company, language), "to_do": one.to_do})).collect()
    }

    pub fn count(&self) -> usize {
        self.checks.iter().map(|check| check.findings.len()).sum()
    }

    /// `companies`, `documents`: whether this person may open one.
    pub fn page(&self, language: &Language, companies: bool, documents: bool) -> Value {
        let checks: Vec<Value> = self.checks.iter().map(|check| {
            let first = check.findings.first().and_then(|one| one.to_do.as_ref());
            // The same for all of a kind, so once is enough.
            let once = check.findings.iter().all(|one| one.to_do.as_ref() == first);
            let findings: Vec<Value> = check.findings.iter().map(|one| {
                let mut shown = one.facts.as_ref().map_or_else(|| json!({}), |facts| facts.shown(language, companies));
                shown["text"] = json!(one.text);
                shown["to_do"] = json!(one.to_do.as_ref().filter(|_| !once));
                shown["document"] = json!(one.document_id.filter(|_| documents));
                shown["company"] = json!(one.company_id.filter(|_| companies));
                shown
            }).collect();
            let note = if !check.ok {
                Some(language.t("app.check_failed"))
            } else if !check.complete {
                Some(language.t("app.check_cut"))
            } else if check.findings.is_empty() {
                Some(language.t("app.check_fine"))
            } else {
                None
            };
            json!({"event": check.event, "title": check.title, "findings": findings,
                   "to_do": first.filter(|_| once), "note": note, "failed": !check.ok})
        }).collect();
        json!({"checks": checks, "count": self.count()})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;

    #[test]
    fn on_the_page_of_a_company_its_name_is_not_repeated() {
        let found: Found = serde_json::from_value(json!({"checks": [
            {"event": "duplicate_invoice", "title": "Twice", "ok": true, "complete": true, "findings": [
                {"finding": "invoices:1-2", "title": "Possible duplicate invoice", "about": "x", "text": "x", "to_do": "Call",
                 "company_id": 7, "document_id": null, "facts": {"company": "Test A", "gross": "3137.11", "currency": "EUR",
                    "invoices": [{"number": "A1", "date": "2026-12-04"}, {"number": "A2", "date": "2026-12-07"}],
                    "same_number": false, "days_apart": 3}}]},
            {"event": "shared_iban", "title": "Shared", "ok": true, "complete": true, "findings": [
                {"finding": "iban:7-9", "title": "One account", "about": "x", "text": "x", "to_do": null, "company_id": 7,
                 "document_id": null, "facts": {"iban": "IT…1234", "companies": [
                    {"company_id": 7, "company": "Test A"}, {"company_id": 9, "company": "Test B"}]}}]}]})).unwrap();
        let texts = |id| found.about(id, language("en")).as_array().unwrap().iter()
            .map(|one| one["text"].as_str().unwrap().to_string()).collect::<Vec<_>>();
        assert_eq!(texts(7), ["A1 (2026-12-04) and A2 (2026-12-07): 3,137.11 EUR", "IT…1234: Test B"]);
        // The other one of the account sees it too.
        assert_eq!(texts(9), ["IT…1234: Test A"]);
        assert!(texts(3).is_empty());
    }

    fn found(ok: bool, complete: bool, names: &[&str]) -> Found {
        let findings: Vec<Value> = names.iter().map(|name| json!({
            "finding": name, "text": "Test Supply S.r.l.: 100.00 EUR", "to_do": "Call them",
            "company_id": 7, "document_id": null})).collect();
        serde_json::from_value(json!({"checks": [{"event": "duplicate_invoice",
            "title": "Possible duplicate invoices", "ok": ok, "complete": complete,
            "findings": findings}]})).unwrap()
    }

    fn told(seen: &mut Seen, found: &Found) -> Vec<String> {
        seen.news(found, language("en")).into_iter().map(|notice| notice.body).collect()
    }

    #[test]
    fn a_thing_is_told_once_and_again_when_it_comes_back() {
        let mut seen = Seen::default();
        assert_eq!(told(&mut seen, &found(true, true, &["a", "b"])).len(), 1);
        assert!(told(&mut seen, &found(true, true, &["a", "b"])).is_empty());
        assert!(told(&mut seen, &found(true, true, &["a"])).is_empty());
        assert!(told(&mut seen, &found(true, true, &["a", "b"]))[0].contains('1'));
    }

    #[test]
    fn a_check_that_failed_or_was_cut_forgets_nothing() {
        let mut seen = Seen::default();
        told(&mut seen, &found(true, true, &["a", "b"]));
        assert!(told(&mut seen, &found(false, false, &[])).is_empty());
        assert!(told(&mut seen, &found(true, false, &["a"])).is_empty());
        assert!(told(&mut seen, &found(true, true, &["a", "b"])).is_empty());
    }

    #[test]
    fn a_notice_has_no_name_and_no_amount() {
        let notices = Seen::default().news(&found(true, true, &["a"]), language("en"));
        assert_eq!(notices[0].title, "Possible duplicate invoices");
        let said = format!("{notices:?}");
        assert!(!said.contains("Supply") && !said.contains("100"));
    }

    #[test]
    fn the_file_has_ids_only() {
        let path = std::env::temp_dir().join(format!("mela-seen-{}.json", std::process::id()));
        let mut seen = Seen::load(&path);
        told(&mut seen, &found(true, true, &["invoices:1-2"]));
        seen.save(&path).unwrap();
        assert_eq!(fs::read_to_string(&path).unwrap(), r#"{"duplicate_invoice":["invoices:1-2"]}"#);
        assert!(told(&mut Seen::load(&path), &found(true, true, &["invoices:1-2"])).is_empty());
        fs::write(&path, "{ not json").unwrap();
        assert_eq!(told(&mut Seen::load(&path), &found(true, true, &["invoices:1-2"])).len(), 1);
        fs::remove_file(path).unwrap();
    }

    #[test]
    fn on_the_start_page_many_of_a_kind_are_one_line() {
        let brief = |ok, names: &[&str]| found(ok, true, names).brief(language("en"));
        let two = brief(true, &["a", "b"]);
        assert_eq!(two["lines"].as_array().unwrap().len(), 2);
        // As an older server says it.
        assert_eq!((&two["lines"][0]["title"], &two["lines"][0]["about"]),
                   (&json!("Possible duplicate invoices"), &json!("Test Supply S.r.l.: 100.00 EUR")));
        let many = brief(true, &["a", "b", "c", "d"]);
        assert_eq!((many["lines"].as_array().unwrap().len(), &many["all"]), (1, &json!("All 4")));
        assert_eq!(many["lines"][0]["about"], "Test Supply S.r.l.: 100.00 EUR, and 3 more");
        // A check that failed does not look like one that found nothing.
        assert_eq!(brief(false, &[])["lines"][0]["failed"], true);
        assert_eq!(brief(true, &[])["lines"], json!([]));
    }

    #[test]
    fn what_a_finding_says_side_by_side() {
        let page = |findings: Value, code: &str, companies: bool| {
            let found: Found = serde_json::from_value(json!({"checks": [{"event": "x", "title": "X", "ok": true,
                "complete": true, "findings": findings}]})).unwrap();
            found.page(language(code), companies, true)["checks"][0].clone()
        };
        let pair = |to_do: &str| json!({"finding": "invoices:1-2", "text": "All of it", "to_do": to_do, "company_id": 7,
            "facts": {"company": "Test S.r.l.", "gross": "3137.11", "currency": "EUR", "same_number": false, "days_apart": 3,
                "invoices": [{"number": "14", "date": "2026-12-04"}, {"number": "23", "date": "2026-12-07"}]}});
        let one = page(json!([pair("Call")]), "it", true);
        let shown = &one["findings"][0];
        assert_eq!((&shown["title"], &shown["company"]), (&json!("Test S.r.l."), &json!(7)));
        let said: Vec<_> = shown["compare"].as_array().unwrap().iter()
            .map(|row| (row["one"].as_str().unwrap(), row["said"].as_str().unwrap(), row["same"] == true)).collect();
        assert_eq!(said, [("14", "diverso", false), ("2026-12-04", "a 3 giorni di distanza", false),
                          ("3.137,11 EUR", "uguale", true)]);
        // What to do is said once if it is the same for all.
        assert_eq!((&one["to_do"], &shown["to_do"]), (&json!("Call"), &Value::Null));
        let two = page(json!([pair("Call"), pair("Ask it back")]), "en", true);
        assert_eq!((&two["to_do"], &two["findings"][1]["to_do"]), (&Value::Null, &json!("Ask it back")));

        let shared = json!([{"finding": "iban:5-9", "text": "All of it", "to_do": "Call", "facts": {"iban": "IT…0008",
            "companies": [{"company_id": 5, "company": "Test A"}, {"company_id": 9, "company": "Test B"}]}}]);
        assert_eq!(page(shared.clone(), "en", true)["findings"][0]["companies"][1], json!({"id": 9, "title": "Test B"}));
        assert!(page(shared, "en", false)["findings"][0]["companies"][1]["id"].is_null());
        let document = page(json!([{"finding": "document:3", "text": "All of it", "document_id": 3, "facts": {
            "title": "Travel", "folder": "knowledge", "owner": "Demo person 3", "what": "Late."}}]), "en", true);
        assert_eq!((&document["findings"][0]["where"], &document["findings"][0]["what"]),
                   (&json!("knowledge, Demo person 3"), &json!("Late.")));
        // Of a newer server: its text is shown.
        let newer = page(json!([{"finding": "y:1", "text": "All of it", "facts": {"new": 1}}]), "en", true);
        assert_eq!(newer["findings"][0]["text"], "All of it");
        assert!(newer["findings"][0]["title"].is_null());
    }

    #[test]
    fn the_page_links_only_what_may_be_opened() {
        let page = found(true, true, &["a"]).page(language("en"), true, true);
        assert_eq!((&page["count"], &page["checks"][0]["findings"][0]["company"]), (&json!(1), &json!(7)));
        let page = found(true, true, &["a"]).page(language("en"), false, false);
        assert!(page["checks"][0]["findings"][0]["company"].is_null());
        assert!(found(true, true, &[]).page(language("en"), true, true)["checks"][0]["note"].is_string());
    }
}
