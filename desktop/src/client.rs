//! The daemon calls the shell makes, and starting the bundled daemon.

use crate::files::{self, DaemonInfo, Paths};
use crate::i18n::{self, Lang};
use crate::loopback::{self, Response, TIMEOUT};
use crate::update::{Connections, Status};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{Command, Output, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

fn call(info: &DaemonInfo, method: &str, path: &str, body: Option<&Value>) -> Option<Response> {
    let body = body.map(Value::to_string);
    let body = body.as_deref();
    loopback::request(info.port, method, path, &info.token, body, TIMEOUT).ok()
}

fn json_of(response: &Response) -> Value {
    serde_json::from_slice(&response.body).unwrap_or(Value::Null)
}

/// The daemon answers a health check with the instance id of `daemon.json`.
pub fn is_healthy(info: &DaemonInfo) -> bool {
    call(info, "GET", "/api/v1/health", None).is_some_and(|r| {
        r.status == 200 && json_of(&r)["instance_id"].as_str() == Some(&info.instance_id)
    })
}

pub fn healthy_daemon(paths: &Paths) -> Option<DaemonInfo> {
    files::read_daemon(paths).filter(is_healthy)
}

/// Poll until `done` or the time is up.
fn wait_until(limit: Duration, mut done: impl FnMut() -> bool) -> bool {
    let end = Instant::now() + limit;
    loop {
        if done() {
            return true;
        }
        if Instant::now() >= end {
            return false;
        }
        std::thread::sleep(Duration::from_millis(250));
    }
}

/// Wait until the daemon of `instance_id` no longer answers.
pub fn wait_gone(paths: &Paths, instance_id: &str, limit: Duration) -> bool {
    wait_until(limit, || {
        healthy_daemon(paths).is_none_or(|d| d.instance_id != instance_id)
    })
}

/// Where the daemon opened the window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Opened {
    App,
    /// Also the answer of an older daemon, which does not say where.
    Browser,
    /// The link was printed on the daemon's console.
    Console,
}

pub fn ask_window(info: &DaemonInfo, open_in: &str) -> Option<Opened> {
    let body = json!({ "open_in": open_in });
    let response = call(info, "POST", "/api/v1/window", Some(&body))?;
    if response.status != 200 {
        return None;
    }
    let doc = json_of(&response);
    Some(match (doc["opened"].as_bool()?, doc["in"].as_str()) {
        (false, _) => Opened::Console,
        (true, Some("app")) => Opened::App,
        (true, _) => Opened::Browser,
    })
}

/// Whether the daemon can refuse to stop while it is working.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CanRefuse {
    Yes,
    /// No status route: an older daemon. It may only be stopped after the user confirms.
    No,
    Unknown,
}

