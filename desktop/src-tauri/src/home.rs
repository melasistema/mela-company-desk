//! What the start page and the head of a list say in figures. The server worked out every amount;
//! here they get their marks and words. A floating-point number is only ever how long a bar is, or
//! the round number at an axis.

use serde::Serialize;
use serde_json::{Value, json};

use crate::{chat::May, i18n::Language, table::text};

/// The total of a list in one currency.
#[derive(Debug, Serialize)]
pub struct Total {
    /// Of the amount that counts, which is the first.
    pub title: String,
    pub value: String,
    /// "EUR". Empty if the list has no currency.
    pub currency: String,
    /// "5 invoices, 3 companies".
    pub about: String,
    /// The other amounts: VAT, gross.
    pub more: Vec<(String, String)>,
    pub ages: Vec<Age>,
}

/// How much of it is how late.
#[derive(Debug, Serialize)]
pub struct Age {
    pub title: String,
    pub value: String,
    pub count: String,
    /// Of the whole, from 0 to 100.
    pub share: f64,
}

/// What a row of this list is, by the names of its columns.
pub fn noun(found: &Value) -> &'static str {
    let has = |name: &str| found["columns"].as_array().is_some_and(|all| all.iter().any(|c| c["name"] == name));
    match has("number") {
        true if has("invoice_date") || has("due_date") => "invoice",
        true if has("order_date") => "order",
        // The total of one company.
        false if has("invoices") && has("credit_notes") && !has("company") => "invoice",
        _ => "row",
    }
}

/// None: not the totals of a server that this app knows.
pub fn totals(found: &Value, language: &Language, about_one: bool) -> Option<Vec<Total>> {
    let noun = noun(found);
    let names: Vec<&str> = found["columns"].as_array()?.iter().filter_map(|c| c["name"].as_str()).collect();
    let title = |name: &str| found["columns"].as_array().into_iter().flatten().find(|c| c["name"] == name)
        .and_then(|c| c["title"].as_str()).map_or_else(|| language.column(name), String::from);
    found["totals"].as_array()?.iter().enumerate().map(|(i, total)| {
        let mut sums: Vec<(&String, &Value)> = total["sums"].as_object()?.iter().collect();
        // In the order of the list, and first the one that the server put first.
        sums.sort_by_key(|(name, _)| (total["amount"] != name.as_str(), names.iter().position(|n| n == name)));
        let mut sums = sums.into_iter().map(|(name, value)| (title(name), language.number(&text(value))));
        let (first, value) = sums.next()?;
        let count = total["count"].as_u64()?;
        let companies = total["companies"].as_u64().filter(|_| !about_one)
            .map(|n| language.count(n, "company"));
        let about = match companies {
            // One row for each company: they are the same number.
            Some(companies) if noun == "row" => companies,
            Some(companies) => format!("{}, {companies}", language.count(count, noun)),
            None => language.count(count, noun),
        };
        let whole = figure_of(&total["sums"][total["amount"].as_str().unwrap_or_default()]);
        let ages = total["by_age"].as_array().into_iter().flatten()
            // What is not late is only there if there is some. None that is very late is good to know,
            // but once is enough.
            .filter(|age| (i == 0 && age["from"].is_u64()) || age["count"] != 0)
            .map(|age| Some(Age {
                title: age_title(age, language), value: language.number(&text(&age["sum"])),
                count: language.count(age["count"].as_u64()?, noun),
                share: share(figure_of(&age["sum"]), whole)}))
            .collect::<Option<Vec<_>>>()?;
        Some(Total {
            title: first, value, currency: total["currency"].as_str().unwrap_or_default().into(), about,
            more: sums.collect(), ages })
    }).collect()
}

fn age_title(age: &Value, language: &Language) -> String {
    let days = |n: &Value| language.number(&text(n));
    match (age["from"].as_i64(), age["to"].as_i64()) {
        (None, None) => language.t("app.no_due_date").into(),
        (None, _) => language.t("app.not_due").into(),
        // The last one starts the day after the one before it ends.
        (Some(from), None) => language.with("app.age_over", &[("from", &days(&json!(from - 1)))]),
        _ => language.with("app.age", &[("from", &days(&age["from"])), ("to", &days(&age["to"]))]),
    }
}

