//! The shared files: where they are, how they are read and written.
//! Readers ignore unknown keys; a wrong schema, wrong types or bad JSON mean "no file".

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::ffi::OsString;
use std::path::{Path, PathBuf};

pub const DESKTOP_SCHEMA: &str = "copperlint/desktop@0";
pub const HOST_SCHEMA: &str = "copperlint/daemon-host@0";
pub const SETTINGS_SCHEMA: &str = "copperlint/desktop-settings@0";
pub const DAEMON_SCHEMA: &str = "copperlint/daemon@0";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Paths {
    pub data_dir: PathBuf,
    pub run_dir: PathBuf,
}

impl Paths {
    pub fn from_env() -> Self {
        Self::from_lookup(|name| std::env::var_os(name))
    }

    /// An empty variable counts as unset.
    pub fn from_lookup(get: impl Fn(&str) -> Option<OsString>) -> Self {
        let var = |name: &str| get(name).filter(|v| !v.is_empty()).map(PathBuf::from);
        let home = var("USERPROFILE")
            .or_else(|| var("HOME"))
            .unwrap_or_default();
        let (data, run) = if cfg!(windows) {
            let local = var("LOCALAPPDATA").unwrap_or_else(|| home.join("AppData").join("Local"));
            let base = local.join("copperlint");
            (base.clone(), base.join("run"))
        } else {
            let data = var("XDG_DATA_HOME")
                .unwrap_or_else(|| home.join(".local").join("share"))
                .join("copperlint");
            let run = var("XDG_RUNTIME_DIR").map_or_else(
                || home.join(".cache").join("copperlint").join("run"),
                |d| d.join("copperlint"),
            );
            (data, run)
        };
        Self {
            data_dir: var("COPPERLINT_DATA_DIR").unwrap_or(data),
            run_dir: var("COPPERLINT_RUN_DIR").unwrap_or(run),
        }
    }

    pub fn desktop(&self) -> PathBuf {
        self.data_dir.join("desktop.json")
    }
    pub fn daemon_host(&self) -> PathBuf {
        self.data_dir.join("daemon-host.json")
    }
    pub fn settings(&self) -> PathBuf {
        self.data_dir.join("desktop-settings.json")
    }
    pub fn daemon(&self) -> PathBuf {
        self.run_dir.join("daemon.json")
    }
    pub fn log(&self) -> PathBuf {
        self.run_dir.join("desktop.log")
    }
}

fn read_schema(path: &Path, schema: &str) -> Option<Value> {
    let value: Value = serde_json::from_slice(&std::fs::read(path).ok()?).ok()?;
    (value.get("schema")?.as_str()? == schema).then_some(value)
}

/// UTF-8 JSON, two-space indent, trailing newline, temporary file then atomic replace.
/// The fields of the written structs are declared in alphabetical order.
fn write_json<T: Serialize>(path: &Path, doc: &T) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let mut text = serde_json::to_string_pretty(doc)?;
    text.push('\n');
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(format!(".{}.tmp", std::process::id()));
    std::fs::write(&tmp, text)?;
    std::fs::rename(&tmp, path)
}

/// The app's registration.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Registration {
    pub exe: String,
    pub schema: String,
    pub sidecar: String,
    #[serde(default)]
    pub updated_at: String,
    pub version: String,
}

/// A network or device path: `\\server\share`, `\\?\UNC\...`, `\\.\...`.
/// A verbatim drive path (`\\?\C:\...`) is local.
fn is_unc(path: &str) -> bool {
    let path = path.replace('/', "\\");
    let verbatim_drive = path
        .strip_prefix(r"\\?\")
        .is_some_and(|rest| rest.as_bytes().get(1) == Some(&b':'));
    path.starts_with(r"\\") && !verbatim_drive
}

fn is_program(path: &str, name: &str) -> bool {
    // Refused before the file system is asked, so that no network host is contacted.
    if is_unc(path) {
        return false;
    }
    let path = Path::new(path);
    path.is_absolute()
        && path.is_file()
        && path
            .file_name()
            .and_then(|n| n.to_str())
            .is_some_and(|n| n.eq_ignore_ascii_case(name))
}

impl Registration {
    pub fn new(exe: &Path, sidecar: &Path, version: &str) -> Self {
        Self {
            exe: exe.to_string_lossy().into_owned(),
            schema: DESKTOP_SCHEMA.to_owned(),
            sidecar: sidecar.to_string_lossy().into_owned(),
            updated_at: crate::log::timestamp(),
            version: version.to_owned(),
        }
    }

    pub fn is_valid(&self) -> bool {
        self.schema == DESKTOP_SCHEMA
            && !self.version.is_empty()
            && is_program(&self.exe, "copperlint-desktop.exe")
            && is_program(&self.sidecar, "copperlint.exe")
    }

    pub fn write(&self, paths: &Paths) -> std::io::Result<()> {
        write_json(&paths.desktop(), self)
    }
}

/// The registration, only when it is valid.
pub fn read_registration(paths: &Paths) -> Option<Registration> {
    let value = read_schema(&paths.desktop(), DESKTOP_SCHEMA)?;
    let doc: Registration = serde_json::from_value(value).ok()?;
    doc.is_valid().then_some(doc)
}

/// Which program runs the daemon, as chosen by the user.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum HostChoice {
    App,
    Plugin,
}

