//! The briefing as the page draws it: the summary, what to do, and the lists it comes from.

use serde_json::{Value, json};

use crate::{chat::May, i18n::Language, table::{self, text}};

/// None: not the answer of a server that this app knows.
pub fn page(found: &Value, language: &Language, may: May) -> Option<Value> {
    let title = |day: &str| language.with("app.briefing_of", &[("date", day)]);
    let sections = found["sections"].as_array()?.iter()
        .map(|one| section(one, language, may)).collect::<Option<Vec<_>>>()?;
    let actions = found["actions"].as_array()?.iter().map(|one| {
        let severity = one["severity"].as_str()?;
        Some(json!({
            "severity": severity, "label": language.t(&format!("severity.{severity}")),
            "title": one["title"].as_str()?, "text": text(&one["text"]), "to_do": text(&one["to_do"]),
            "company": may.companies.then(|| one["company_id"].as_i64())}))
    }).collect::<Option<Vec<_>>>()?;
    let day = found["as_of"].as_str()?;
    // The newest is the first. In another language than that of the list it has another id.
    let all: Vec<&Value> = found["all"].as_array().into_iter().flatten().collect();
    let place = all.iter().position(|one| one["id"] == found["id"]);
    let earlier: Vec<Value> = all.iter().enumerate()
        .filter(|(i, one)| place.map_or_else(|| one["as_of"].as_str() < Some(day), |place| *i > place))
        .map(|(_, one)| json!({"id": one["id"], "title": title(&text(&one["as_of"]))})).collect();
    Some(json!({
        "title": title(day),
        "by": match found["model"].as_str() {
            Some(model) => language.with("app.briefing_model", &[("model", model)]),
            None => language.t("app.briefing_plain").into(),
        },
        "figures": found["figures"].as_array().into_iter().flatten()
            .filter_map(|one| figure(one, language)).collect::<Vec<_>>(),
        "sections": sections, "actions": actions,
        "more": (found["more"] == true).then(|| language.t("briefing.more")),
        "notes": found["notes"].as_array().into_iter().flatten().map(text).collect::<Vec<_>>(),
        "earlier": earlier}))
}

/// A total above the text, and one line on what it means. None: one of a newer server. An earlier
/// briefing has none at all.
fn figure(one: &Value, language: &Language) -> Option<Value> {
    let name = one["name"].as_str()?;
    let label = match name {
        "spend" | "trend" => language.with("app.spend_over", &[("months", &language.number(&text(&one["months"])))]),
        "receivables" => language.t("app.overdue_from").into(),
        _ => return None,
    };
    let totals = one["totals"].as_array()?;
    let amount = |of: &Value| language.number(&text(of));
    let Some(first) = totals.first() else {
        let line = if name == "receivables" { "app.nothing_overdue" } else { "app.empty" };
        return Some(json!({"name": name, "title": label, "value": "0", "currency": "", "late": false,
                           "line": language.t(line), "others": []}));
    };
    let line = match name {
        "spend" => language.count(first["companies"].as_u64()?, "supplier"),
        "trend" => match first["change_pct"].as_str().map(|pct| (pct, pct.strip_prefix('-'))) {
            Some((_, Some(less))) => language.with("app.less_before", &[("pct", &language.number(less))]),
            Some((pct, None)) if pct.bytes().any(|b| (b'1'..=b'9').contains(&b)) =>
                language.with("app.more_before", &[("pct", &language.number(pct))]),
            // As much as before, or nothing to measure against.
            _ => language.with("app.before", &[("amount", &amount(&first["before"]))]),
        },
        _ => {
            let count = language.count(first["companies"].as_u64()?, "customer");
            match first["oldest"].as_u64() {
                Some(days) => language.with("app.up_to_late", &[
                    ("count", &count), ("days", &language.count(days, "day"))]),
                None => count,
            }
        }
    };
    let others: Vec<String> = totals.iter().skip(1).map(|of| language.with("app.other_currency", &[
        ("amount", &amount(&of["amount"])), ("currency", &text(&of["currency"]))])).collect();
    Some(json!({"name": name, "title": label, "value": amount(&first["amount"]), "currency": first["currency"],
                "line": line, "late": name == "receivables", "others": others}))
}

