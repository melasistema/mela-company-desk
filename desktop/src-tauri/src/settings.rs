//! What the app remembers: the address, the language, the look and the favourites. The key is in
//! the keychain of the system, and results are nowhere.

use std::{fs, io, net::IpAddr, path::Path};

use serde::{Deserialize, Serialize};
use url::{Host, Url};

const SERVICE: &str = "Mela Company Desk";
const ACCOUNT: &str = "api-key";

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(default)]
pub struct Settings {
    pub server: String,
    /// Empty: the one of the system.
    pub language: String,
    /// "light" or "dark". Empty: the one of the system.
    pub theme: String,
    /// Names of buttons.
    pub favourites: Vec<String>,
    /// Whether to notify of what is new to check.
    pub notifications: bool,
    /// Whether somebody was told that a closed window leaves the app in the tray.
    pub told_of_tray: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self { server: String::new(), language: String::new(), theme: String::new(),
               favourites: Vec::new(), notifications: true, told_of_tray: false }
    }
}

impl Settings {
    /// A file that is missing or cannot be read is a new start.
    pub fn load(path: &Path) -> Self {
        fs::read(path).ok().and_then(|text| serde_json::from_slice(&text).ok()).unwrap_or_default()
    }

    pub fn save(&self, path: &Path) -> io::Result<()> {
        if let Some(folder) = path.parent() {
            fs::create_dir_all(folder)?;
        }
        let new = path.with_extension("new");
        fs::write(&new, serde_json::to_vec_pretty(self)?)?;
        fs::rename(new, path)
    }
}

#[derive(Debug, PartialEq)]
pub enum Unusable {
    NotAnAddress,
    /// The key and the figures would cross a network readable.
    Insecure,
}

/// The address as it is kept, without a slash at the end. `http://` is only for this computer.
pub fn address(typed: &str) -> Result<String, Unusable> {
    let typed = typed.trim();
    if typed.is_empty() {
        return Err(Unusable::NotAnAddress);
    }
    let found = if typed.contains("://") {
        Url::parse(typed)
    } else {
        // As people type it. This computer is the only one that may do without TLS.
        Url::parse(&format!("http://{typed}")).and_then(|url| {
            if is_this_computer(&url) { Ok(url) } else { Url::parse(&format!("https://{typed}")) }
        })
    };
    let url = found.map_err(|_| Unusable::NotAnAddress)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(Unusable::NotAnAddress);
    }
    if url.scheme() == "http" && !is_this_computer(&url) {
        return Err(Unusable::Insecure);
    }
    Ok(url.as_str().trim_end_matches('/').to_string())
}

pub fn is_this_computer(url: &Url) -> bool {
    match url.host() {
        Some(Host::Domain(name)) => name == "localhost",
        Some(Host::Ipv4(ip)) => IpAddr::V4(ip).is_loopback(),
        Some(Host::Ipv6(ip)) => IpAddr::V6(ip).is_loopback(),
        None => false,
    }
}

/// Where the key is kept. The page never gets it.
pub trait Vault: Send + Sync {
    fn read(&self) -> Result<Option<String>, String>;
    fn write(&self, key: &str) -> Result<(), String>;
    fn erase(&self) -> Result<(), String>;
}

pub struct Keychain;

impl Keychain {
    fn entry() -> Result<keyring::Entry, String> {
        keyring::Entry::new(SERVICE, ACCOUNT).map_err(|e| e.to_string())
    }
}

impl Vault for Keychain {
    fn read(&self) -> Result<Option<String>, String> {
        match Self::entry()?.get_password() {
            Ok(key) => Ok(Some(key)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(e) => Err(e.to_string()),
        }
    }

    fn write(&self, key: &str) -> Result<(), String> {
        Self::entry()?.set_password(key).map_err(|e| e.to_string())
    }

    fn erase(&self) -> Result<(), String> {
        match Self::entry()?.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(e) => Err(e.to_string()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plain_http_is_only_for_this_computer() {
        for (typed, kept) in [
            ("localhost:8080", "http://localhost:8080"),
            (" http://localhost:8080/ ", "http://localhost:8080"),
            ("127.0.0.1:8080", "http://127.0.0.1:8080"),
            ("http://[::1]:8080", "http://[::1]:8080"),
            ("desk.example.com", "https://desk.example.com"),
            ("https://example.com/desk/", "https://example.com/desk"),
            ("192.168.1.5:8080", "https://192.168.1.5:8080"),
        ] {
            assert_eq!(address(typed).as_deref(), Ok(kept), "{typed}");
        }
        for typed in ["http://desk.example.com", "http://192.168.1.5:8080",
                      "http://localhost.example.com", "http://127.0.0.1.example.com"] {
            assert_eq!(address(typed), Err(Unusable::Insecure), "{typed}");
        }
    }

    #[test]
    fn what_is_not_an_address_is_refused() {
        for typed in ["", "  ", "http://", "ftp://example.com", "file:///etc/passwd",
                      "https://user:secret@example.com", "https://localhost@example.com",
                      "https://example.com/?a=1", "https://example.com/#a", "a b"] {
            assert_eq!(address(typed), Err(Unusable::NotAnAddress), "{typed}");
        }
    }

    #[test]
    fn settings_are_kept_and_hold_no_key() {
        let folder = std::env::temp_dir().join(format!("mela-desk-{}", std::process::id()));
        let path = folder.join("settings.json");
        assert_eq!(Settings::load(&path), Settings::default());
        let given = Settings {
            server: "https://desk.example.com".into(), language: "it".into(), theme: "dark".into(),
            favourites: vec!["all_customers".into()], notifications: false, told_of_tray: true };
        assert!(Settings::default().notifications);
        given.save(&path).unwrap();
        given.save(&path).unwrap();
        assert_eq!(Settings::load(&path), given);
        fs::write(&path, "{ not json").unwrap();
        assert_eq!(Settings::load(&path), Settings::default());
        fs::remove_dir_all(folder).unwrap();
    }
}