pub fn can_refuse(info: &DaemonInfo) -> CanRefuse {
    match call(info, "GET", "/api/v1/status", None).map(|r| r.status) {
        Some(200) => CanRefuse::Yes,
        Some(404) => CanRefuse::No,
        _ => CanRefuse::Unknown,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shutdown {
    Accepted,
    /// Refused with `daemon_busy`; the number of working board sessions.
    Busy(usize),
    Failed,
}

pub fn shutdown(info: &DaemonInfo, body: &Value) -> Shutdown {
    let Some(response) = call(info, "POST", "/api/v1/shutdown", Some(body)) else {
        return Shutdown::Failed;
    };
    let doc = json_of(&response);
    match response.status {
        200 => Shutdown::Accepted,
        409 if doc["error"]["code"] == "daemon_busy" => {
            let sessions = doc["error"]["details"]["busy_sessions"].as_array();
            Shutdown::Busy(sessions.map_or(0, Vec::len))
        }
        _ => Shutdown::Failed,
    }
}

/// What the daemon is doing. One that does not answer counts as idle: it is asked again to stop.
pub fn status(info: &DaemonInfo) -> Status {
    let doc = call(info, "GET", "/api/v1/status", None)
        .filter(|r| r.status == 200)
        .map_or(Value::Null, |r| json_of(&r));
    let count = |key: &str| doc[key].as_u64().unwrap_or(0);
    Status {
        busy: doc["busy"].as_bool().unwrap_or(false),
        live_sessions: count("live_sessions"),
        mcp_clients: count("mcp_clients"),
        mcp_chats: count("mcp_chats"),
    }
}

/// Stop the daemon for an update, only when it is idle and has no live session.
pub fn stop_for_update(info: &DaemonInfo) -> Shutdown {
    shutdown(info, &json!({ "if_idle": true, "if_no_live": true }))
}

fn run_connections(sidecar: &Path, extra: &[&str]) -> std::io::Result<Output> {
    let mut command = Command::new(sidecar);
    command
        .arg("mcp-connections")
        .args(extra)
        .stdin(Stdio::null());
    no_window(&mut command);
    command.output()
}

fn no_window(_command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        _command.creation_flags(CREATE_NO_WINDOW);
    }
}

/// The MCP processes of this install; nothing is changed.
pub fn mcp_connections(sidecar: &Path) -> Connections {
    run_connections(sidecar, &[]).map_or(Connections::Unknown, |out| {
        Connections::parse(out.status.code(), &String::from_utf8_lossy(&out.stdout))
    })
}

/// End those with these process ids and no others. `true` when none of them is left.
pub fn close_mcp_connections(sidecar: &Path, pids: &[u32]) -> bool {
    let pids: Vec<String> = pids.iter().map(u32::to_string).collect();
    run_connections(sidecar, &["--close", &pids.join(",")]).is_ok_and(|out| out.status.success())
}

/// Start the bundled daemon and wait (30 s at most) until it answers.
/// The error text is for a dialog; it is not logged.
pub fn start_sidecar(paths: &Paths, sidecar: &Path, lang: Lang) -> Result<DaemonInfo, String> {
    let mut command = Command::new(sidecar);
    command
        .args(["serve", "--detach", "--hosted-by", "app"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    no_window(&mut command);
    let mut child = command
        .spawn()
        .map_err(|e| i18n::program_run_failed(lang, &e.kind().to_string()))?;

    // Read on threads: a pipe can stay open in the daemon that the command leaves behind.
    let (error_tx, error_rx) = mpsc::channel();
    if let Some(out) = child.stdout.take() {
        std::thread::spawn(move || {
            let mut line = String::new();
            let _ = BufReader::new(out).read_line(&mut line);
        });
    }
    if let Some(err) = child.stderr.take() {
        std::thread::spawn(move || {
            let lines = BufReader::new(err.take(4096)).lines();
            for line in lines.map_while(Result::ok) {
                let _ = error_tx.send(line);
            }
        });
    }

    let mut found = None;
    let mut failed = false;
    wait_until(Duration::from_secs(30), || {
        found = healthy_daemon(paths);
        let status = child.try_wait().ok().flatten();
        failed = status.is_some_and(|s| !s.success());
        found.is_some() || failed
    });
    found.ok_or_else(|| {
        let next = || error_rx.recv_timeout(Duration::from_millis(200)).ok();
        let detail: Vec<String> = std::iter::from_fn(next).take(5).collect();
        let head = if failed {
            i18n::program_not_started(lang)
        } else {
            i18n::program_no_answer(lang)
        };
        format!("{head}\n{}", detail.join("\n"))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::loopback::testing::serve;

    fn info(port: u16) -> DaemonInfo {
        let mut doc: Value = serde_json::from_str(files::testing::DAEMON).unwrap();
        doc["port"] = port.into();
        doc["token"] = "tok".into();
        serde_json::from_value(doc).unwrap()
    }

    fn fake(status: u16, body: &str) -> DaemonInfo {
        let body = body.to_owned();
        info(serve(move |_| (status, body.clone())).0)
    }

    #[test]
    fn health_needs_the_same_instance() {
        let ours = r#"{"instance_id":"7f2a03657e662dc4","host":"app"}"#;
        assert!(is_healthy(&fake(200, ours)));
        assert!(!is_healthy(&fake(200, r#"{"instance_id":"other"}"#)));
        assert!(!is_healthy(&fake(401, ours)));
    }

    #[test]
    fn window_answers() {
        let ask = |body| ask_window(&fake(200, body), "app");
        let cases = [
            (r#"{"opened":true,"in":"app"}"#, Opened::App),
            (r#"{"opened":true,"in":"browser"}"#, Opened::Browser),
            (r#"{"opened":true}"#, Opened::Browser),
            (r#"{"opened":false,"printed":"x"}"#, Opened::Console),
        ];
        for (body, want) in cases {
            assert_eq!(ask(body), Some(want), "{body}");
        }
        assert_eq!(ask_window(&fake(429, "{}"), "app"), None);
    }

    #[test]
    fn status_route_tells_old_daemons_apart() {
        let new = fake(200, files::testing::STATUS);
        assert_eq!(can_refuse(&new), CanRefuse::Yes);
        assert_eq!(can_refuse(&fake(404, "{}")), CanRefuse::No);
        assert_eq!(can_refuse(&fake(500, "{}")), CanRefuse::Unknown);
    }

    #[test]
    fn shutdown_answers() {
        let (port, seen) = serve(|_| (200, r#"{"ok":true}"#.into()));
        let body = json!({ "if_idle": true });
        assert_eq!(shutdown(&info(port), &body), Shutdown::Accepted);
        assert!(seen.lock().unwrap()[0].ends_with(r#"{"if_idle":true}"#));
        let busy = r#"{"error":{"code":"daemon_busy","details":{"busy_sessions":["s1","s2"]}}}"#;
        assert_eq!(shutdown(&fake(409, busy), &body), Shutdown::Busy(2));
        assert_eq!(shutdown(&fake(409, "{}"), &body), Shutdown::Failed);
    }

    #[test]
    fn an_update_reads_the_status_and_stops_only_an_idle_daemon() {
        let got = status(&fake(200, files::testing::STATUS));
        assert_eq!((got.live_sessions, got.mcp_clients), (1, 2));
        assert_eq!(status(&fake(500, "{}")), Status::default());

        let (port, seen) = serve(|_| (200, r#"{"ok":true}"#.into()));
        assert_eq!(stop_for_update(&info(port)), Shutdown::Accepted);
        let last = seen.lock().unwrap().last().cloned().unwrap();
        assert!(last.contains("/api/v1/shutdown"));
        assert!(last.ends_with(r#"{"if_idle":true,"if_no_live":true}"#));
    }

    #[test]
    fn missing_sidecar_is_an_error() {
        let dir = files::testing::temp_dir("sidecar");
        let paths = Paths {
            data_dir: dir.clone(),
            run_dir: dir.clone(),
        };
        assert!(start_sidecar(&paths, &dir.join("copperlint.exe"), Lang::En).is_err());
    }
}
