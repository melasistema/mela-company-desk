//! Requests to the server. An error comes back as a sentence in the user's language that says
//! what to do.

use std::{error::Error, time::Duration};

use reqwest::{Method, StatusCode, redirect::Policy};
use serde::Serialize;
use serde_json::Value;
use url::Url;

use crate::{i18n::Language, settings::is_this_computer};

/// Of a whole request, and of the silence between two parts of an answer.
const TIMEOUT: Duration = Duration::from_secs(30);
/// Of an answer that comes line by line. The server says every 10 seconds that it is still there.
const LONGEST: Duration = Duration::from_secs(3600);

/// What the page shows instead of a result.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct Failure {
    /// `key` and `app.error.key_needed` lead to the settings.
    pub code: String,
    pub message: String,
    /// From the server, in English, for whoever looks into it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub request_id: Option<String>,
}

impl Failure {
    pub fn new(language: &Language, key: &str, values: &[(&str, &str)]) -> Self {
        Self { code: key.into(), message: language.with(key, values), ..Self::default() }
    }
}

pub struct Client {
    outside: reqwest::Client,
    /// Never through a proxy: the key would leave this computer.
    inside: reqwest::Client,
}

/// Where a request goes, and as whom.
#[derive(Clone)]
pub struct Server {
    pub address: String,
    pub key: String,
    pub language: &'static Language,
}

impl Client {
    pub fn new() -> Self {
        let make = || {
            reqwest::Client::builder()
                .user_agent(concat!("mela-company-desk/", env!("CARGO_PKG_VERSION")))
                // It would take the key along to wherever it leads.
                .redirect(Policy::none())
                .connect_timeout(Duration::from_secs(10))
                .timeout(TIMEOUT)
                .read_timeout(TIMEOUT)
        };
        Self {
            outside: make().build().expect("a client with TLS"),
            inside: make().no_proxy().build().expect("a client"),
        }
    }

    pub async fn get(&self, server: &Server, path: &str) -> Result<Value, Failure> {
        self.json(server, Method::GET, path, None).await
    }

    pub async fn post(&self, server: &Server, path: &str, body: &Value) -> Result<Value, Failure> {
        self.json(server, Method::POST, path, Some(body)).await
    }

    async fn json(
        &self, server: &Server, method: Method, path: &str, body: Option<&Value>,
    ) -> Result<Value, Failure> {
        let (status, found) = self.send(server, method, path, body).await?;
        serde_json::from_slice(&found).map_err(|_| something_else(server, status))
    }

    /// The body of an answer that is a success.
    pub async fn send(
        &self, server: &Server, method: Method, path: &str, body: Option<&Value>,
    ) -> Result<(StatusCode, Vec<u8>), Failure> {
        let answer = self.request(server, method, path, body).send().await
            .map_err(|e| failed(server, &e))?;
        let status = answer.status();
        let found = answer.bytes().await.map_err(|e| failed(server, &e))?.to_vec();
        if status.is_success() { Ok((status, found)) } else { Err(refused(server, status, &found)) }
    }

    /// Reads an answer line by line, until `each` has what it wants.
    pub async fn lines<T>(
        &self, server: &Server, path: &str, body: &Value,
        mut each: impl FnMut(Value) -> Option<Result<T, Failure>>,
    ) -> Result<T, Failure> {
        let mut answer = self.request(server, Method::POST, path, Some(body))
            .header("Accept", "application/x-ndjson").timeout(LONGEST).send().await
            .map_err(|e| failed(server, &e))?;
        let status = answer.status();
        if !status.is_success() {
            let found = answer.bytes().await.map_err(|e| failed(server, &e))?;
            return Err(refused(server, status, &found));
        }
        let mut held: Vec<u8> = Vec::new();
        while let Some(part) = answer.chunk().await.map_err(|e| failed(server, &e))? {
            held.extend_from_slice(&part);
            while let Some(end) = held.iter().position(|byte| *byte == b'\n') {
                let line: Vec<u8> = held.drain(..=end).collect();
                let line = serde_json::from_slice(&line).map_err(|_| something_else(server, status))?;
                if let Some(found) = each(line) {
                    return found;
                }
            }
        }
        // It ended in the middle: the server was stopped.
        Err(Failure::new(server.language, "app.error.unreachable", &[("address", &server.address)]))
    }