#[derive(Serialize)]
struct HostDoc<'a> {
    chosen_at: String,
    chosen_by: &'a str,
    host: HostChoice,
    schema: &'a str,
}

/// `None` is "unset", which also covers an invalid file or an unknown host.
pub fn read_host(paths: &Paths) -> Option<HostChoice> {
    let value = read_schema(&paths.daemon_host(), HOST_SCHEMA)?;
    serde_json::from_value(value.get("host")?.clone()).ok()
}

pub fn write_host(paths: &Paths, host: HostChoice) -> std::io::Result<()> {
    let doc = HostDoc {
        chosen_at: crate::log::timestamp(),
        chosen_by: "app",
        host,
        schema: HOST_SCHEMA,
    };
    write_json(&paths.daemon_host(), &doc)
}

/// The app's own settings.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Settings {
    pub pending_update: Option<String>,
    pub schema: String,
    pub update_check: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            pending_update: None,
            schema: SETTINGS_SCHEMA.to_owned(),
            update_check: true,
        }
    }
}

pub fn read_settings(paths: &Paths) -> Settings {
    read_schema(&paths.settings(), SETTINGS_SCHEMA)
        .and_then(|v| serde_json::from_value(v).ok())
        .unwrap_or_default()
}

pub fn write_settings(paths: &Paths, settings: &Settings) -> std::io::Result<()> {
    write_json(&paths.settings(), settings)
}

/// `daemon.json`. Older daemons write no `host` and no `exe`.
#[derive(Clone, PartialEq, Eq, Deserialize)]
pub struct DaemonInfo {
    pub instance_id: String,
    pub pid: u32,
    pub port: u16,
    pub token: String,
    pub version: String,
    #[serde(default = "unknown_host")]
    pub host: String,
    #[serde(default)]
    pub exe: String,
}

fn unknown_host() -> String {
    "unknown".to_owned()
}

/// Never prints the token.
impl std::fmt::Debug for DaemonInfo {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "DaemonInfo {{ port: {}, host: {:?}, version: {:?} }}",
            self.port, self.host, self.version
        )
    }
}

pub fn read_daemon(paths: &Paths) -> Option<DaemonInfo> {
    let value = read_schema(&paths.daemon(), DAEMON_SCHEMA)?;
    let info: DaemonInfo = serde_json::from_value(value).ok()?;
    // The token goes into a request header, so it must be a plain token.
    let token_ok = !info.token.is_empty() && info.token.bytes().all(|b| b.is_ascii_graphic());
    (info.port != 0 && token_ok).then_some(info)
}

