//! What a model writes, as a tree of a few known elements. HTML in it is dropped, and a link is only
//! its text: what a model says never decides where a click leads.

use pulldown_cmark::{Event, Options, Parser, Tag};
use serde_json::{Value, json};

/// Deeper than this, what is inside is shown without its form.
const DEEPEST: usize = 12;

/// A list of nodes: a text, or `{"tag", "children"}`.
pub fn nodes(text: &str) -> Value {
    // The outermost has no tag. Neither has what is not shown as an element.
    let mut open: Vec<(Option<&'static str>, Option<u64>, Vec<Value>)> = vec![(None, None, vec![])];
    let mut in_head = false;
    for event in Parser::new_ext(text, Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH) {
        let mut put = |node: Value| open.last_mut().expect("the outermost stays").2.push(node);
        match event {
            Event::Text(text) => put(json!(&*text)),
            Event::Code(text) => put(json!({"tag": "code", "children": [&*text]})),
            Event::SoftBreak => put(json!("\n")),
            Event::HardBreak => put(json!({"tag": "br", "children": []})),
            Event::Rule => put(json!({"tag": "hr", "children": []})),
            Event::Start(tag) => {
                in_head = matches!(tag, Tag::TableHead) || (in_head && !matches!(tag, Tag::TableRow));
                let start = if let Tag::List(start) = tag { start } else { None };
                let name = if open.len() > DEEPEST { None } else { element(&tag, in_head) };
                open.push((name, start, vec![]));
            }
            Event::End(_) if open.len() > 1 => {
                let (tag, start, children) = open.pop().expect("more than one");
                let into = &mut open.last_mut().expect("the outermost stays").2;
                match (tag, start) {
                    (Some(tag), Some(start)) =>
                        into.push(json!({"tag": tag, "start": start, "children": children})),
                    (Some(tag), None) => into.push(json!({"tag": tag, "children": children})),
                    (None, _) => into.extend(children),
                }
            }
            _ => {}
        }
    }
    json!(open.swap_remove(0).2)
}

fn element(tag: &Tag, in_head: bool) -> Option<&'static str> {
    Some(match tag {
        Tag::Paragraph => "p",
        Tag::Heading { .. } => "h3",
        Tag::BlockQuote(_) => "blockquote",
        Tag::CodeBlock(_) => "pre",
        Tag::List(None) => "ul",
        Tag::List(Some(_)) => "ol",
        Tag::Item => "li",
        Tag::Emphasis => "em",
        Tag::Strong => "strong",
        Tag::Strikethrough => "del",
        Tag::Table(_) => "table",
        Tag::TableHead | Tag::TableRow => "tr",
        Tag::TableCell if in_head => "th",
        Tag::TableCell => "td",
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn node(tag: &str, children: Value) -> Value {
        json!({"tag": tag, "children": children})
    }

    #[test]
    fn what_models_write() {
        assert_eq!(nodes("We spent **1,000.00 EUR**.\n\n- one\n- `two`"), json!([
            node("p", json!(["We spent ", node("strong", json!(["1,000.00 EUR"])), "."])),
            node("ul", json!([node("li", json!(["one"])),
                              node("li", json!([node("code", json!(["two"]))]))]))]));
        assert_eq!(nodes("30. December")[0]["start"], 30);
        assert_eq!(nodes("| a |\n|---|\n| 1 |"), json!([node("table", json!([
            node("tr", json!([node("th", json!(["a"]))])),
            node("tr", json!([node("td", json!(["1"]))]))]))]));
    }

    #[test]
    fn html_and_addresses_are_dropped() {
        let found = nodes("<script>alert(1)</script>\n\nA <img src=x onerror=y>[link](https://evil.example) \
                           ![pic](https://evil.example/p.png) 3 < 5").to_string();
        for gone in ["script", "alert", "onerror", "evil", "href", "src"] {
            assert!(!found.contains(gone), "{gone}: {found}");
        }
        assert!(found.contains("link") && found.contains("pic") && found.contains('<'));
    }

    #[test]
    fn a_very_deep_text_is_still_a_shallow_tree() {
        let found = nodes(&(">".repeat(20_000) + " deep")).to_string();
        assert!(found.contains("deep"));
        assert!(found.matches("blockquote").count() <= DEEPEST);
    }
}