/// The total of a list, and one line on what it means.
pub fn figure(found: &Value, language: &Language) -> Option<Value> {
    let count = found["count"].as_u64()?;
    let all = found["totals"].as_array()?;
    let shown = totals(found, language, true)?;
    let late: u64 = all.iter().flat_map(|total| total["by_age"].as_array().into_iter().flatten())
        .filter(|age| age["from"].is_u64()).filter_map(|age| age["count"].as_u64()).sum();
    let oldest = all.iter().filter_map(|total| total["oldest"].as_i64()).max().unwrap_or(0);
    let noun = noun(found);
    // A list with one row for each company says it in the word for them, in the first currency.
    let companies = all.first().and_then(|total| total["companies"].as_u64()).filter(|_| noun == "row" && count > 0);
    let rows = companies.map_or_else(|| language.count(count, noun), |n| language.count(n, "company"));
    // How long until the first one is due, or since when it was.
    let first = all.iter().filter_map(|total| total["oldest"].as_i64()).max();
    let line = if let Some(line) = against_before(found, all, language) {
        line
    } else if count == 0 {
        language.t("app.empty").into()
    } else if late == 0 {
        match first {
            Some(days) => language.with("app.first_due", &[("count", &rows), ("when", &due(days, language))]),
            None => rows,
        }
    } else if late == count {
        language.with("app.all_late", &[
            ("count", &rows), ("days", &language.count(oldest.unsigned_abs(), "day"))])
    } else {
        language.with("app.some_late", &[("count", &rows), ("late", &language.number(&late.to_string()))])
    };
    Some(json!({
        "title": found["title"].as_str()?,
        "value": shown.first().map_or("0", |total| &total.value),
        "currency": shown.first().map(|total| &total.currency),
        "count": language.number(&count.to_string()), "line": line, "late": late > 0,
        "others": shown.iter().skip(1).map(|total| other(&total.value, &total.currency, language)).collect::<Vec<_>>(),
        "notes": notes(found)}))
}

/// The total of a period, with the one before it. None: it is not such a total. Without the role to
/// compare, it says how many invoices there are.
fn against_before(found: &Value, all: &[Value], language: &Language) -> Option<String> {
    let months = found["arguments"]["months_back"].as_u64().filter(|_| noun(found) == "invoice")?;
    let first = all.first()?;
    let (Some(before), pct) = (first["before"].as_str(), first["change_pct"].as_str()) else {
        return Some(language.count(first["count"].as_u64()?, "invoice"));
    };
    let some = |pct: &str| pct.bytes().any(|b| (b'1'..=b'9').contains(&b));
    let (key, pct) = match pct {
        // There is nothing to measure against.
        None => (if some(before) { "app.before" } else { "app.nothing_before" }, String::new()),
        Some(pct) if !some(pct) => ("app.same_as_before", String::new()),
        Some(pct) => match pct.strip_prefix('-') {
            Some(less) => ("app.less_than_before", language.number(less)),
            None => ("app.more_than_before", language.number(pct)),
        },
    };
    Some(language.with(key, &[("pct", &pct), ("amount", &language.number(before)),
                              ("months", &language.number(&months.to_string()))]))
}

/// "today", "in 4 days".
pub fn due(days: i64, language: &Language) -> String {
    match days {
        1.. => language.count(days.unsigned_abs(), "day"),
        0 => language.t("app.due_today").into(),
        _ => language.with("app.in_days", &[("days", &language.count(days.unsigned_abs(), "day"))]),
    }
}

/// The months of a list, a chart for each currency. None: not a list of months.
pub fn charts(found: &Value, language: &Language) -> Option<Value> {
    let rows = found["rows"].as_array()?;
    let mut currencies: Vec<&str> = Vec::new();
    for row in rows {
        let currency = row["currency"].as_str()?;
        if !currencies.contains(&currency) {
            currencies.push(currency);
        }
    }
    let charts: Vec<Value> = currencies.iter().map(|currency| {
        let months: Vec<&Value> = rows.iter().filter(|row| row["currency"] == *currency).collect();
        json!({"chart": chart(&months, currency, language), "currency": currency, "about": language.with("app.months_shown", &[
            ("months", &language.number(&months.len().to_string())), ("currency", currency)])})
    }).filter(|one| !one["chart"].is_null()).collect();
    Some(json!({"charts": charts, "notes": notes(found)}))
}

