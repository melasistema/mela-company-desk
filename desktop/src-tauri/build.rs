//! Puts every language file of the server into the app, so that there is one set of texts.

use std::{collections::BTreeMap, env, fs, path::Path};

use serde::{Deserialize, Serialize};

const REFERENCE: &str = "en";

/// The parts of a language file that the app uses.
#[derive(Deserialize, Serialize)]
struct Language {
    name: String,
    numbers: BTreeMap<String, String>,
    nouns: BTreeMap<String, Vec<String>>,
    columns: BTreeMap<String, String>,
    texts: BTreeMap<String, String>,
}

fn main() {
    let folder = Path::new("../../src/mela_company_desk/i18n");
    println!("cargo:rerun-if-changed={}", folder.display());
    let mut found = BTreeMap::new();
    for entry in fs::read_dir(folder).expect("the language files of the server") {
        let path = entry.unwrap().path();
        if path.extension().is_some_and(|e| e == "yaml") {
            println!("cargo:rerun-if-changed={}", path.display());
            let text = fs::read_to_string(&path).unwrap();
            let language: Language = serde_yaml_ng::from_str(&text)
                .unwrap_or_else(|e| panic!("{}: {e}", path.display()));
            found.insert(path.file_stem().unwrap().to_str().unwrap().to_string(), language);
        }
    }
    let reference = found.get(REFERENCE).expect("en.yaml");
    for (code, language) in &found {
        for key in reference.texts.keys() {
            assert!(language.texts.contains_key(key), "{code}.yaml: texts: {key} is missing");
        }
    }
    let out = Path::new(&env::var("OUT_DIR").unwrap()).join("languages.json");
    fs::write(out, serde_json::to_vec(&found).unwrap()).unwrap();
    tauri_build::build();
}