    fn request(&self, server: &Server, method: Method, path: &str, body: Option<&Value>)
               -> reqwest::RequestBuilder {
        let local = Url::parse(&server.address).is_ok_and(|url| is_this_computer(&url));
        let http = if local { &self.inside } else { &self.outside };
        let request = http
            .request(method, format!("{}{path}", server.address))
            .header("X-API-Key", &server.key)
            .header("Accept-Language", &server.language.code);
        if let Some(body) = body { request.json(body) } else { request }
    }
}

fn failed(server: &Server, e: &reqwest::Error) -> Failure {
    let key = if e.is_timeout() {
        "app.error.timeout"
    } else if about_a_certificate(e) {
        "app.error.certificate"
    } else {
        "app.error.unreachable"
    };
    Failure::new(server.language, key, &[("address", &server.address)])
}

/// The server says it itself, in the right language. Whatever else answers is not our server.
fn refused(server: &Server, status: StatusCode, body: &[u8]) -> Failure {
    worded(&serde_json::from_slice(body).unwrap_or_default())
        .unwrap_or_else(|| something_else(server, status))
}

/// The error in an answer, if that is what it is.
pub fn worded(found: &Value) -> Option<Failure> {
    let text = |name: &str| found["error"][name].as_str().map(String::from);
    Some(Failure { code: text("code")?, message: text("message")?, detail: text("detail"),
                   request_id: text("request_id") })
}

fn something_else(server: &Server, status: StatusCode) -> Failure {
    Failure::new(server.language, "app.error.answer",
                 &[("address", &server.address), ("status", status.as_str())])
}

fn about_a_certificate(error: &reqwest::Error) -> bool {
    let mut next: Option<&dyn Error> = Some(error);
    while let Some(e) = next {
        if e.to_string().to_lowercase().contains("certificate") {
            return true;
        }
        next = e.source();
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::i18n::{LANGUAGES, language};

    fn server(code: &str) -> Server {
        Server { address: "https://desk.example.com".into(), key: "k".into(),
                 language: language(code) }
    }

    #[test]
    fn the_server_words_its_own_errors() {
        let body = br#"{"error": {"code": "key", "message": "Chiave non valida.",
                                  "request_id": "ab12"}}"#;
        assert_eq!(refused(&server("it"), StatusCode::UNAUTHORIZED, body), Failure {
            code: "key".into(), message: "Chiave non valida.".into(), detail: None,
            request_id: Some("ab12".into()) });
    }

    #[test]
    fn something_else_at_the_address_is_said() {
        for body in [&b"<html>Bad gateway</html>"[..], b"", b"{}", br#"{"error": "no"}"#, b"[1]"] {
            let found = refused(&server("en"), StatusCode::BAD_GATEWAY, body);
            assert_eq!(found.code, "app.error.answer");
            assert!(found.message.contains("desk.example.com") && found.message.contains("502"));
        }
    }

    #[test]
    fn every_error_of_the_app_is_complete_in_every_language() {
        let values = [("address", "ADDRESS"), ("status", "STATUS"), ("app", "APP"),
                      ("reason", "REASON"), ("field", "FIELD"), ("min", "MIN"), ("max", "MAX")];
        for (code, language) in &*LANGUAGES {
            let errors: Vec<_> =
                language.texts.keys().filter(|k| k.starts_with("app.error.")).collect();
            assert!(errors.len() >= 12);
            for key in errors {
                let failure = Failure::new(language, key, &values);
                let wanted = language.t(key).matches('{').count();
                let given = values.iter().filter(|(_, v)| failure.message.contains(v)).count();
                assert_eq!(given, wanted, "{code} {key}");
            }
        }
    }
}