/// The companies of a list as bars, in the order of the list, and in one currency: that of the first
/// row, which is the one of the company if there is anything in it. None: not such a list.
pub fn ranking(found: &Value, language: &Language, may: May) -> Option<Value> {
    let rows = found["rows"].as_array()?;
    let own = rows.first().map(|row| text(&row["currency"])).unwrap_or_default();
    let by = [&found["arguments"]["rank_by"], &found["totals"][0]["amount"], &json!("net")].into_iter()
        .filter_map(Value::as_str).find(|name| rows.first().is_none_or(|row| !row[*name].is_null()))?.to_string();
    let all: Vec<&Value> = rows.iter().filter(|row| text(&row["currency"]) == own).collect();
    let largest = all.iter().map(|row| figure_of(&row[&*by])).fold(0.0, f64::max);
    let title = found["columns"].as_array()?.iter().find(|c| c["name"] == *by)
        .and_then(|c| c["title"].as_str()).map_or_else(|| language.column(&by), String::from).to_lowercase();
    let months = found["arguments"]["months_back"].as_u64()
        .map(|n| language.with("app.ranked_over", &[("months", &language.number(&n.to_string()))]));
    let about: Vec<String> = months.into_iter().chain([title, own]).filter(|said| !said.is_empty()).collect();
    Some(json!({
        "about": about.join(", "), "count": language.number(&found["count"].as_u64()?.to_string()),
        "notes": notes(found),
        "rows": all.iter().take(TOP).map(|row| json!({
            "title": text(&row["company"]), "value": language.number(&text(&row[&*by])),
            "company": row["company_id"].as_i64().filter(|_| may.companies),
            "share": share(figure_of(&row[&*by]), largest)})).collect::<Vec<_>>()}))
}

/// Companies in a ranking.
const TOP: usize = 5;

/// Another currency is said, and never added.
fn other(value: &str, currency: &str, language: &Language) -> String {
    language.with("app.other_currency", &[("amount", value), ("currency", currency)])
}

fn notes(found: &Value) -> Vec<String> {
    found["notes"].as_array().into_iter().flatten().map(text).collect()
}

/// The large panel: what was spent now and before, with whom, and in which month. All of it in one
/// currency, that of the company if there is any spend in it.
pub fn lead(found: &Value, name: &str, language: &Language, may: May) -> Option<Value> {
    let trend = &found["trend"];
    let months = language.number(&found["window_months"].as_u64()?.to_string());
    let months = [("months", &*months)];
    let title = language.with(&format!("app.lead.{name}"), &months);
    let all = trend["all_suppliers"].as_array()?;
    let Some(first) = all.first() else {
        return Some(json!({"title": title, "empty": language.t("app.empty")}));
    };
    let currency = first["currency"].as_str()?;
    let period = |of: &Value, label: &str| of["periods"].as_array()
        .and_then(|all| all.iter().find(|p| p["period"] == label).cloned()).unwrap_or_default();
    let (now, before) = (period(first, "current"), period(first, "previous"));
    let change = now["change_pct"].as_str().map(|change| format!(
        "{}{}%", if change.starts_with('-') { "" } else { "+" }, language.number(change)));

    let top: Vec<(&Value, Value)> = trend["suppliers"].as_array()?.iter()
        .filter(|one| one["currency"] == currency).map(|one| (one, period(one, "current")))
        // Who is only here because of the months before.
        .filter(|(_, now)| figure_of(&now["net"]) > 0.0).collect();
    let largest = top.iter().map(|(_, now)| figure_of(&now["net"])).fold(0.0, f64::max);
    let suppliers: Vec<Value> = top.iter().map(|(one, now)| json!({
        "title": text(&one["company"]), "value": language.number(&text(&now["net"])),
        "company": one["company_id"].as_i64().filter(|_| may.companies),
        "share": share(figure_of(&now["net"]), largest)})).collect();

    let others: Vec<String> = all.iter().skip(1)
        .map(|of| (of, period(of, "current")))
        .filter(|(_, now)| figure_of(&now["net"]) != 0.0)
        .map(|(of, now)| other(&language.number(&text(&now["net"])), &text(&of["currency"]), language)).collect();
    let bars: Vec<&Value> = found["months"].as_array()?.iter()
        .filter(|month| month["currency"] == currency).collect();
    Some(json!({
        "title": title, "value": language.number(&text(&now["net"])), "currency": currency, "change": change,
        "before": language.with("app.against_before", &[
            months[0], ("amount", &language.number(&text(&before["net"])))]),
        "others": others, "suppliers": suppliers, "suppliers_title": language.t("tool.top_suppliers"),
        "chart": chart(&bars, currency, language), "notes": notes(trend)}))
}

