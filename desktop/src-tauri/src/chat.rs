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
    let (mut used, mut read, mut search): (Vec<Value>, Vec<&Value>, _) = (Vec::new(), Vec::new(), Value::Null);
    for call in list("calls").chain(list("given")).filter(|call| call["ok"] == true) {
        if call["tool"] == "search_documents" {
            search = json!(text(&call["title"]));
            for passage in call["result"]["passages"].as_array().into_iter().flatten() {
                if !read.contains(&passage) {
                    read.push(passage);
                }
            }
        } else if let Some(one) = behind(call, language, may).filter(|one| !used.contains(one)) {
            used.push(one);
        }
    }
    // A document that the answer names stands there with its words, and the rest that was read under it.
    let mut sources = Vec::new();
    for one in list("sources") {
        let pages = one["pages"].as_array().map_or(&[][..], Vec::as_slice);
        let (words, others): (Vec<&Value>, Vec<&Value>) = read.into_iter().partition(|passage|
            passage["document_id"] == one["document_id"]
                && (pages.is_empty() || pages.contains(&passage["page"])));
        read = others;
        let places: Vec<String> = pages.iter()
            .map(|page| language.with("ask.page", &[("page", &language.number(&text(page)))])).collect();
        let mut source = json!({"id": may.documents.then(|| one["document_id"].as_u64()), "title": text(&one["title"]),
                                "page": pages.first().and_then(Value::as_u64), "place": places.join(", ")});
        if words.is_empty() {
            sources.push(source);
        } else {
            source["folder"] = json!(folder(words[0]));
            source["quotes"] = words.iter().map(|passage| flowing(&text(&passage["text"]))).collect();
            used.push(source);
        }
    }
    if !read.is_empty() {
        used.push(json!({"title": search, "passages": read.into_iter().map(|passage| json!({
            "id": may.documents.then(|| passage["document_id"].as_u64()), "title": text(&passage["title"]),
            "page": passage["page"].as_u64(), "text": flowing(&text(&passage["text"])),
            "place": passage["page"].as_u64().map(|page| language.with("app.document_page", &[
                ("page", &language.number(&page.to_string()))]))})).collect::<Vec<_>>()}));
    }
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

/// "finance/contracts": where the document is kept.
fn folder(passage: &Value) -> String {
    let path = text(&passage["path"]);
    let inside = path.rsplit_once('/').map(|(inside, _)| inside);
    [Some(text(&passage["folder"])), inside.map(String::from)].into_iter().flatten()
        .filter(|part| !part.is_empty()).collect::<Vec<_>>().join("/")
}

/// The lines of a page are as wide as its paper. One that was only broken there goes on: it is
/// long, and the next one starts in the middle of a sentence. Nothing but the break changes.
fn flowing(words: &str) -> String {
    let mut made = String::new();
    let mut before = 0;
    for line in words.lines() {
        if !made.is_empty() {
            made.push(if before >= 60 && line.starts_with(char::is_lowercase) { ' ' } else { '\n' });
        }
        made.push_str(line);
        before = line.chars().count();
    }
    made
}

/// One tool that was used, with its list, or with facts if that has a single row. None: it has
/// nothing to show.
fn behind(call: &Value, language: &Language, may: May) -> Option<Value> {
    let result = &call["result"];
    let period = |of: &Value| Some(format!("{} – {}", of["start_date"].as_str()?, of["end_date"].as_str()?));
    let about: Vec<String> = [
        result["company"]["company"].as_str().map(String::from),
        period(&result["period"]).or_else(|| result["as_of"].as_str().map(String::from)),
    ].into_iter().flatten().collect();
    let rows = &call["table"]["rows"];
    let rows = rows.as_str().map_or(rows, |key| &result[key]);
    let mut table = table::table(&json!({
        "columns": call["table"]["columns"], "rows": rows, "count": rows.as_array()?.len(),
        "page": 1, "pages": 1, "totals": [], "notes": result["notes"]}), language, false)?;
    for row in &mut table.rows {
        row.company = row.company.filter(|_| may.companies);
        row.document = row.document.filter(|_| may.documents);
    }
    let one_row = table.rows.len() == 1;
    let company = result["company"]["company_id"].as_i64().filter(|_| may.companies)
        .or(table.rows.first().filter(|_| one_row).and_then(|row| row.company));
    let mut one = json!({"title": text(&call["title"]), "about": about, "company": company});
    if one_row {
        one["facts"] = json!(facts(&table, &call["table"]["columns"], result["company"]["company"].as_str()));
        one["notes"] = json!(table.notes);
        one["document"] = json!(table.rows[0].document);
        one["document_page"] = json!(table.rows[0].document_page);
    } else {
        one["table"] = json!(table);
    }
    Some(one)
}

/// Amounts of money, by their names. What a company calls something else keeps its currency
/// beside it, since it may be hours or pieces.
const AMOUNTS: [&str; 15] = [
    "net", "vat", "gross", "paid", "outstanding", "total_net", "unconfirmed_net", "unconfirmed_outstanding",
    "days_1_30", "days_31_60", "days_61_90", "days_over_90", "order_net", "billed_net", "over_by"];

