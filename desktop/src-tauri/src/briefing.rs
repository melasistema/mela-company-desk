//! The briefing as the page draws it: the summary, what to do, and the lists it comes from.

use serde_json::{Value, json};

use crate::{chat::May, i18n::Language, table::{self, text}};

/// None: not the answer of a server that this app knows.
pub fn page(found: &Value, language: &Language, may: May) -> Option<Value> {
    let sections = found["sections"].as_array()?.iter()
        .map(|one| section(one, language, may)).collect::<Option<Vec<_>>>()?;
    let actions = found["actions"].as_array()?.iter().map(|one| {
        let severity = one["severity"].as_str()?;
        Some(json!({
            "severity": severity, "label": language.t(&format!("severity.{severity}")),
            "title": one["title"].as_str()?, "text": text(&one["text"]), "to_do": text(&one["to_do"]),
            "company": may.companies.then(|| one["company_id"].as_i64())}))
    }).collect::<Option<Vec<_>>>()?;
    let id = found["id"].as_i64()?;
    let earlier: Vec<Value> = found["all"].as_array().into_iter().flatten()
        .filter(|one| one["id"].as_i64() != Some(id))
        .map(|one| json!({"id": one["id"], "title": text(&one["as_of"])})).collect();
    Some(json!({
        "title": language.with("app.briefing_of", &[("date", found["as_of"].as_str()?)]),
        "by": match found["model"].as_str() {
            Some(model) => language.with("app.briefing_model", &[("model", model)]),
            None => language.t("app.briefing_plain").into(),
        },
        "sections": sections, "actions": actions,
        "more": (found["more"] == true).then(|| language.t("briefing.more")),
        "notes": found["notes"].as_array().into_iter().flatten().map(text).collect::<Vec<_>>(),
        "earlier": earlier}))
}

fn section(one: &Value, language: &Language, may: May) -> Option<Value> {
    let mut shown = json!({"title": one["title"].as_str()?, "text": one["text"].as_str()?, "table": null});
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
        assert_eq!(shown["earlier"], json!([{"id": 3, "title": "2026-12-21"}]));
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
    fn an_unknown_shape() {
        let may = May { companies: true, documents: true };
        assert!(page(&json!({"sections": []}), language("en"), may).is_none());
        let mut found = found();
        found["sections"][0]["table"] = json!({"rows": 3});
        assert!(page(&found, language("en"), may).is_none());
    }
}
