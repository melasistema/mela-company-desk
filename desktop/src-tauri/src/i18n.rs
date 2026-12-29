//! The languages, from the files of the server. A figure is the same in each; only its marks
//! change, and it stays text: an amount never becomes a floating-point number.

use std::{collections::BTreeMap, sync::LazyLock};

use serde::Deserialize;

const REFERENCE: &str = "en";

#[derive(Deserialize)]
pub struct Language {
    #[serde(skip)]
    pub code: String,
    pub name: String,
    numbers: Marks,
    nouns: BTreeMap<String, Vec<String>>,
    columns: BTreeMap<String, String>,
    pub texts: BTreeMap<String, String>,
}

#[derive(Deserialize)]
struct Marks {
    decimal: String,
    thousands: String,
}

/// Every language that ships. A new file is here at the next build.
pub static LANGUAGES: LazyLock<BTreeMap<String, Language>> = LazyLock::new(|| {
    let text = include_str!(concat!(env!("OUT_DIR"), "/languages.json"));
    let mut found: BTreeMap<String, Language> =
        serde_json::from_str(text).expect("made by build.rs");
    for (code, language) in &mut found {
        language.code = code.clone();
    }
    found
});

/// The language for "it-IT", "it_IT.UTF-8" or "it"; else English.
pub fn language(tag: &str) -> &'static Language {
    let code = tag.split(['-', '_', '.']).next().unwrap_or_default().to_ascii_lowercase();
    LANGUAGES.get(&code).unwrap_or_else(|| &LANGUAGES[REFERENCE])
}

pub fn of_the_system() -> &'static Language {
    language(&sys_locale::get_locale().unwrap_or_default())
}

impl Language {
    pub fn t<'a>(&'a self, key: &'a str) -> &'a str {
        self.texts.get(key).map_or(key, String::as_str)
    }

    /// A text with its `{placeholders}` filled in. What is filled in is not looked at again.
    pub fn with(&self, key: &str, values: &[(&str, &str)]) -> String {
        let mut out = String::new();
        let mut rest = self.t(key);
        while let Some((before, after)) = rest.split_once('{') {
            out.push_str(before);
            let Some((name, tail)) = after.split_once('}') else { break };
            out.push_str(values.iter().find(|(n, _)| *n == name).map_or("", |(_, value)| value));
            rest = tail;
        }
        out + rest
    }

    pub fn column(&self, name: &str) -> String {
        self.columns.get(name).cloned().unwrap_or_else(|| plain(name))
    }

    /// A fixed word that a column holds, such as `credit_note`; anything else is itself.
    pub fn value(&self, text: &str) -> String {
        self.texts.get(&format!("value.{text}")).cloned().unwrap_or_else(|| text.to_string())
    }

    /// "3 invoices".
    pub fn count(&self, n: u64, noun: &str) -> String {
        let form = self.nouns.get(noun).and_then(|forms| forms.get(usize::from(n != 1)));
        format!("{} {}", self.number(&n.to_string()), form.map_or(noun, String::as_str))
    }

    /// `-7938.54` with the marks of this language. What is not a plain number stays as it is.
    pub fn number(&self, text: &str) -> String {
        let (sign, digits) = text.strip_prefix('-').map_or(("", text), |rest| ("-", rest));
        let (whole, fraction) = digits.split_once('.').map_or((digits, None), |(w, f)| (w, Some(f)));
        let plain = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
        if !plain(whole) || !fraction.is_none_or(plain) {
            return text.to_string();
        }
        let mut out = String::from(sign);
        for (i, digit) in whole.chars().enumerate() {
            if i > 0 && (whole.len() - i).is_multiple_of(3) {
                out.push_str(&self.numbers.thousands);
            }
            out.push(digit);
        }
        if let Some(fraction) = fraction {
            out.push_str(&self.numbers.decimal);
            out.push_str(fraction);
        }
        out
    }