/// Name, value and currency of each column that has something to say.
fn facts(table: &table::Table, columns: &Value, company: Option<&str>) -> Vec<[String; 3]> {
    let cells = &table.rows[0].cells;
    let is_amount = |column: &table::Column| AMOUNTS.contains(&&*column.name);
    let currency = table.columns.iter().position(|column| column.name == "currency").map(|i| &cells[i]);
    // It is left out only if every figure that could need it has it.
    let told = table.columns.iter().any(is_amount) && columns.as_array().into_iter().flatten().all(|column| {
        let name = column["name"].as_str().unwrap_or_default();
        column["type"] != "number" || AMOUNTS.contains(&name) || name.ends_with("_pct")
    });
    table.columns.iter().zip(cells)
        .filter(|(column, cell)| !cell.is_empty() && !(told && column.name == "currency")
            && !(column.name == "company" && company == Some(cell)))
        .map(|(column, cell)| [column.title.clone(), cell.clone(),
            currency.filter(|_| is_amount(column)).cloned().unwrap_or_default()]).collect()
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
                    "invoices": [{"number": "00123", "gross": "1000.00", "company_id": 7},
                                 {"number": "00124", "gross": "5.00", "company_id": 7}]}},
                {"tool": "broken", "title": "Broken", "ok": false, "table": null, "result": {"error": "x"}}],
            "given": [{"tool": "search_documents", "title": "Search", "ok": true, "table": null,
                "result": {"passages": [
                    {"document_id": 5, "title": "Policy", "folder": "finance", "path": "rules/policy.pdf", "page": 2, "text": "35 EUR"},
                    {"document_id": 6, "title": "Other", "folder": "finance", "path": "o.pdf", "page": 4, "text": "x"}]}},
                {"tool": "search_documents", "title": "Search", "ok": true, "table": null, "result": {"passages": [
                    {"document_id": 6, "title": "Other", "folder": "finance", "path": "o.pdf", "page": 4, "text": "x"}]}}]})
    }

    #[test]
    fn an_answer_with_what_is_behind_it() {
        let shown = answer(&found(), language("en"), ALL).unwrap();
        assert_eq!(shown["check"], json!({"warn": false, "text": "Figures and dates found in the data: 2"}));
        let used = shown["used"].as_array().unwrap();
        assert_eq!(used.len(), 3);
        assert_eq!(used[0]["about"], json!(["Test S.r.l.", "2026-09-28 – 2026-12-28"]));
        assert_eq!(used[0]["company"], 7);
        assert_eq!(used[0]["table"]["rows"][0], json!({"cells": ["00123", "1,000.00"], "company": 7,
                                                       "late": false, "paid": false, "document": null, "document_page": null}));
        assert_eq!(used[0]["table"]["notes"], json!(["Mind."]));
        // The document that the answer names, with its words and not under "Documents:" again.
        assert_eq!(used[1], json!({"id": 5, "title": "Policy", "page": 2, "place": "p. 2, p. 3",
                                   "folder": "finance/rules", "quotes": ["35 EUR"]}));
        assert_eq!(shown["sources"], json!([]));
        // What else was read, once, although it was found twice.
        assert_eq!(used[2]["title"], "Search");
        assert_eq!(used[2]["passages"], json!([{"id": 6, "title": "Other", "page": 4, "place": "Page 4", "text": "x"}]));
        assert!(shown["by"].as_str().unwrap().contains("22"));
    }

    #[test]
    fn a_document_without_its_words_is_still_named() {
        let mut found = found();
        found["given"] = json!([]);
        found["calls"] = json!([]);
        let shown = answer(&found, language("en"), ALL).unwrap();
        assert_eq!(shown["sources"], json!([{"id": 5, "title": "Policy", "page": 2, "place": "p. 2, p. 3"}]));
        assert_eq!(shown["used"], json!([]));
    }

    fn one_row(columns: Value, row: Value) -> Value {
        let mut found = found();
        found["calls"] = json!([{"tool": "x", "title": "X", "ok": true, "table": {"rows": "rows", "columns": columns},
            "result": {"company": {"company_id": 7, "company": "Test S.r.l."}, "rows": [row], "notes": ["Mind."]}}]);
        found["given"] = json!([]);
        answer(&found, language("it"), ALL).unwrap()["used"][0].clone()
    }

    #[test]
    fn a_single_row_is_facts() {
        let column = |name: &str, kind: &str| json!({"name": name, "type": kind, "title": name});
        let one = one_row(json!([column("company", "text"), column("currency", "text"), column("net", "number"),
                                 column("share_pct", "number"), column("invoices", "integer"), column("due_date", "date")]),
                          json!({"company": "Test S.r.l.", "currency": "USD", "net": "20122.05", "share_pct": "3.1",
                                 "invoices": 3, "due_date": null}));
        assert_eq!(one["facts"], json!([["net", "20.122,05", "USD"], ["share_pct", "3,1", ""], ["invoices", "3", ""]]));
        assert_eq!((&one["company"], &one["notes"], &one["table"]), (&json!(7), &json!(["Mind."]), &Value::Null));
        // Hours are not euros: the currency stays a fact of its own.
        let one = one_row(json!([column("currency", "text"), column("net", "number"), column("hours", "number")]),
                          json!({"currency": "EUR", "net": "5.00", "hours": "2.5"}));
        assert_eq!(one["facts"], json!([["currency", "EUR", ""], ["net", "5,00", "EUR"], ["hours", "2,5", ""]]));
    }

    #[test]
    fn a_line_that_only_the_paper_broke_goes_on() {
        let long = "The energy price is fixed at 0.118 EUR per kWh for the first 12 months. After that it";
        assert_eq!(flowing(&format!("1. Price\n{long}\nfollows the market.\n2. Invoices\nsmall")),
                   format!("1. Price\n{long} follows the market.\n2. Invoices\nsmall"));
        assert_eq!(flowing(&format!("{long}\n12 months")), format!("{long}\n12 months"));
        assert_eq!(flowing(""), "");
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
        let used = &shown["used"];
        for one in [&used[0]["company"], &used[0]["table"]["rows"][0]["company"], &used[1]["id"], &used[2]["passages"][0]["id"]] {
            assert_eq!(one, &Value::Null);
        }
        assert_eq!(used[1]["title"], "Policy");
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
