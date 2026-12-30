//! An answer of the assistant as the page draws it: the text, its check, the documents it names,
//! and the lists it comes from.

use serde_json::{Value, json};

use crate::{i18n::Language, markdown, table::{self, text}};

/// As much of an answer as goes back with the next question. The server takes no more.
const KEPT: usize = 4000;

/// What this caller may open.
#[derive(Clone, Copy)]
pub struct May {
    pub companies: bool,
    pub documents: bool,
}

/// None: not the answer of a server that this app knows.
pub fn answer(found: &Value, language: &Language, may: May) -> Option<Value> {
    let words = found["text"].as_str()?;
    let ok = found["stop"].as_str()? == "answered";
    let list = |name: &str| found[name].as_array().into_iter().flatten();
    let mut used: Vec<Value> = Vec::new();
    for call in list("calls").chain(list("given")).filter(|call| call["ok"] == true) {
        if let Some(one) = behind(call, language, may).filter(|one| !used.contains(one)) {
            used.push(one);
        }
    }
    let sources: Vec<Value> = list("sources").map(|one| {
        let pages: Vec<String> = one["pages"].as_array().into_iter().flatten()
            .map(|page| language.with("ask.page", &[("page", &language.number(&text(page)))])).collect();
        json!({"id": may.documents.then(|| one["document_id"].as_u64()), "title": text(&one["title"]),
               "page": one["pages"][0].as_u64(), "place": pages.join(", ")})
    }).collect();
    Some(json!({
        "ok": ok, "nodes": markdown::nodes(words), "check": ok.then(|| check(&found["check"], language)),
        "sources": sources, "used": used,
        "by": language.with("app.answered_by", &[
            ("model", found["model"].as_str().unwrap_or_default()),
            ("seconds", &language.number(&format!("{:.0}", found["seconds"].as_f64().unwrap_or_default())))]),
        "kept": words.chars().take(KEPT).collect::<String>()}))
}

/// The figures that are nowhere in the data have to be shown, whatever else is.
fn check(found: &Value, language: &Language) -> Value {
    let unknown: Vec<String> = ["figures", "dates"].into_iter()
        .flat_map(|name| found[name].as_array().into_iter().flatten()).map(text).collect();
    if !unknown.is_empty() {
        return json!({"warn": true, "text": language.with("ask.flagged", &[("figures", &unknown.join("; "))])});
    }
    match found["checked"].as_u64() {
        Some(count) if count > 0 => json!({"warn": false, "text": language.with(
            "ask.checked", &[("count", &language.number(&count.to_string()))])}),
        _ => Value::Null,
    }
}

/// One tool that was used, with its list or its passages. None: it has nothing to show.
fn behind(call: &Value, language: &Language, may: May) -> Option<Value> {
    let result = &call["result"];
    let period = |of: &Value| Some(format!("{} – {}", of["start_date"].as_str()?, of["end_date"].as_str()?));
    let about: Vec<String> = [
        result["company"]["company"].as_str().map(String::from),
        period(&result["period"]).or_else(|| result["as_of"].as_str().map(String::from)),
    ].into_iter().flatten().collect();
    let mut one = json!({"title": text(&call["title"]), "about": about.join(" · ")});
    if call["tool"] == "search_documents" {
        one["passages"] = result["passages"].as_array()?.iter().map(|passage| json!({
            "id": may.documents.then(|| passage["document_id"].as_u64()), "title": text(&passage["title"]),
            "page": passage["page"].as_u64(), "text": text(&passage["text"]),
            "place": passage["page"].as_u64().map(|page| language.with("app.document_page", &[
                ("page", &language.number(&page.to_string()))]))})).collect();
        return Some(one);
    }
    let rows = &call["table"]["rows"];
    let rows = rows.as_str().map_or(rows, |key| &result[key]);
    let mut table = table::table(&json!({
        "columns": call["table"]["columns"], "rows": rows, "count": rows.as_array()?.len(),
        "page": 1, "pages": 1, "totals": [], "notes": result["notes"]}), language, false)?;
    for row in &mut table.rows {
        row.company = row.company.filter(|_| may.companies);
        row.document = row.document.filter(|_| may.documents);
    }
    one["table"] = json!(table);
    Some(one)
}

/// Whether a question has every telling word of a title, in whatever form: "which customers have
/// unpaid invoices?" has those of "unpaid customer invoices". A title with one such word says too
/// little: "All customers" would fit whatever is asked about one.
pub fn fits(question: &str, title: &str) -> bool {
    let words = |text: &str| -> Vec<String> {
        text.split(|c: char| !c.is_alphanumeric()).filter(|word| word.chars().count() >= 4)
            .map(String::from).collect()
    };
    let (asked, wanted) = (words(question), words(title));
    wanted.len() >= 2 && wanted.iter().all(|word| asked.iter().any(|other| alike(word, other)))
}

