//! A list of the server as the page draws it: every cell is text that is ready to show.

use serde::Serialize;
use serde_json::Value;

use crate::{home::{self, due}, i18n::Language};

#[derive(Debug, Serialize)]
pub struct Table {
    pub columns: Vec<Column>,
    pub rows: Vec<Row>,
    /// "5 rows", of the whole list.
    pub count: String,
    /// The same, "5".
    pub total: String,
    pub totals: Vec<home::Total>,
    pub notes: Vec<String>,
    pub page: u64,
    pub pages: u64,
    /// "Page 1 of 3". None if there is only one.
    pub place: Option<String>,
    /// There are more columns than these.
    pub cut: bool,
}

#[derive(Debug, Serialize)]
pub struct Column {
    pub name: String,
    pub title: String,
    /// Figures stand under each other, at the right.
    pub figure: bool,
    /// Where it goes on a phone, where a row has two lines and opens to the rest.
    pub place: Place,
    /// Left out where there is room for a few columns only: the others say what matters.
    pub spare: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Place {
    /// Whom or what the row is about.
    Head,
    /// The amount that counts, and beside it its currency.
    Amount,
    Currency,
    /// Under the head, in small.
    Line,
    /// How late it is.
    Late,
    Rest,
}

#[derive(Debug, Serialize)]
pub struct Row {
    pub cells: Vec<String>,
    /// Opens the page of this company, with a click on its name.
    pub company: Option<i64>,
    /// It is past its due date.
    pub late: bool,
    /// Nothing is open any more.
    pub paid: bool,
    /// Opens this document, with a click on its title, and at this page.
    pub document: Option<u64>,
    pub document_page: Option<u64>,
}

/// None: this is not a list of a server that this app knows. `about_one`: on the page of a
/// company, where its name in every row says nothing.
pub fn table(found: &Value, language: &Language, about_one: bool) -> Option<Table> {
    let mut columns = Vec::new();
    let mut kinds = Vec::new();
    let given = found["columns"].as_array()?;
    // It says how late an invoice is, and whether it is one.
    let stand = given.iter().any(|column| column["name"] == "payment");
    for column in given {
        let (name, kind) = (column["name"].as_str()?, column["type"].as_str()?);
        if matches!(kind, "company" | "document") || (about_one && name == "company")
            || (stand && ["days_overdue", "doc_type"].contains(&name)) {
            continue;
        }
        kinds.push(kind);
        let title = if is_late(name, kind) { language.t("app.overdue") } else { column["title"].as_str()? };
        columns.push(Column {
            name: name.into(), title: title.into(), figure: matches!(kind, "number" | "integer"),
            place: Place::Rest, spare: false });
    }
    arrange(&mut columns, &kinds, found["totals"][0]["amount"].as_str());
    let given = found["rows"].as_array()?;
    let places: Vec<usize> = columns.iter().zip(&kinds).map(|(column, kind)| match *kind {
        "number" => given.iter().map(|row| decimals(&text(&row[&column.name]))).max().unwrap_or(0),
        _ => 0,
    }).collect();
    let rows = given.iter().map(|row| Row {
        cells: columns.iter().zip(&kinds).zip(&places)
            .map(|((column, kind), places)| {
                if column.name == "payment" {
                    return stands(row, language);
                }
                cell(&row[&column.name], &column.name, kind, *places, language)
            }).collect(),
        company: if about_one { None } else { row["company_id"].as_i64() },
        late: row["days_overdue"].as_i64() > Some(0),
        paid: row["payment"] == "paid",
        document: row["document_id"].as_u64(),
        document_page: row["document_id"].as_u64().and(row["page"].as_u64()),
    }).collect();
    let totals = home::totals(found, language, about_one)?;
    let (page, pages) = (found["page"].as_u64()?, found["pages"].as_u64()?);
    Some(Table {
        rows, totals, page, pages, cut: false,
        count: language.count(found["count"].as_u64()?, "row"),
        total: language.number(&found["count"].as_u64()?.to_string()),
        notes: found["notes"].as_array().into_iter().flatten().map(text).collect(),
        place: (pages > 1).then(|| language.with("desk.page", &[
            ("page", &language.number(&page.to_string())),
            ("pages", &language.number(&pages.to_string()))])),
        columns,
    })
}

fn is_late(name: &str, kind: &str) -> bool {
    name == "days_overdue" && kind == "integer"
}

/// By the names of the columns, since a company makes its own lists. `amount`: the one that the
/// server adds up first.
fn arrange(columns: &mut [Column], kinds: &[&str], amount: Option<&str>) {
    let at = |name: &str| columns.iter().position(|c| c.name == name);
    let first = |names: &[&str]| names.iter().find_map(|name| at(name));
    let of = |kind: &str| kinds.iter().position(|k| *k == kind);
    let head = first(&["company", "title", "number", "month"]).or(of("text")).unwrap_or(0);
    let late = at("days_overdue").filter(|i| kinds[*i] == "integer");
    let stand = at("payment");
    // What is open is what counts in a list of what is open. In another, most of it is zero.
    let amount = amount.and_then(at).or(late.and(at("outstanding"))).or(stand.and(at("gross")))
        .or(first(&["net", "total_net", "gross"])).or(of("number"));
    let currency = amount.and(at("currency"));
    let late = late.or(stand);
    let taken = [Some(head), amount, currency, late];
    let mut line: Vec<usize> = [at("number"), at("due_date").or(of("date"))].into_iter().flatten()
        .filter(|i| !taken.contains(&Some(*i))).collect();
    if line.is_empty() {
        line = (0..columns.len()).filter(|i| kinds[*i] == "text" && !taken.contains(&Some(*i)))
            .take(2).collect();
    }
    // What is still to be paid says more than what was once billed.
    let spare = amount.is_some() && amount == at("outstanding") && at("due_date").is_some();
    for (i, column) in columns.iter_mut().enumerate() {
        let is = |of: Option<usize>| of == Some(i);
        column.place = if i == head { Place::Head } else if is(amount) { Place::Amount }
            else if is(currency) { Place::Currency } else if is(late) { Place::Late }
            else if line.contains(&i) { Place::Line } else { Place::Rest };
        column.spare = spare && column.place == Place::Rest
            && ["invoice_date", "gross", "paid"].contains(&&*column.name);
    }
}

/// How it stands with an invoice, in a word: paid, or how late it is.
fn stands(row: &Value, language: &Language) -> String {
    match row["days_overdue"].as_i64() {
        Some(days @ 1..) => language.with("app.days_late", &[("days", &language.count(days.unsigned_abs(), "day"))]),
        Some(days) => language.with("app.due", &[("when", &due(days, language))]),
        None => language.value(&text(&row["payment"])),
    }
}

/// On the page of a company, of a list of invoices. The whole list has the rest.
const BRIEF: [&str; 10] = ["number", "doc_type", "invoice_date", "due_date", "payment", "days_overdue", "gross",
                           "outstanding", "currency", "unconfirmed"];

impl Table {
    pub fn shorten(&mut self) {
        let has = |name: &str| self.columns.iter().any(|c| c.name == name);
        if !["number", "invoice_date", "gross"].into_iter().all(has) {
            return;
        }
        let mut keep: Vec<(usize, usize)> = self.columns.iter().enumerate()
            .filter_map(|(i, c)| BRIEF.iter().position(|name| *name == c.name).map(|place| (place, i))).collect();
        keep.sort_unstable();
        self.cut = keep.len() < self.columns.len();
        let mut columns: Vec<Option<Column>> = self.columns.drain(..).map(Some).collect();
        self.columns = keep.iter().filter_map(|(_, i)| columns[*i].take()).collect();
        for row in &mut self.rows {
            row.cells = keep.iter().map(|(_, i)| std::mem::take(&mut row.cells[*i])).collect();
        }
    }
}

impl Table {
    /// On the page of a department: whom it is about, how much and until when. The whole list has
    /// the rest, and one that has no such columns stays as it is.
    pub fn only_what_matters(&mut self) {
        let keep: Vec<bool> = self.columns.iter().map(|c| c.place != Place::Rest).collect();
        self.cut = keep.contains(&false);
        let mut at = keep.iter();
        self.columns.retain(|_| *at.next().unwrap_or(&true));
        for row in &mut self.rows {
            let mut at = keep.iter();
            row.cells.retain(|_| *at.next().unwrap_or(&true));
        }
    }
}

fn cell(value: &Value, name: &str, kind: &str, places: usize, language: &Language) -> String {
    match (kind, value) {
        (_, Value::Null) => String::new(),
        // Only what is so stands out. The due date says the rest.
        ("boolean", _) => if value == true { language.t("common.yes").into() } else { String::new() },
        ("integer", _) if name == "days_overdue" => value.as_i64()
            .map_or_else(|| text(value), |days| due(days, language)),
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
                                         "73 giorni", "-7.944,64", "crm, erp", "sì"]);
        assert_eq!(found.rows[1].cells, ["", "Fattura", "", "tra 5 giorni", "12.121,92", "", ""]);
        assert_eq!((found.rows[0].company, found.rows[1].company), (Some(7), None));
        assert_eq!((found.rows[0].late, found.rows[1].late), (true, false));
        assert_eq!(found.columns[3].title, "Ritardo");
        assert_eq!(found.totals.iter().map(|t| (&*t.title, &*t.value, &*t.currency)).collect::<Vec<_>>(),
                   [("Da saldare", "41.189,64", "EUR"), ("Other sum", "5", "")]);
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
        assert_eq!(rows[0].cells[3], "7 days");
        assert_eq!((padded("1.5".into(), 2), padded("NaN".into(), 2)), ("1.50".into(), "NaN".into()));
    }

    #[test]
    fn on_the_page_of_a_company_its_name_is_not_repeated() {
        let found = table(&list(), language("en"), true).unwrap();
        assert!(found.columns.iter().all(|c| c.name != "company"));
        assert!(found.rows.iter().all(|r| r.company.is_none() && r.cells.len() == 6));
    }

    #[test]
    fn how_it_stands_with_an_invoice() {
        let column = |name: &str, kind: &str| json!({"name": name, "type": kind, "title": name});
        let found = json!({"count": 5, "page": 1, "pages": 1, "totals": [],
            "columns": [column("number", "text"), column("doc_type", "text"), column("invoice_date", "date"),
                        column("due_date", "date"), column("net", "number"), column("gross", "number"), column("currency", "text"),
                        column("outstanding", "number"), column("payment", "text"), column("days_overdue", "integer")],
            "rows": [{"number": "1", "gross": "5.00", "payment": "unpaid", "days_overdue": 44},
                     {"number": "2", "gross": "5.00", "payment": "unpaid", "days_overdue": -4},
                     {"number": "3", "gross": "5.00", "payment": "unpaid", "days_overdue": null},
                     {"number": "4", "gross": "5.00", "payment": "paid", "days_overdue": null},
                     {"number": "5", "gross": "5.00", "payment": "credit_note", "days_overdue": null}]});
        let mut found = table(&found, language("en"), true).unwrap();
        found.shorten();
        assert!(found.cut);
        assert_eq!(found.columns.iter().map(|c| &*c.name).collect::<Vec<_>>(),
                   ["number", "invoice_date", "due_date", "payment", "gross", "outstanding", "currency"]);
        assert_eq!((found.columns[3].place, found.columns[4].place), (Place::Late, Place::Amount));
        assert_eq!(found.rows.iter().map(|r| (&*r.cells[3], r.late, r.paid)).collect::<Vec<_>>(), [
            ("44 days late", true, false), ("due in 4 days", false, false), ("Unpaid", false, false),
            ("Paid", false, true), ("Credit note", false, false)]);
    }

    #[test]
    fn on_the_page_of_a_department_only_what_matters() {
        let mut found = table(&list(), language("en"), false).unwrap();
        found.only_what_matters();
        assert_eq!(found.columns.iter().map(|c| &*c.name).collect::<Vec<_>>(),
                   ["company", "due_date", "days_overdue", "outstanding"]);
        assert_eq!(found.rows[0].cells, ["<b>Demo</b> S.r.l.", "2026-10-17", "73 days", "-7,944.64"]);
        // Who it is about, and how many there are of them, does not change.
        assert_eq!((found.rows[0].company, found.cut, &*found.count), (Some(7), true, "1,201 rows"));
    }

    #[test]
    fn a_list_of_another_kind_is_not_shortened() {
        let mut found = table(&list(), language("en"), true).unwrap();
        let before = found.columns.len();
        found.shorten();
        assert!(!found.cut && found.columns.len() == before);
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
    fn where_a_column_goes_on_a_phone() {
        let places = |names: &[(&str, &str)]| {
            let mut columns: Vec<Column> = names.iter().map(|(name, _)| Column {
                name: name.to_string(), title: String::new(), figure: false, place: Place::Rest, spare: false,
            }).collect();
            arrange(&mut columns, &names.iter().map(|(_, kind)| *kind).collect::<Vec<_>>(), None);
            columns.into_iter().map(|c| (c.place, c.spare)).collect::<Vec<_>>()
        };
        use Place::*;
        assert_eq!(places(&[("company", "text"), ("number", "text"), ("invoice_date", "date"), ("due_date", "date"),
                            ("days_overdue", "integer"), ("gross", "number"), ("outstanding", "number"),
                            ("currency", "text")]),
                   [(Head, false), (Line, false), (Rest, true), (Line, false), (Late, false), (Rest, true),
                    (Amount, false), (Currency, false)]);
        assert_eq!(places(&[("number", "text"), ("order_date", "date"), ("status", "text"), ("total_net", "number")])
                       .into_iter().map(|p| p.0).collect::<Vec<_>>(), [Head, Line, Rest, Amount]);
        assert_eq!(places(&[("company", "text"), ("vat_id", "text"), ("city", "text"), ("phone", "text")])
                       .into_iter().map(|p| p.0).collect::<Vec<_>>(), [Head, Line, Line, Rest]);
        // The latest invoices, most of them paid.
        assert_eq!(places(&[("number", "text"), ("due_date", "date"), ("net", "number"), ("gross", "number"),
                            ("outstanding", "number")]),
                   [(Head, false), (Line, false), (Amount, false), (Rest, false), (Rest, false)]);
        assert_eq!(places(&[("month", "date"), ("currency", "text"), ("net", "number")])
                       .into_iter().map(|p| p.0).collect::<Vec<_>>(), [Head, Currency, Amount]);
        assert_eq!(places(&[("odd", "integer")]), [(Head, false)]);
        assert!(places(&[]).is_empty());
    }

    #[test]
    fn when_something_is_due() {
        assert_eq!([72, 1, 0, -1, -4].map(|days| due(days, language("en"))),
                   ["72 days", "1 day", "today", "in 1 day", "in 4 days"]);
    }

    #[test]
    fn a_time_is_cut_to_the_minute() {
        assert_eq!(time("2026-12-29T09:12:33.512+01:00"), "2026-12-29 09:12");
        assert_eq!(time("soon"), "soon");
    }
}