fn section(one: &Value, language: &Language, may: May) -> Option<Value> {
    let mut shown = json!({"name": one["name"], "title": one["title"].as_str()?, "text": one["text"].as_str()?, "table": null});
    let given = &one["table"];
    if !given.is_null() {
        let mut table = table::table(&json!({
            "columns": given["columns"], "rows": given["rows"], "count": given["rows"].as_array()?.len(),
            "page": 1, "pages": 1, "totals": [], "notes": one["notes"]}), language, false)?;
        for row in &mut table.rows {
            row.company = row.company.filter(|_| may.companies);
            row.document = row.document.filter(|_| may.documents);
        }
        shown["table"] = json!(table);
    }
    Some(shown)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;

    fn found() -> Value {
        json!({"id": 5, "as_of": "2026-12-28", "language": "en", "model": null, "more": true,
            "notes": ["Old data."], "all": [{"id": 5, "as_of": "2026-12-28"}, {"id": 3, "as_of": "2026-12-21"}],
            "sections": [
                {"name": "spend", "title": "Suppliers", "text": "We spent 1,000.00 EUR.", "notes": ["Mind."],
                 "table": {"columns": [{"name": "company", "type": "text", "title": "Company"},
                                       {"name": "net", "type": "number", "title": "Net"}],
                           "rows": [{"company_id": 7, "company": "Test S.r.l.", "net": "1000.00"}]}},
                {"name": "invoices", "title": "Invoices", "text": "Nothing.", "table": null, "notes": []}],
            "actions": [{"severity": "critical", "title": "Possible duplicate: Test S.r.l.", "text": "A and B",
                         "to_do": "Call them", "company_id": 7}]})
    }

    #[test]
    fn a_briefing() {
        let shown = page(&found(), language("en"), May { companies: true, documents: true }).unwrap();
        assert_eq!(shown["title"], "Briefing of 2026-12-28");
        assert_eq!(shown["by"], "Written from fixed queries, without an AI model.");
        assert_eq!(shown["earlier"], json!([{"id": 3, "title": "Briefing of 2026-12-21"}]));
        // An older server gives no figures.
        assert_eq!(shown["figures"], json!([]));
        assert_eq!((&shown["actions"][0]["label"], &shown["actions"][0]["company"]), (&json!("Critical"), &json!(7)));
        let table = &shown["sections"][0]["table"];
        assert_eq!(table["rows"][0]["cells"], json!(["Test S.r.l.", "1,000.00"]));
        assert_eq!((&table["rows"][0]["company"], &table["notes"]), (&json!(7), &json!(["Mind."])));
        assert_eq!(shown["sections"][1]["table"], Value::Null);
        assert!(shown["more"].is_string());
    }

    #[test]
    fn another_language_a_model_and_a_caller_who_may_not_open_companies() {
        let mut found = found();
        found["model"] = json!("m-1");
        let shown = page(&found, language("it"), May { companies: false, documents: false }).unwrap();
        assert!(shown["by"].as_str().unwrap().starts_with("m-1 "));
        assert_eq!(shown["sections"][0]["table"]["rows"][0]["cells"][1], "1.000,00");
        assert_eq!((&shown["actions"][0]["company"], &shown["sections"][0]["table"]["rows"][0]["company"]),
                   (&Value::Null, &Value::Null));
    }

    #[test]
    fn only_what_is_earlier() {
        let earlier = |id: i64, day: &str| {
            let mut found = found();
            (found["id"], found["as_of"]) = (json!(id), json!(day));
            page(&found, language("en"), May { companies: true, documents: true }).unwrap()["earlier"].clone()
        };
        assert_eq!(earlier(3, "2026-12-21"), json!([]));
        // Opened in the other language, which has an id of its own.
        assert_eq!(earlier(6, "2026-12-28")[0]["id"], 3);
    }

    #[test]
    fn the_figures_above_the_text() {
        let figures = |totals: [Value; 3], code: &str| {
            let mut found = found();
            let [spend, trend, late] = totals;
            found["figures"] = json!([{"name": "spend", "months": 12, "totals": spend},
                {"name": "trend", "months": 3, "totals": trend}, {"name": "receivables", "totals": late},
                {"name": "of a newer server", "totals": []}]);
            page(&found, language(code), May { companies: true, documents: true }).unwrap()["figures"].clone()
        };
        let trend = |pct: Value| json!([{"currency": "EUR", "amount": "1500.00", "before": "1000.00", "change_pct": pct}]);
        let shown = figures([
            json!([{"currency": "EUR", "amount": "885022.13", "companies": 11},
                   {"currency": "USD", "amount": "16854.00", "companies": 1}]),
            trend(json!("56.85")),
            json!([{"currency": "EUR", "amount": "41189.64", "companies": 3, "oldest": 71}])], "en");
        assert_eq!(shown.as_array().unwrap().len(), 3);
        assert_eq!(shown[0], json!({"name": "spend", "title": "Suppliers, 12 months", "value": "885,022.13",
            "currency": "EUR", "line": "11 suppliers", "late": false, "others": ["and 16,854.00 USD"]}));
        assert_eq!((&shown[1]["title"], &shown[1]["line"]),
                   (&json!("Suppliers, 3 months"), &json!("56.85% more than before")));
        assert_eq!((&shown[2]["line"], &shown[2]["late"]), (&json!("3 customers, up to 71 days late"), &json!(true)));

        let line = |pct: Value| figures([json!([]), trend(pct), json!([])], "it")[1]["line"].clone();
        assert_eq!(line(json!("-12.50")), "12,50% in meno rispetto a prima");
        assert_eq!((line(json!("0.00")), line(Value::Null)), (json!("prima 1.000,00"), json!("prima 1.000,00")));
        let none = figures([json!([]), json!([]), json!([])], "en");
        assert_eq!((&none[2]["value"], &none[2]["line"], &none[2]["late"]),
                   (&json!("0"), &json!("Nothing is overdue"), &json!(false)));
        // Of a list that was cut, nobody knows the oldest.
        let cut = json!([{"currency": "EUR", "amount": "9.00", "companies": 1, "oldest": null}]);
        assert_eq!(figures([json!([]), json!([]), cut], "en")[2]["line"], "1 customer");
    }

    #[test]
    fn an_unknown_shape() {
        let may = May { companies: true, documents: true };
        assert!(page(&json!({"sections": []}), language("en"), may).is_none());
        let mut found = found();
        found["sections"][0]["table"] = json!({"rows": 3});
        assert!(page(&found, language("en"), may).is_none());
    }
}