/// The same word but for its ending: "fattura" and "fatture".
fn alike(one: &str, other: &str) -> bool {
    let same = one.chars().zip(other.chars()).take_while(|(a, b)| a == b).count();
    let shorter = one.chars().count().min(other.chars().count());
    same >= 4.max(shorter.saturating_sub(2))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;

    const ALL: May = May { companies: true, documents: true };

    fn found() -> Value {
        json!({"stop": "answered", "text": "We spent **1,000.00 EUR**.", "model": "m", "seconds": 21.6,
            "check": {"checked": 2, "figures": [], "dates": []},
            "sources": [{"document_id": 5, "title": "Policy", "pages": [2, 3]}],
            "calls": [
                {"tool": "find_company", "title": "Find a company", "ok": true, "table": null,
                 "result": {"companies": [{"company_id": 7, "company": "Test S.r.l."}]}},
                {"tool": "latest_invoices", "title": "Latest invoices", "ok": true,
                 "table": {"rows": "invoices", "columns": [
                    {"name": "number", "type": "text", "title": "Number"},
                    {"name": "gross", "type": "number", "title": "Gross"}]},
                 "result": {"company": {"company_id": 7, "company": "Test S.r.l."},
                    "period": {"start_date": "2026-09-28", "end_date": "2026-12-28"}, "notes": ["Mind."],
                    "invoices": [{"number": "00123", "gross": "1000.00", "company_id": 7}]}},
                {"tool": "broken", "title": "Broken", "ok": false, "table": null, "result": {"error": "x"}}],
            "given": [{"tool": "search_documents", "title": "Search", "ok": true, "table": null,
                "result": {"passages": [{"document_id": 5, "title": "Policy", "page": 2, "text": "35 EUR"}]}}]})
    }

    #[test]
    fn an_answer_with_what_is_behind_it() {
        let shown = answer(&found(), language("en"), ALL).unwrap();
        assert_eq!(shown["check"], json!({"warn": false, "text": "Figures and dates found in the data: 2"}));
        assert_eq!(shown["sources"], json!([{"id": 5, "title": "Policy", "page": 2, "place": "p. 2, p. 3"}]));
        let used = shown["used"].as_array().unwrap();
        assert_eq!(used.len(), 2);
        assert_eq!(used[0]["about"], "Test S.r.l. · 2026-09-28 – 2026-12-28");
        assert_eq!(used[0]["table"]["rows"][0], json!({"cells": ["00123", "1,000.00"], "company": 7,
                                                       "late": false, "paid": false, "document": null, "document_page": null}));
        assert_eq!(used[0]["table"]["notes"], json!(["Mind."]));
        assert_eq!((&used[1]["passages"][0]["text"], &used[1]["passages"][0]["place"]),
                   (&json!("35 EUR"), &json!("Page 2")));
        assert!(shown["by"].as_str().unwrap().contains("22"));
    }

    #[test]
    fn what_was_not_found_in_the_data_is_said() {
        let mut found = found();
        found["check"] = json!({"checked": 2, "figures": ["333.33"], "dates": ["2025-01-31"]});
        let shown = answer(&found, language("it"), ALL).unwrap();
        assert_eq!(shown["check"]["warn"], true);
        assert!(shown["check"]["text"].as_str().unwrap().contains("333.33; 2025-01-31"));
    }

    #[test]
    fn nothing_opens_that_the_caller_may_not_open() {
        let shown = answer(&found(), language("en"), May { companies: false, documents: false }).unwrap();
        assert_eq!((&shown["sources"][0]["id"], &shown["used"][0]["table"]["rows"][0]["company"],
                    &shown["used"][1]["passages"][0]["id"]), (&Value::Null, &Value::Null, &Value::Null));
    }

    #[test]
    fn no_answer_and_an_unknown_shape() {
        let stopped = answer(&json!({"stop": "max_steps", "text": "No answer."}), language("en"), ALL).unwrap();
        assert_eq!((&stopped["ok"], &stopped["check"]), (&json!(false), &Value::Null));
        assert!(answer(&json!({"stop": "answered"}), language("en"), ALL).is_none());
        assert!(answer(&json!([1]), language("en"), ALL).is_none());
    }

    #[test]
    fn a_question_that_a_button_answers() {
        for (question, title, wanted) in [
            ("which customers have unpaid invoices?", "unpaid customer invoices", true),
            ("quali fatture dei clienti sono insolute", "fatture clienti insolute", true),
            ("which orders are still open", "open orders", true),
            ("which contracts are open", "open orders", false),
            ("how many customers do we have", "all customers", false),
            ("show me the contacts and prices", "contracts and prices", false),
            ("", "open orders", false),
        ] {
            assert_eq!(fits(question, title), wanted, "{question}");
        }
    }
}