    /// What somebody typed, as the server reads it: "1.234,5" is 1234.5 in Italian. None: it is
    /// not a number, or it could be read in two ways.
    pub fn typed(&self, text: &str) -> Option<String> {
        let text: String = text.chars().filter(|c| !c.is_whitespace()).collect();
        let (sign, digits) = text.strip_prefix('-').map_or(("", &*text), |rest| ("-", rest));
        let (whole, fraction) = digits
            .split_once(&self.numbers.decimal)
            .map_or((digits, None), |(w, f)| (w, Some(f)));
        let mut groups = whole.split(&*self.numbers.thousands);
        let first = groups.next()?;
        let rest: Vec<&str> = groups.collect();
        if rest.iter().any(|g| g.len() != 3) || (!rest.is_empty() && first.len() > 3) {
            return None;
        }
        let whole = first.to_string() + &rest.concat();
        let plain = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
        if !plain(&whole) || !fraction.is_none_or(plain) {
            return None;
        }
        Some(fraction.map_or(format!("{sign}{whole}"), |f| format!("{sign}{whole}.{f}")))
    }
}

/// `cost_center` → "Cost center".
fn plain(name: &str) -> String {
    let text = name.replace('_', " ");
    let mut letters = text.chars();
    letters.next().map_or(String::new(), |c| c.to_uppercase().chain(letters).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_language_is_found_from_what_a_system_says() {
        for (tag, code) in [("it-IT", "it"), ("it_IT.UTF-8", "it"), ("IT", "it"), ("en-GB", "en"),
                            ("xx-XX", "en"), ("", "en")] {
            assert_eq!(language(tag).code, code, "{tag}");
        }
    }

    #[test]
    fn a_figure_changes_only_its_marks() {
        let (en, it) = (language("en"), language("it"));
        for (given, english, italian) in [
            ("7938.54", "7,938.54", "7.938,54"),
            ("-1234567.80", "-1,234,567.80", "-1.234.567,80"),
            ("999", "999", "999"),
            ("0.05", "0.05", "0,05"),
            ("123456789012345678.99", "123,456,789,012,345,678.99", "123.456.789.012.345.678,99"),
            ("1E+3", "1E+3", "1E+3"),
            ("NaN", "NaN", "NaN"),
            ("", "", ""),
        ] {
            assert_eq!((en.number(given), it.number(given)), (english.into(), italian.into()));
        }
    }

    #[test]
    fn a_typed_figure_is_understood_or_refused() {
        let (en, it) = (language("en"), language("it"));
        assert_eq!(it.typed("1.234,50").as_deref(), Some("1234.50"));
        assert_eq!(en.typed(" 1,234.50 ").as_deref(), Some("1234.50"));
        assert_eq!(it.typed("1500").as_deref(), Some("1500"));
        // Fifteen and a half to one, and a mistake to the other.
        assert_eq!((en.typed("15.5").as_deref(), it.typed("15.5")), (Some("15.5"), None));
        for wrong in ["", "-", "abc", "1,2,3", "12 €", ".5", "5."] {
            assert_eq!(en.typed(wrong), None, "{wrong}");
        }
    }

    #[test]
    fn texts_are_filled_in_once() {
        let en = language("en");
        assert_eq!(en.with("app.saved", &[("file", "{file}")]), "Saved as {file}");
        assert_eq!(en.with("desk.page", &[("page", "2"), ("pages", "7")]), "Page 2 of 7");
        assert_eq!((en.count(1, "row"), en.count(1200, "row")), ("1 row".into(), "1,200 rows".into()));
    }

    #[test]
    fn names_nobody_translated_are_readable() {
        let it = language("it");
        assert_eq!((it.column("vat_id"), it.column("cost_type")),
                   ("Partita IVA".into(), "Cost type".into()));
        assert_eq!((it.value("credit_note"), it.value("Bozza")),
                   ("Nota di credito".into(), "Bozza".into()));
    }
}