/// Bars from zero. Every place is in percent of the height, counted from the top.
fn chart(months: &[&Value], currency: &str, language: &Language) -> Value {
    let values: Vec<f64> = months.iter().map(|month| figure_of(&month["net"])).collect();
    let (high, low) = (values.iter().copied().fold(0.0, f64::max), values.iter().copied().fold(0.0, f64::min));
    if high == low {
        return Value::Null;
    }
    let step = step(high - low);
    let (top, bottom) = ((high / step).ceil() * step, (low / step).floor() * step);
    let place = |value: f64| (top - value) / (top - bottom) * 100.0;
    let lines = ((top - bottom) / step).round() as i32;
    let ticks: Vec<Value> = (0..=lines).map(|i| top - f64::from(i) * step)
        .map(|value| json!({"at": place(value), "title": round(value, 2, language)})).collect();
    let names: Vec<&str> = language.t("app.months").split_whitespace().collect();
    let largest = values.iter().position(|value| *value == high);
    let bars: Vec<Value> = months.iter().zip(&values).enumerate().map(|(i, (month, value))| {
        let number = month["month"].as_str().and_then(|day| day.get(5..7)?.parse::<usize>().ok()).unwrap_or(0);
        json!({
            "title": names.get(number.wrapping_sub(1)).copied().unwrap_or_default(),
            "from": place(value.max(0.0)), "to": place(value.min(0.0)), "below": *value < 0.0,
            "value": format!("{} {currency}", language.number(&text(&month["net"]))),
            "label": (largest == Some(i)).then(|| round(*value, 1, language))})
    }).collect();
    json!({"title": language.t("app.by_month"), "ticks": ticks, "bars": bars})
}

/// So that there are two to five lines, at round numbers.
fn step(span: f64) -> f64 {
    let ten = 10f64.powf((span / 4.0).log10().floor());
    [1.0, 2.0, 2.5, 5.0, 10.0].into_iter().map(|n| n * ten).find(|step| span / step <= 4.0).unwrap_or(ten * 10.0)
}

/// "112.4K", for an axis or above a bar. The amount to the cent is with the bar and in the list.
fn round(value: f64, places: usize, language: &Language) -> String {
    let (value, key) = match value.abs() {
        1_000_000.0.. => (value / 1_000_000.0, Some("app.millions")),
        1_000.0.. => (value / 1_000.0, Some("app.thousands")),
        _ => (value, None),
    };
    let text = format!("{value:.places$}");
    let number = language.number(text.trim_end_matches('0').trim_end_matches('.'));
    key.map_or(number.clone(), |key| language.with(key, &[("number", &number)]))
}

/// Only to draw with.
fn figure_of(amount: &Value) -> f64 {
    text(amount).parse().unwrap_or(0.0)
}

