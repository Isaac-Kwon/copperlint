//! Keeps the app version equal to the package version and runs the Tauri build step.

use std::path::Path;

/// `version` of the `[project]` table of a pyproject.toml.
fn project_version(text: &str) -> Option<String> {
    let mut in_project = false;
    for line in text.lines().map(str::trim) {
        if line.starts_with('[') {
            in_project = line == "[project]";
        } else if in_project {
            if let Some((key, value)) = line.split_once('=') {
                if key.trim() == "version" {
                    return value.split('"').nth(1).map(str::to_owned);
                }
            }
        }
    }
    None
}

fn main() {
    println!("cargo:rerun-if-changed=../pyproject.toml");
    let text = std::fs::read_to_string("../pyproject.toml").expect("read ../pyproject.toml");
    let package = project_version(&text).expect("no [project] version in ../pyproject.toml");
    let app = std::env::var("CARGO_PKG_VERSION").expect("CARGO_PKG_VERSION");
    assert!(
        package == app,
        "desktop/Cargo.toml version {app} differs from pyproject.toml version {package}"
    );

    // The bundled background program is built separately. Without it the shell still compiles;
    // bundling an installer still requires it, because the bundler reads tauri.conf.json itself.
    let sidecar = "../packaging/sidecar/dist/copperlint";
    if Path::new(sidecar).is_dir() {
        println!("cargo:rerun-if-changed={sidecar}");
    } else if std::env::var_os("TAURI_CONFIG").is_none() {
        println!("cargo:warning={sidecar} is absent: building without the bundled program");
        std::env::set_var("TAURI_CONFIG", r#"{"bundle":{"resources":null}}"#);
    }
    tauri_build::build();
}