/// The same program file, however the two paths are written.
pub fn same_file_path(a: &str, b: &Path) -> bool {
    let norm = |s: &str| {
        let s = s.strip_prefix(r"\\?\").unwrap_or(s).replace('/', "\\");
        if cfg!(windows) {
            s.to_lowercase()
        } else {
            s
        }
    };
    !a.is_empty() && norm(a) == norm(&b.to_string_lossy())
}

/// Temporary folders and the shared example documents, for tests.
#[cfg(test)]
pub mod testing {
    use std::path::PathBuf;

    pub fn temp_dir(tag: &str) -> PathBuf {
        use std::sync::atomic::{AtomicU32, Ordering};
        static N: AtomicU32 = AtomicU32::new(0);
        let dir = std::env::temp_dir().join(format!(
            "copperlint-desktop-test-{tag}-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    pub const DESKTOP: &str = r#"{
  "exe": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint-desktop.exe",
  "schema": "copperlint/desktop@0",
  "sidecar": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint\\copperlint.exe",
  "updated_at": "2026-12-13T10:00:00Z",
  "version": "0.2.0"
}"#;
    pub const HOST: &str = r#"{"chosen_at": "2026-12-13T10:00:00Z", "chosen_by": "app", "host": "app", "schema": "copperlint/daemon-host@0"}"#;
    pub const SETTINGS: &str = r#"{"pending_update": null, "schema": "copperlint/desktop-settings@0", "update_check": true}"#;
    pub const DAEMON: &str = r#"{"exe": "C:\\...\\copperlint\\copperlint.exe", "host": "app", "instance_id": "7f2a03657e662dc4", "pid": 16004,
 "port": 52311, "schema": "copperlint/daemon@0", "started_at": "2026-12-13T10:00:00Z", "token": "<secret>",
 "url": "http://127.0.0.1:52311", "version": "0.2.0"}"#;
    pub const STATUS: &str = r#"{"busy": false, "busy_sessions": [], "exe": "C:\\...\\copperlint.exe", "host": "app",
 "instance_id": "7f2a03657e662dc4", "live_sessions": 1, "mcp_chats": 0, "mcp_clients": 2,
 "open_in": "auto", "pid": 16004,
 "port": 52311, "sessions": [{"board": "demo", "connection": "connected", "mode": "live", "session": "s1"}],
 "setting_host": "app", "started_at": "2026-12-13T10:00:00Z", "this_kicad_session": "s1", "version": "0.2.0",
 "window_logins": 1}"#;
}

#[cfg(test)]
mod tests {
    use super::testing::*;
    use super::*;

    fn paths(tag: &str) -> Paths {
        let dir = temp_dir(tag);
        Paths {
            data_dir: dir.join("data"),
            run_dir: dir.join("run"),
        }
    }

    fn put(path: &Path, text: &str) {
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, text).unwrap();
    }

    #[test]
    fn locations_follow_the_variables() {
        let p = Paths::from_lookup(|n| match n {
            "LOCALAPPDATA" | "XDG_DATA_HOME" => Some("base".into()),
            "COPPERLINT_DATA_DIR" => Some("d".into()),
            "COPPERLINT_RUN_DIR" => Some(OsString::new()),
            _ => None,
        });
        assert_eq!(p.data_dir, PathBuf::from("d"));
        if cfg!(windows) {
            // The run folder does not follow the data folder, and an empty variable is unset.
            assert_eq!(p.run_dir, Path::new("base").join("copperlint").join("run"));
        }
    }

    #[test]
    fn registration_fixture_and_validity() {
        let fixture: Registration = serde_json::from_str(DESKTOP).unwrap();
        assert_eq!(fixture.version, "0.2.0");
        assert!(fixture.exe.ends_with("copperlint-desktop.exe"));

        let p = paths("reg");
        let dir = temp_dir("reg-bin");
        let exe = dir.join("Copperlint-Desktop.exe");
        let sidecar = dir.join("copperlint.exe");
        put(&exe, "");
        put(&sidecar, "");
        let good = Registration::new(&exe, &sidecar, "0.2.0");
        good.write(&p).unwrap();
        assert_eq!(read_registration(&p), Some(good.clone()));

        let text = |path: PathBuf| path.to_string_lossy().into_owned();
        let other = dir.join("other.exe");
        put(&other, "");
        let other = text(other);
        let gone_exe = text(dir.join("gone").join("copperlint-desktop.exe"));
        let gone_sidecar = text(dir.join("gone").join("copperlint.exe"));
        let broken = [
            Registration {
                schema: "copperlint/desktop@1".into(),
                ..good.clone()
            },
            Registration {
                version: String::new(),
                ..good.clone()
            },
            Registration {
                exe: "copperlint-desktop.exe".into(),
                ..good.clone()
            },
            Registration {
                sidecar: "copperlint.exe".into(),
                ..good.clone()
            },
            Registration {
                exe: gone_exe,
                ..good.clone()
            },
            Registration {
                sidecar: gone_sidecar,
                ..good.clone()
            },
            Registration {
                exe: other.clone(),
                ..good.clone()
            },
            Registration {
                sidecar: other,
                ..good.clone()
            },
        ];
        for doc in broken {
            doc.write(&p).unwrap();
            assert_eq!(read_registration(&p), None, "{doc:?}");
        }
        for bad in [
            "{",
            "[]",
            r#"{"schema":"copperlint/desktop@0","version":2}"#,
        ] {
            put(&p.desktop(), bad);
            assert_eq!(read_registration(&p), None);
        }
    }

    #[test]
    fn network_paths_are_refused() {
        for path in [
            r"\\server\share\copperlint.exe",
            "//server/share/copperlint.exe",
            r"\\?\UNC\server\share\copperlint.exe",
            r"\\.\pipe\copperlint.exe",
        ] {
            assert!(is_unc(path), "{path}");
        }
        assert!(!is_unc(r"C:\a\copperlint.exe"));
        assert!(!is_unc(r"\\?\C:\a\copperlint.exe"));
    }

    #[test]
    fn updated_at_is_optional() {
        let mut doc: Value = serde_json::from_str(DESKTOP).unwrap();
        doc.as_object_mut().unwrap().remove("updated_at");
        let doc: Registration = serde_json::from_value(doc).unwrap();
        assert!(doc.updated_at.is_empty());
    }

    #[test]
    fn host_choice() {
        let p = paths("host");
        assert_eq!(read_host(&p), None);
        put(&p.daemon_host(), HOST);
        assert_eq!(read_host(&p), Some(HostChoice::App));
        let with = |host: &str| HOST.replace(r#""host": "app""#, &format!(r#""host": "{host}""#));
        put(&p.daemon_host(), &with("plugin"));
        assert_eq!(read_host(&p), Some(HostChoice::Plugin));
        put(&p.daemon_host(), &with("cloud"));
        assert_eq!(read_host(&p), None);
        write_host(&p, HostChoice::Plugin).unwrap();
        assert_eq!(read_host(&p), Some(HostChoice::Plugin));
        let text = std::fs::read_to_string(p.daemon_host()).unwrap();
        assert!(text.starts_with("{\n  \"chosen_at\"") && text.ends_with("}\n"));
    }

    #[test]
    fn settings() {
        let p = paths("settings");
        assert_eq!(read_settings(&p), Settings::default());
        put(&p.settings(), SETTINGS);
        assert_eq!(read_settings(&p), Settings::default());
        let changed = Settings {
            pending_update: Some("0.3.0".into()),
            update_check: false,
            ..Settings::default()
        };
        write_settings(&p, &changed).unwrap();
        assert_eq!(read_settings(&p), changed);
    }

    #[test]
    fn daemon_file_with_and_without_the_new_keys() {
        let p = paths("daemon");
        put(&p.daemon(), DAEMON);
        let info = read_daemon(&p).unwrap();
        assert_eq!((info.port, info.host.as_str()), (52311, "app"));
        assert!(info.exe.ends_with("copperlint.exe"));
        assert!(!format!("{info:?}").contains("secret"));

        let mut old: Value = serde_json::from_str(DAEMON).unwrap();
        old.as_object_mut().unwrap().remove("host");
        old.as_object_mut().unwrap().remove("exe");
        put(&p.daemon(), &old.to_string());
        let info = read_daemon(&p).unwrap();
        assert_eq!((info.host.as_str(), info.exe.as_str()), ("unknown", ""));

        put(&p.daemon(), &DAEMON.replace("<secret>", "a\\r\\nX: y"));
        assert_eq!(read_daemon(&p), None);
    }

    #[test]
    fn program_paths_compare_loosely() {
        let ours = Path::new(r"C:\A\copperlint\copperlint.exe");
        assert!(same_file_path(r"\\?\C:\A\copperlint/copperlint.exe", ours));
        assert!(!same_file_path("", Path::new("")));
        assert!(!same_file_path(r"C:\B\copperlint.exe", ours));
    }

    /// No capability, no global API, no configured window: web content gets no command.
    #[test]
    fn web_content_gets_no_tauri_command() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let conf: Value =
            serde_json::from_slice(&std::fs::read(root.join("tauri.conf.json")).unwrap()).unwrap();
        assert_eq!(
            conf["app"]["security"]["capabilities"],
            serde_json::json!([])
        );
        assert_eq!(conf["app"]["withGlobalTauri"], serde_json::json!(false));
        assert_eq!(conf["app"]["windows"], serde_json::json!([]));
        assert!(!root.join("capabilities").exists());
    }
}
