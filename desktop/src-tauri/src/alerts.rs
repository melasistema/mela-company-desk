//! What there is to check, and what of it this computer has shown before.

use std::{collections::{BTreeMap, BTreeSet}, fs, io, path::Path};

use serde::Deserialize;
use serde_json::{Value, json};

use crate::i18n::Language;

#[derive(Deserialize)]
pub struct Found {
    pub checks: Vec<Check>,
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

    pub fn count(&self) -> usize {
        self.checks.iter().map(|check| check.findings.len()).sum()
    }

    /// `companies`, `documents`: whether this person may open one.
    pub fn page(&self, language: &Language, companies: bool, documents: bool) -> Value {
        let checks: Vec<Value> = self.checks.iter().map(|check| {
            let findings: Vec<Value> = check.findings.iter().map(|one| json!({
                "text": one.text, "to_do": one.to_do,
                "document": one.document_id.filter(|_| documents),
                "company": one.company_id.filter(|_| companies)})).collect();
            let note = if !check.ok {
                Some(language.t("app.check_failed"))
            } else if !check.complete {
                Some(language.t("app.check_cut"))
            } else if check.findings.is_empty() {
                Some(language.t("app.check_fine"))
            } else {
                None
            };
            json!({"event": check.event, "title": check.title, "findings": findings, "note": note, "failed": !check.ok})
        }).collect();
        json!({"checks": checks, "count": self.count()})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;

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
    fn the_page_links_only_what_may_be_opened() {
        let page = found(true, true, &["a"]).page(language("en"), true, true);
        assert_eq!((&page["count"], &page["checks"][0]["findings"][0]["company"]), (&json!(1), &json!(7)));
        let page = found(true, true, &["a"]).page(language("en"), false, false);
        assert!(page["checks"][0]["findings"][0]["company"].is_null());
        assert!(found(true, true, &[]).page(language("en"), true, true)["checks"][0]["note"].is_string());
    }
}
