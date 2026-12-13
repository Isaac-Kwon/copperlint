//! `desktop.log`: one line per event, redacted, rotated at 1 MiB with three files kept.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_BYTES: u64 = 1024 * 1024;
const KEPT: u32 = 3;

static TARGET: OnceLock<Mutex<PathBuf>> = OnceLock::new();

pub fn init(path: PathBuf) {
    let _ = TARGET.set(Mutex::new(path));
}

pub fn line(message: &str) {
    if let Some(target) = TARGET.get() {
        if let Ok(path) = target.lock() {
            let _ = append(&path, message, MAX_BYTES);
        }
    }
}

/// The line for an exit through the window system. `code` is `None` when the person closed the
/// last window, and the app's own code otherwise. The updater ends the process without one: its
/// line is `update: running the installer`.
pub fn exit_line(code: Option<i32>) -> String {
    match code {
        None => "exit: the last window was closed".to_owned(),
        Some(code) => format!("exit: requested by the app ({code})"),
    }
}

fn numbered(path: &Path, n: u32) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(format!(".{n}"));
    PathBuf::from(name)
}

fn append(path: &Path, message: &str, max: u64) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    if fs::metadata(path).is_ok_and(|m| m.len() >= max) {
        // desktop.log, desktop.log.1, desktop.log.2
        for n in (1..KEPT - 1).rev() {
            let _ = fs::rename(numbered(path, n), numbered(path, n + 1));
        }
        let _ = fs::rename(path, numbered(path, 1));
    }
    let mut file = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)?;
    writeln!(file, "{} {}", timestamp(), redact(message))
}

/// Current time as `YYYY-MM-DDTHH:MM:SSZ`.
pub fn timestamp() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    format_utc(secs)
}

fn format_utc(secs: u64) -> String {
    let (days, rest) = (secs / 86_400, secs % 86_400);
    // Civil date from a day count (Howard Hinnant's algorithm), for dates after 1970.
    let z = days + 719_468;
    let era = z / 146_097;
    let doe = z % 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + u64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        rest / 3600,
        rest % 3600 / 60,
        rest % 60
    )
}

/// Drop launch codes and bearer tokens, and cut every web address down to scheme and host.
pub fn redact(message: &str) -> String {
    let words: Vec<String> = message
        .split(['\r', '\n', ' '])
        .scan(false, |after_bearer, word| {
            let out = if *after_bearer {
                "<redacted>".to_owned()
            } else {
                redact_word(word)
            };
            *after_bearer = word.eq_ignore_ascii_case("bearer");
            Some(out)
        })
        .collect();
    words.join(" ")
}

fn redact_word(word: &str) -> String {
    let lower = word.to_ascii_lowercase();
    if let Some(start) = ["http://", "https://"]
        .iter()
        .filter_map(|s| lower.find(s))
        .min()
    {
        let scheme_end = start + lower[start..].find("//").unwrap_or(0) + 2;
        let rest = &word[scheme_end..];
        let authority = &rest[..rest.find(['/', '?', '#']).unwrap_or(rest.len())];
        let host = authority.rsplit('@').next().unwrap_or(authority);
        return format!("{}{host}", &word[..scheme_end]);
    }
    match lower.find("code=").or_else(|| lower.find("token=")) {
        Some(at) => {
            let value = at + lower[at..].find('=').unwrap_or(0) + 1;
            format!("{}<redacted>", &word[..value])
        }
        None => word.to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redaction() {
        let out = redact("open http://127.0.0.1:5/launch?code=SECRETSECRETSECRET done");
        assert_eq!(out, "open http://127.0.0.1:5 done");
        let out =
            redact("x (HTTPS://me:hunter2@example.com/pp?q=1) Bearer TOK123 code=abc&x\ntoken=zz9");
        for secret in ["hunter2", "TOK123", "abc", "q=1", "/pp", "zz9"] {
            assert!(!out.contains(secret), "{secret} in {out}");
        }
        assert!(out.contains("example.com") && !out.contains('\n'));
        assert_eq!(redact("shutdown: requested"), "shutdown: requested");
    }

    #[test]
    fn exits_say_who_asked() {
        assert_eq!(exit_line(None), "exit: the last window was closed");
        assert_eq!(exit_line(Some(0)), "exit: requested by the app (0)");
    }

    #[test]
    fn utc_format() {
        assert_eq!(format_utc(0), "1970-01-01T00:00:00Z");
        assert_eq!(format_utc(951_782_400), "2000-02-29T00:00:00Z");
        assert_eq!(format_utc(1_797_156_000), "2026-12-13T10:00:00Z");
    }

    #[test]
    fn rotation_keeps_three_files() {
        let dir = crate::files::testing::temp_dir("log");
        let path = dir.join("desktop.log");
        for i in 0..6 {
            append(&path, &format!("line {i}"), 1).unwrap();
        }
        assert!(fs::read_to_string(&path).unwrap().contains("line 5"));
        assert!(fs::read_to_string(numbered(&path, 2))
            .unwrap()
            .contains("line 3"));
        assert!(!numbered(&path, 3).exists());
    }
}