fn share(part: f64, whole: f64) -> f64 {
    if whole > 0.0 { (part / whole * 100.0).clamp(0.0, 100.0) } else { 0.0 }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::language;

    fn unpaid() -> Value {
        json!({"title": "Unpaid", "count": 6, "columns": [
                {"name": "company_id", "type": "company", "title": "Id"}, {"name": "number", "type": "text", "title": "Number"},
                {"name": "due_date", "type": "date", "title": "Due"}, {"name": "gross", "type": "number", "title": "Gross"},
                {"name": "outstanding", "type": "number", "title": "Open"}],
            "totals": [
                {"currency": "EUR", "count": 5, "amount": "outstanding", "companies": 3, "oldest": 72,
                 "sums": {"gross": "50000.00", "outstanding": "40000.00"}, "by_age": [
                    {"from": null, "to": 0, "count": 0, "sum": "0"},
                    {"from": 1, "to": 30, "count": 3, "sum": "30000.00"}, {"from": 31, "to": 60, "count": 0, "sum": "0"},
                    {"from": 61, "to": null, "count": 2, "sum": "10000.00"}]},
                {"currency": "USD", "count": 1, "amount": "outstanding", "companies": 1, "oldest": 80,
                 "sums": {"gross": "10.00", "outstanding": "10.00"}, "by_age": [
                    {"from": 61, "to": null, "count": 1, "sum": "10.00"}]}]})
    }

    #[test]
    fn the_total_of_a_list() {
        let found = totals(&unpaid(), language("en"), false).unwrap();
        assert_eq!((&*found[0].title, &*found[0].value, &*found[0].about),
                   ("Open", "40,000.00", "5 invoices, 3 companies"));
        assert_eq!(found[0].more, [("Gross".into(), "50,000.00".into())]);
        assert_eq!(found[0].ages.iter().map(|a| (&*a.title, &*a.count, a.share)).collect::<Vec<_>>(), [
            ("1 to 30 days late", "3 invoices", 75.0), ("31 to 60 days late", "0 invoices", 0.0),
            ("Over 60 days late", "2 invoices", 25.0)]);
        assert_eq!((&*found[1].about, &*found[1].currency), ("1 invoice, 1 company", "USD"));
        assert_eq!(totals(&unpaid(), language("it"), true).unwrap()[0].about, "5 fatture");
    }

    #[test]
    fn a_figure_and_what_it_means() {
        let shown = figure(&unpaid(), language("en")).unwrap();
        assert_eq!((&shown["value"], &shown["currency"], &shown["late"]),
                   (&json!("40,000.00"), &json!("EUR"), &json!(true)));
        // Of all currencies: the oldest is not one in euro.
        assert_eq!(shown["line"], "6 invoices, the oldest 80 days late");
        assert_eq!(shown["others"], json!(["and 10.00 USD"]));

        let mut some = unpaid();
        some["totals"][0]["by_age"][0]["count"] = json!(2);
        some["count"] = json!(8);
        assert_eq!(figure(&some, language("it")).unwrap()["line"], "8 fatture, di cui 6 in ritardo");
        let orders = json!({"title": "Orders", "count": 2, "columns": [{"name": "number"}, {"name": "order_date"}],
            "totals": [{"currency": null, "count": 2, "amount": "total_net", "sums": {"total_net": "5"}}]});
        let shown = figure(&orders, language("en")).unwrap();
        assert_eq!((&shown["line"], &shown["late"]), (&json!("2 orders"), &json!(false)));
        let none = figure(&json!({"title": "x", "count": 0, "columns": [], "totals": []}), language("en")).unwrap();
        assert_eq!((&none["value"], &none["line"]), (&json!("0"), &json!("Nothing here.")));
        assert!(figure(&json!({"title": "x"}), language("en")).is_none());
    }

    #[test]
    fn a_total_against_the_months_before() {
        let line = |before: Value, pct: Value| {
            let found = json!({"title": "Spend", "count": 1, "arguments": {"months_back": 12, "company_id": 7},
                "columns": [{"name": "net"}, {"name": "invoices"}, {"name": "credit_notes"}], "totals": [
                    {"currency": "EUR", "count": 4, "amount": "net", "sums": {"net": "900.00"}, "before": before, "change_pct": pct}]});
            figure(&found, language("en")).unwrap()["line"].as_str().unwrap().to_string()
        };
        assert_eq!(line(json!("936.00"), json!("-3.85")), "3.85% less than in the 12 months before");
        assert_eq!(line(json!("800.00"), json!("12.50")), "12.50% more than in the 12 months before");
        assert_eq!(line(json!("900.00"), json!("0.00")), "as much as in the 12 months before");
        assert_eq!(line(json!("0"), Value::Null), "nothing in the 12 months before");
        // Without the role to compare.
        assert_eq!(line(Value::Null, Value::Null), "4 invoices");
    }

    #[test]
    fn the_first_one_due() {
        let mut some = unpaid();
        some["totals"] = json!([{"currency": "EUR", "count": 6, "amount": "outstanding", "oldest": -12,
            "sums": {"outstanding": "40000.00"}, "by_age": [{"from": null, "to": 0, "count": 6, "sum": "40000.00"}]}]);
        assert_eq!(figure(&some, language("en")).unwrap()["line"], "6 invoices, the first due in 12 days");
    }

    #[test]
    fn a_list_of_companies_says_how_many() {
        let found = json!({"title": "Spend", "count": 13, "arguments": {"months_back": 12},
            "columns": [{"name": "company"}, {"name": "invoices"}, {"name": "net"}], "totals": [
                {"currency": "EUR", "count": 12, "companies": 12, "amount": "net", "sums": {"net": "900.00"}},
                {"currency": "USD", "count": 1, "companies": 1, "amount": "net", "sums": {"net": "5.00"}}]});
        let shown = figure(&found, language("en")).unwrap();
        assert_eq!((&shown["line"], &shown["others"]), (&json!("12 companies"), &json!(["and 5.00 USD"])));
    }

    #[test]
    fn a_ranking_is_in_one_currency() {
        let row = |id: u64, currency: &str, net: &str| json!({
            "company_id": id, "company": format!("Test {id}"), "currency": currency, "net": net});
        let found = json!({"count": 7, "arguments": {"months_back": 12, "rank_by": "net"}, "totals": [], "notes": ["Mind."],
            "columns": [{"name": "company", "title": "Company"}, {"name": "net", "title": "Net"}],
            "rows": [row(1, "EUR", "8000.00"), row(2, "EUR", "2000.00"), row(3, "USD", "9000.00"), row(4, "EUR", "5.00"),
                     row(5, "EUR", "4.00"), row(6, "EUR", "-3.00"), row(7, "EUR", "-4.00")]});
        let may = May { companies: true, documents: false };
        let shown = ranking(&found, language("en"), may).unwrap();
        assert_eq!((&shown["about"], &shown["count"], &shown["notes"]), (&json!("12 months, net, EUR"), &json!("7"), &json!(["Mind."])));
        let rows = shown["rows"].as_array().unwrap();
        assert_eq!(rows.iter().map(|r| (r["title"].as_str().unwrap(), r["share"].as_f64().unwrap())).collect::<Vec<_>>(), [
            ("Test 1", 100.0), ("Test 2", 25.0), ("Test 4", 0.0625), ("Test 5", 0.05), ("Test 6", 0.0)]);
        assert_eq!((&rows[0]["value"], &rows[0]["company"]), (&json!("8,000.00"), &json!(1)));
        let nobody = May { companies: false, documents: false };
        assert!(ranking(&found, language("en"), nobody).unwrap()["rows"][0]["company"].is_null());
        let empty = json!({"count": 0, "arguments": {}, "columns": [], "rows": [], "totals": []});
        assert_eq!(ranking(&empty, language("en"), may).unwrap()["rows"], json!([]));
        assert!(ranking(&json!({}), language("en"), may).is_none());
    }

    fn spend() -> Value {
        let of = |id: Value, name: Value, currency: &str, now: &str, before: &str, pct: Value| json!({
            "company_id": id, "company": name, "currency": currency, "periods": [
                {"period": "current", "net": now, "change_pct": pct}, {"period": "previous", "net": before}]});
        json!({"window_months": 3, "trend": {
                "all_suppliers": [of(Value::Null, Value::Null, "EUR", "208671.17", "133037.55", json!("56.85")),
                                  of(Value::Null, Value::Null, "USD", "2862.00", "0", Value::Null)],
                "suppliers": [of(json!(1), json!("Test A"), "EUR", "80000.00", "1", Value::Null),
                              of(json!(2), json!("Test B"), "EUR", "20000.00", "1", Value::Null),
                              of(json!(3), json!("Test C"), "EUR", "-5.00", "1", Value::Null),
                              of(json!(4), json!("Test D"), "USD", "2862.00", "0", Value::Null)],
                "notes": ["Mind."]},
            "months": [{"month": "2026-11-01", "currency": "EUR", "net": "-20000.00"},
                       {"month": "2026-12-01", "currency": "EUR", "net": "112400.00"},
                       {"month": "2026-12-01", "currency": "USD", "net": "900000.00"}]})
    }

    #[test]
    fn the_large_panel_is_in_one_currency() {
        let may = May { companies: true, documents: true };
        let shown = lead(&spend(), "supplier_spend", language("en"), may).unwrap();
        assert_eq!(shown["title"], "Supplier spend, last 3 months");
        assert_eq!((&shown["value"], &shown["change"]), (&json!("208,671.17"), &json!("+56.85%")));
        assert_eq!(shown["before"], "against the 3 months before, 133,037.55");
        assert_eq!((&shown["others"], &shown["notes"]), (&json!(["and 2,862.00 USD"]), &json!(["Mind."])));
        assert_eq!(shown["suppliers"], json!([
            {"title": "Test A", "value": "80,000.00", "company": 1, "share": 100.0},
            {"title": "Test B", "value": "20,000.00", "company": 2, "share": 25.0}]));
        let nobody = May { companies: false, documents: false };
        assert!(lead(&spend(), "supplier_spend", language("en"), nobody).unwrap()["suppliers"][0]["company"].is_null());
    }

    #[test]
    fn a_month_below_zero_hangs_from_the_line() {
        let shown = lead(&spend(), "supplier_spend", language("it"), May { companies: true, documents: true }).unwrap();
        let chart = &shown["chart"];
        assert_eq!(chart["ticks"].as_array().unwrap().iter().map(|t| t["title"].as_str().unwrap()).collect::<Vec<_>>(),
                   ["150k", "100k", "50k", "0", "-50k"]);
        let (first, last) = (&chart["bars"][0], &chart["bars"][1]);
        assert_eq!((&first["title"], &first["from"], &first["to"]), (&json!("nov"), &json!(75.0), &json!(85.0)));
        assert_eq!((&last["label"], &last["to"]), (&json!("112,4k"), &json!(75.0)));
        assert_eq!(last["value"], "112.400,00 EUR");
        assert!(first["label"].is_null());
    }

    #[test]
    fn nothing_spent_and_months_that_somebody_may_not_see() {
        let may = May { companies: true, documents: true };
        let mut found = spend();
        found["months"] = json!([]);
        assert!(lead(&found, "supplier_spend", language("en"), may).unwrap()["chart"].is_null());
        found["trend"]["all_suppliers"] = json!([]);
        assert_eq!(lead(&found, "supplier_spend", language("en"), may).unwrap()["empty"], "Nothing here.");
        assert!(lead(&json!({}), "supplier_spend", language("en"), may).is_none());
    }

    #[test]
    fn the_lines_of_a_chart_are_at_round_numbers() {
        for (span, wanted) in [(112_400.0, 50_000.0), (100.0, 25.0), (7.0, 2.0), (0.9, 0.25), (4_000_000.0, 1_000_000.0)] {
            assert!((step(span) - wanted).abs() < 1e-9, "{span}: {}", step(span));
        }
        assert_eq!([0.0, 950.0, 2500.0, 1_250_000.0].map(|v| round(v, 2, language("en"))), ["0", "950", "2.5K", "1.25M"]);
        assert_eq!(round(112_437.0, 1, language("it")), "112,4k");
    }

    #[test]
    fn every_language_has_twelve_months() {
        for language in crate::i18n::LANGUAGES.values() {
            assert_eq!(language.t("app.months").split_whitespace().count(), 12, "{}", language.code);
        }
    }
}
