//! A list of the server as the page draws it: every cell is text that is ready to show.

use serde::Serialize;
use serde_json::Value;

use crate::i18n::Language;

#[derive(Debug, Serialize)]
pub struct Table {
    pub columns: Vec<Column>,
    pub rows: Vec<Row>,
    /// "5 rows", of the whole list.
    pub count: String,
    pub totals: Vec<Total>,
    pub notes: Vec<String>,
    pub page: u64,
    pub pages: u64,
    /// "Page 1 of 3". None if there is only one.
    pub place: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Column {
    pub name: String,
    pub title: String,
    /// Figures stand under each other, at the right.
    pub figure: bool,
}

#[derive(Debug, Serialize)]
pub struct Row {
    pub cells: Vec<String>,
    /// Opens the page of this company, with a click on its name.
    pub company: Option<i64>,
    /// Opens this document, with a click on its title, and at this page.
    pub document: Option<u64>,
    pub document_page: Option<u64>,
}

#[derive(Debug, PartialEq, Serialize)]
pub struct Total {
    pub title: String,
    pub value: String,
}

/// None: this is not a list of a server that this app knows. `about_one`: on the page of a
/// company, where its name in every row says nothing.
pub fn table(found: &Value, language: &Language, about_one: bool) -> Option<Table> {
    let mut columns = Vec::new();
    let mut kinds = Vec::new();
    for column in found["columns"].as_array()? {
        let (name, kind) = (column["name"].as_str()?, column["type"].as_str()?);
        if matches!(kind, "company" | "document") || (about_one && name == "company") {
            continue;
        }
        kinds.push(kind);
        columns.push(Column {
            name: name.into(), title: column["title"].as_str()?.into(),
            figure: matches!(kind, "number" | "integer") });
    }
    let given = found["rows"].as_array()?;
    let places: Vec<usize> = columns.iter().zip(&kinds).map(|(column, kind)| match *kind {
        "number" => given.iter().map(|row| decimals(&text(&row[&column.name]))).max().unwrap_or(0),
        _ => 0,
    }).collect();
    let rows = given.iter().map(|row| Row {
        cells: columns.iter().zip(&kinds).zip(&places)
            .map(|((column, kind), places)| {
                cell(&row[&column.name], &column.name, kind, *places, language)
            }).collect(),
        company: if about_one { None } else { row["company_id"].as_i64() },
        document: row["document_id"].as_u64(),
        document_page: row["document_id"].as_u64().and(row["page"].as_u64()),
    }).collect();
    let title = |name: &str| columns.iter().find(|c| c.name == name)
        .map_or_else(|| language.column(name), |c| c.title.clone());
    let mut totals = Vec::new();
    for total in found["totals"].as_array()? {
        let currency = total["currency"].as_str().unwrap_or_default();
        for (name, value) in total["sums"].as_object()? {
            let value = format!("{} {currency}", language.number(&text(value)));
            totals.push(Total { title: title(name), value: value.trim_end().into() });
        }
    }
    let (page, pages) = (found["page"].as_u64()?, found["pages"].as_u64()?);
    Some(Table {
        rows, totals, page, pages,
        count: language.count(found["count"].as_u64()?, "row"),
        notes: found["notes"].as_array().into_iter().flatten().map(text).collect(),
        place: (pages > 1).then(|| language.with("desk.page", &[
            ("page", &language.number(&page.to_string())),
            ("pages", &language.number(&pages.to_string()))])),
        columns,
    })
}

fn cell(value: &Value, name: &str, kind: &str, places: usize, language: &Language) -> String {
    match (kind, value) {
        (_, Value::Null) => String::new(),
        // Only what is so stands out. The due date says the rest.
        ("boolean", _) => if value == true { language.t("common.yes").into() } else { String::new() },
        ("integer", _) if name == "days_overdue" && value.as_i64() <= Some(0) => String::new(),
        ("number", _) => language.number(&padded(text(value), places)),
        ("integer", _) => language.number(&text(value)),
        ("time", _) => time(&text(value)),
        (_, Value::Array(items)) => items.iter().map(text).collect::<Vec<_>>().join(", "),
        _ => language.value(&text(value)),
    }
}

fn decimals(figure: &str) -> usize {
    figure.split_once('.').map_or(0, |(_, fraction)| fraction.len())
}

/// Zeros at the end, so that the marks of a column stand under each other: 0 next to 0.50 is 0.00.
fn padded(figure: String, places: usize) -> String {
    let missing = places.saturating_sub(decimals(&figure));
    if missing == 0 || !figure.ends_with(|c: char| c.is_ascii_digit()) {
        return figure;
    }
    let mark = if figure.contains('.') { "" } else { "." };
    figure + mark + &"0".repeat(missing)
}

pub fn text(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

/// `2026-12-29T09:12:33.5+01:00` → `2026-12-29 09:12`. The server gives the time of the company.
pub fn time(text: &str) -> String {
    text.get(..16).map_or_else(|| text.into(), |start| start.replace('T', " "))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;
    use serde_json::json;

    fn list() -> Value {
        json!({
            "name": "unpaid", "title": "Unpaid", "count": 1201, "page": 2, "pages": 13,
            "columns": [
                {"name": "company_id", "type": "company", "title": "Company number"},
                {"name": "company", "type": "text", "title": "Azienda"},
                {"name": "doc_type", "type": "text", "title": "Documento"},
                {"name": "due_date", "type": "date", "title": "Scadenza"},
                {"name": "days_overdue", "type": "integer", "title": "Giorni di ritardo"},
                {"name": "outstanding", "type": "number", "title": "Da saldare"},
                {"name": "systems", "type": "list", "title": "Presente in"},
                {"name": "unconfirmed", "type": "boolean", "title": "Da confermare"}],
            "rows": [
                {"company_id": 7, "company": "<b>Demo</b> S.r.l.", "doc_type": "credit_note",
                 "due_date": "2026-10-17", "days_overdue": 73, "outstanding": "-7944.64",
                 "systems": ["crm", "erp"], "unconfirmed": true},
                {"company_id": null, "company": null, "doc_type": "invoice", "due_date": null,
                 "days_overdue": -5, "outstanding": "12121.92", "systems": null,
                 "unconfirmed": false}],
            "totals": [{"currency": "EUR", "count": 2, "sums": {"outstanding": "41189.64"}},
                       {"currency": null, "count": 1, "sums": {"other_sum": "5"}}],
            "notes": ["Two of these may be one company."]})
    }

    #[test]
    fn a_list_is_ready_to_show() {
        let found = table(&list(), language("it"), false).unwrap();
        assert_eq!(found.columns.iter().map(|c| c.figure).collect::<Vec<_>>(),
                   [false, false, false, true, true, false, false]);
        assert_eq!(found.rows[0].cells, ["<b>Demo</b> S.r.l.", "Nota di credito", "2026-10-17",
                                         "73", "-7.944,64", "crm, erp", "sì"]);
        assert_eq!(found.rows[1].cells, ["", "Fattura", "", "", "12.121,92", "", ""]);
        assert_eq!((found.rows[0].company, found.rows[1].company), (Some(7), None));
        assert_eq!(found.totals, [
            Total { title: "Da saldare".into(), value: "41.189,64 EUR".into() },
            Total { title: "Other sum".into(), value: "5".into() }]);
        assert!(found.count.starts_with("1.201 "));
        assert_eq!(found.place.as_deref(), Some("Pagina 2 di 13"));
        assert_eq!(found.notes.len(), 1);
    }

    #[test]
    fn the_figures_of_a_column_have_the_same_decimals() {
        let mut found = list();
        found["rows"][1]["outstanding"] = json!("0");
        found["rows"][0]["days_overdue"] = json!(7);
        let rows = table(&found, language("en"), false).unwrap().rows;
        assert_eq!((&*rows[0].cells[4], &*rows[1].cells[4]), ("-7,944.64", "0.00"));
        assert_eq!(rows[0].cells[3], "7");
        assert_eq!((padded("1.5".into(), 2), padded("NaN".into(), 2)), ("1.50".into(), "NaN".into()));
    }

    #[test]
    fn on_the_page_of_a_company_its_name_is_not_repeated() {
        let found = table(&list(), language("en"), true).unwrap();
        assert!(found.columns.iter().all(|c| c.name != "company"));
        assert!(found.rows.iter().all(|r| r.company.is_none() && r.cells.len() == 6));
    }

    #[test]
    fn a_list_of_an_unknown_shape_is_none_and_no_panic() {
        for missing in ["columns", "rows", "totals", "count", "page", "pages"] {
            let mut found = list();
            found.as_object_mut().unwrap().remove(missing);
            assert!(table(&found, language("en"), false).is_none(), "{missing}");
        }
        assert!(table(&json!([1]), language("en"), false).is_none());
    }

    #[test]
    fn a_time_is_cut_to_the_minute() {
        assert_eq!(time("2026-12-29T09:12:33.512+01:00"), "2026-12-29 09:12");
        assert_eq!(time("soon"), "soon");
    }
}
