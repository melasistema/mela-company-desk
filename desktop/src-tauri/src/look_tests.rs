//! The colours of the page: who has weak eyes or a poor screen has to be able to read it.

use std::collections::BTreeMap;

const STYLE: &str = include_str!("../../ui/style.css");
const ICONS: &str = include_str!("../../ui/icons.js");
const PAGE: &str = include_str!("../../ui/app.js");

type Colours = BTreeMap<&'static str, &'static str>;

/// The colours that are named between this line and the next `}`.
fn block(start: &str) -> Colours {
    let (_, rest) = STYLE.split_once(start).unwrap_or_else(|| panic!("{start} is not in style.css"));
    let (inside, _) = rest.split_once('}').unwrap();
    inside.lines().filter_map(|line| line.trim().strip_prefix("--")?.split_once(':'))
        .filter_map(|(name, rest)| Some((name, rest.trim().split(';').next()?)))
        .filter(|(_, value)| value.starts_with('#')).collect()
}

fn themes() -> [(&'static str, Colours); 2] {
    let light = block(":root {");
    let dark = light.clone().into_iter().chain(block("@media (prefers-color-scheme: dark) {\n  :root {"));
    [("dark", dark.collect()), ("light", light)]
}

fn contrast(one: &str, other: &str) -> f64 {
    let light = |colour: &str| {
        let part = |at: usize| {
            let value = f64::from(u8::from_str_radix(&colour[at..at + 2], 16).unwrap()) / 255.0;
            if value <= 0.04045 { value / 12.92 } else { ((value + 0.055) / 1.055).powf(2.4) }
        };
        0.2126 * part(1) + 0.7152 * part(3) + 0.0722 * part(5) + 0.05
    };
    let (a, b) = (light(one), light(other));
    a.max(b) / a.min(b)
}

#[test]
fn every_text_can_be_read_on_every_ground() {
    let grounds = ["bg-ground", "bg-deep", "bg-panel", "bg-hover", "bg-selected"];
    for (theme, colours) in themes() {
        let enough = |text: &str, ground: &str, least: f64| {
            let found = contrast(colours[text], colours[ground]);
            assert!(found >= least, "{theme}: {text} on {ground}: {found:.2}");
        };
        for ground in grounds {
            for text in ["text-main", "text-soft", "text-accent"] {
                enough(text, ground, 4.5);
            }
            enough("focus-ring", ground, 3.0);
        }
        for tone in ["critical", "warning", "good"] {
            for ground in [&format!("{tone}-soft"), "bg-ground", "bg-panel", "bg-deep"] {
                enough(&format!("{tone}-text"), ground, 4.5);
            }
            // What a note says is in the usual colours.
            enough("text-main", &format!("{tone}-soft"), 4.5);
            enough("text-soft", &format!("{tone}-soft"), 4.5);
        }
        for ground in ["accent-solid", "accent-hover", "accent-pressed"] {
            enough("text-on-accent", ground, 4.5);
        }
        // The edge of a field or a button. On the others there may be none.
        for ground in ["bg-ground", "bg-panel", "bg-hover"] {
            enough("line-control", ground, 3.0);
        }
    }
}

#[test]
fn the_way_around_has_the_dark_colours() {
    let [(_, dark), _] = themes();
    for (name, value) in block("#rail, #tabs {") {
        assert_eq!(dark[name], value, "{name}");
    }
}

#[test]
fn a_colour_is_written_once_and_used_by_its_name() {
    for (number, line) in STYLE.lines().enumerate() {
        let line = line.trim();
        let hex = line.split('#').skip(1).any(|rest| rest.len() >= 6
            && rest.bytes().take(6).all(|b| b.is_ascii_hexdigit()));
        assert!(!hex || line.starts_with("--"), "style.css:{}: {line}", number + 1);
        assert!(!line.contains("rgb") && !line.contains("hsl"), "style.css:{}: {line}", number + 1);
    }
    let known = block(":root {");
    for used in STYLE.split("var(--").skip(1).filter_map(|rest| rest.split(')').next()) {
        assert!(known.contains_key(used) || STYLE.contains(&format!("\n  --{used}: "))
                || STYLE.contains(&format!("\n    --{used}: ")), "--{used}");
    }
}

#[test]
fn every_icon_that_the_page_draws_is_there() {
    for name in PAGE.split("icon(\"").skip(1).filter_map(|rest| rest.split('"').next()) {
        assert!(ICONS.contains(&format!("\n  {name}: \"")), "{name}");
    }
}

/// The page may not do it either: the policy of the window forbids it, and nothing would say so.
#[test]
fn nothing_is_read_as_html_or_as_a_style() {
    for forbidden in ["innerHTML", "outerHTML", "insertAdjacentHTML", "style:", "\"style\""] {
        assert!(!PAGE.contains(forbidden), "{forbidden}");
    }
}
