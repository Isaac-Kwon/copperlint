//! The parts of updating that need no window.

use crate::client::Shutdown;
use crate::files::{self, DaemonInfo};
use std::path::Path;
use std::sync::{Mutex, PoisonError};

/// Whether closing the last window may end the app. Not while an update is being installed: that
/// would end it half way without a word. The app then runs without a window until the update flow
/// ends, and quits there unless the installer has taken over.
#[derive(Debug, Default)]
pub struct ExitHold {
    /// (an install is running, the last window was closed during it)
    state: Mutex<(bool, bool)>,
}

impl ExitHold {
    pub const fn new() -> Self {
        Self {
            state: Mutex::new((false, false)),
        }
    }

    fn with<T>(&self, f: impl FnOnce(&mut (bool, bool)) -> T) -> T {
        f(&mut self.state.lock().unwrap_or_else(PoisonError::into_inner))
    }

    pub fn begin(&self) {
        self.with(|s| *s = (true, false));
    }

    /// The last window was closed. `true`: keep the app running; the end of the flow quits it.
    pub fn window_closed(&self) -> bool {
        self.with(|s| {
            s.1 = s.0;
            s.0
        })
    }

    /// The install flow ended without the installer taking over. `true`: its window was closed
    /// meanwhile, so the app quits now.
    pub fn end(&self) -> bool {
        self.with(|s| std::mem::take(s).1)
    }
}

/// An update can only be verified with the owner's public key.
pub fn is_configured(pubkey: &str) -> bool {
    !pubkey.trim().is_empty()
}

/// What to do about updates once the window is up.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AtStart {
    /// Offer to install the update that was put off.
    PutOff,
    Check,
    Nothing,
}

/// `tried`: this run already went for the put-off update, before it started the daemon. A put-off
/// update is offered even with the check on start switched off: the user asked for it.
pub fn at_start(put_off: bool, tried: bool, check_on_start: bool) -> AtStart {
    if put_off && !tried {
        AtStart::PutOff
    } else if check_on_start {
        AtStart::Check
    } else {
        AtStart::Nothing
    }
}

/// The first 600 characters of the release notes.
pub fn short_notes(notes: &str) -> String {
    notes.chars().take(600).collect()
}

/// The running daemon is the one this app installed, so an update has to stop it first.
pub fn is_own_daemon(info: &DaemonInfo, sidecar: &Path) -> bool {
    info.host == "app" && files::same_file_path(&info.exe, sidecar)
}

/// The kind of an error from its debug form, without any address or message.
pub fn error_kind(debug: &str) -> String {
    debug
        .chars()
        .take_while(char::is_ascii_alphanumeric)
        .collect()
}

/// What the app's daemon reports about itself. No daemon of its own: all zero.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Status {
    pub busy: bool,
    pub live_sessions: u64,
    /// MCP sessions, the built-in chats included.
    pub mcp_clients: u64,
    pub mcp_chats: u64,
}

/// The answer of the bundled program's `mcp-connections`: the MCP processes of this install.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Connections {
    None,
    Found {
        pids: Vec<u32>,
        /// For a dialog: how many, and what started them.
        text: String,
    },
    /// The daemon is working on a board.
    Busy,
    Unknown,
}

impl Connections {
    /// The answer of `copperlint mcp-connections`: its exit code and the line `pids|description`.
    pub fn parse(code: Option<i32>, stdout: &str) -> Self {
        let line = stdout.lines().next().unwrap_or_default().trim();
        match code {
            Some(0) => Self::None,
            Some(10) => Self::found(line).unwrap_or(Self::Unknown),
            Some(11) => Self::Busy,
            _ => Self::Unknown,
        }
    }

    fn found(line: &str) -> Option<Self> {
        let (pids, text) = line.split_once('|')?;
        Some(Self::Found {
            pids: pids
                .split(',')
                .map(|p| p.parse().ok())
                .collect::<Option<_>>()?,
            text: text.to_owned(),
        })
    }
}

/// What has to happen before the installer may replace the program.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Release {
    /// Stop the daemon, if it runs, and install.
    Go,
    /// Ask the person to close the MCP processes named here; only these may then be ended.
    Ask { text: String, pids: Vec<u32> },
    /// A job or a live session.
    InUse,
    /// The chat in copperlint's window.
    Chat,
    /// An MCP client that the app cannot close.
    AiTool,
}

/// `status` is of the app's own daemon. `other_busy`: a daemon run by somebody else, which the
/// connections may be using, has a job or a transaction.
pub fn release(status: Status, other_busy: bool, connections: &Connections) -> Release {
    if status.busy || status.live_sessions > 0 || *connections == Connections::Busy {
        return Release::InUse;
    }
    if status.mcp_chats > 0 {
        return Release::Chat;
    }
    match connections {
        Connections::Found { .. } if other_busy => Release::InUse,
        // More sessions than processes here: something else is connected too.
        Connections::Found { pids, text } if status.mcp_clients <= pids.len() as u64 => {
            Release::Ask {
                text: text.clone(),
                pids: pids.clone(),
            }
        }
        Connections::Found { .. } => Release::AiTool,
        _ if status.mcp_clients > 0 => Release::AiTool,
        _ => Release::Go,
    }
}

/// One log line for the decision taken before an install: what the app saw and what it chose, so
/// that a log tells an install nobody was asked about from one the person approved. No process
/// names or ids.
pub fn release_line(
    sidecar: bool,
    own: bool,
    status: Status,
    other_busy: bool,
    connections: &Connections,
    decision: &Release,
) -> String {
    let connections = match connections {
        Connections::None => "none".to_owned(),
        Connections::Found { pids, .. } => format!("found-{}", pids.len()),
        Connections::Busy => "busy".to_owned(),
        Connections::Unknown => "unknown".to_owned(),
    };
    let decision = match decision {
        Release::Go => "go",
        Release::Ask { .. } => "ask",
        Release::InUse => "in-use",
        Release::Chat => "chat",
        Release::AiTool => "ai-tool",
    };
    let Status {
        busy,
        live_sessions,
        mcp_clients,
        mcp_chats,
    } = status;
    format!(
        "update: release sidecar={sidecar} own={own} busy={busy} live={live_sessions} \
         clients={mcp_clients} chats={mcp_chats} other-busy={other_busy} \
         connections={connections} -> {decision}"
    )
}

/// How far making the program free for the installer came.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Freed {
    Yes,
    /// The daemon did not stop. Nothing was closed.
    NotStopped(Shutdown),
    NotClosed,
}

/// The daemon stops first, only when idle; the approved connections are ended only after that.
/// One of them may have started the daemon again in between, so `stop` runs once more after `close`.
pub fn free_program(
    mut stop: impl FnMut() -> Shutdown,
    approved: Option<&[u32]>,
    close: impl FnOnce(&[u32]) -> bool,
) -> Freed {
    let first = stop();
    if first != Shutdown::Accepted {
        return Freed::NotStopped(first);
    }
    let Some(pids) = approved else {
        return Freed::Yes;
    };
    if !close(pids) {
        return Freed::NotClosed;
    }
    match stop() {
        Shutdown::Accepted => Freed::Yes,
        refused => Freed::NotStopped(refused),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn helpers() {
        assert!(!is_configured(""));
        assert!(is_configured("dW50cnVzdGVk"));
        assert_eq!(short_notes(&"é".repeat(700)).chars().count(), 600);
        assert_eq!(
            error_kind("Reqwest(Error { url: \"https://x\" })"),
            "Reqwest"
        );
        assert_eq!(error_kind("ReleaseNotFound"), "ReleaseNotFound");
    }

    #[test]
    fn a_put_off_update_is_offered_when_the_daemon_was_already_up() {
        for check_on_start in [false, true] {
            assert_eq!(at_start(true, false, check_on_start), AtStart::PutOff);
        }
        // Already gone for before the daemon started: not asked about a second time as put off.
        assert_eq!(at_start(true, true, true), AtStart::Check);
        assert_eq!(at_start(true, true, false), AtStart::Nothing);
        assert_eq!(at_start(false, false, true), AtStart::Check);
        assert_eq!(at_start(false, false, false), AtStart::Nothing);
    }

    #[test]
    fn connection_answers() {
        let text = "2 MCP connections (copperlint.exe mcp-stdio), started by claude.exe";
        let found = Connections::Found {
            pids: vec![812, 4020],
            text: text.to_owned(),
        };
        assert_eq!(
            Connections::parse(Some(10), &format!("812,4020|{text}\r\n")),
            found
        );
        assert_eq!(Connections::parse(Some(0), ""), Connections::None);
        assert_eq!(Connections::parse(Some(11), "busy"), Connections::Busy);
        for (code, out) in [
            (Some(2), "usage"),
            (Some(10), ""),
            (Some(10), "x|y"),
            (Some(10), "|y"),
            (Some(12), "1|y"),
            (None, ""),
        ] {
            assert_eq!(Connections::parse(code, out), Connections::Unknown);
        }
    }

    #[test]
    fn release_decisions() {
        let status = |busy, live_sessions, mcp_clients, mcp_chats| Status {
            busy,
            live_sessions,
            mcp_clients,
            mcp_chats,
        };
        let idle = Status::default();
        let found = Connections::Found {
            pids: vec![7],
            text: "1 MCP connection".to_owned(),
        };
        let ask = Release::Ask {
            text: "1 MCP connection".to_owned(),
            pids: vec![7],
        };
        let none = Connections::None;
        let cases = [
            (idle, false, &none, Release::Go),
            (idle, false, &Connections::Unknown, Release::Go),
            // No daemon, or a shim that has not said hello yet: still asked about.
            (idle, false, &found, ask.clone()),
            (status(false, 0, 1, 0), false, &found, ask),
            // A job or a live session is never closed.
            (status(true, 0, 1, 0), false, &found, Release::InUse),
            (status(false, 1, 1, 0), false, &found, Release::InUse),
            (idle, false, &Connections::Busy, Release::InUse),
            // Somebody else's daemon is working: it matters only if there is something to close.
            (idle, true, &found, Release::InUse),
            (idle, true, &none, Release::Go),
            // The chat is not an AI tool, and closing processes would not end it.
            (status(false, 0, 1, 1), false, &none, Release::Chat),
            (status(false, 0, 2, 1), false, &found, Release::Chat),
            // Somebody else is connected: nothing of ours is closed for nothing.
            (status(false, 0, 2, 0), false, &found, Release::AiTool),
            (status(false, 0, 1, 0), false, &none, Release::AiTool),
            (
                status(false, 0, 1, 0),
                false,
                &Connections::Unknown,
                Release::AiTool,
            ),
        ];
        for (status, other, connections, want) in cases {
            assert_eq!(
                release(status, other, connections),
                want,
                "{status:?} {other} {connections:?}"
            );
        }
    }

    #[test]
    fn a_closed_window_waits_for_the_install_flow_and_never_longer() {
        let hold = ExitHold::new();
        // No install: closing the last window ends the app.
        assert!(!hold.window_closed());
        assert!(!hold.end());
        // Closed while installing: kept, and the end of the flow quits.
        hold.begin();
        assert!(hold.window_closed());
        assert!(hold.end());
        // Once the flow has ended, nothing is held any more.
        assert!(!hold.window_closed());
        assert!(!hold.end());
        // An install with its window still open: the end of the flow does not quit.
        hold.begin();
        assert!(!hold.end());
        assert!(!hold.window_closed());
    }

    #[test]
    fn the_release_decision_is_logged_without_process_details() {
        let found = Connections::Found {
            pids: vec![812, 4020],
            text: "2 MCP connections (copperlint.exe mcp-stdio), started by claude.exe".to_owned(),
        };
        let ask = Release::Ask {
            text: String::new(),
            pids: vec![812, 4020],
        };
        let status = Status {
            mcp_clients: 1,
            ..Status::default()
        };
        let line = release_line(true, true, status, false, &found, &ask);
        assert_eq!(
            line,
            "update: release sidecar=true own=true busy=false live=0 clients=1 chats=0 \
             other-busy=false connections=found-2 -> ask"
        );
        for secret in ["812", "claude"] {
            assert!(!line.contains(secret), "{secret} in {line}");
        }
        // A build without a bundled program sees no connections and asks nobody.
        let none = Connections::None;
        let line = release_line(false, false, Status::default(), false, &none, &Release::Go);
        assert!(line.ends_with(
            "sidecar=false own=false busy=false live=0 clients=0 chats=0 \
                                other-busy=false connections=none -> go"
        ));
    }

    #[test]
    fn nothing_is_closed_unless_the_daemon_stopped() {
        for refused in [Shutdown::Busy(1), Shutdown::Failed] {
            let got = free_program(|| refused, Some(&[7]), |_| panic!("closed"));
            assert_eq!(got, Freed::NotStopped(refused));
        }
        let mut order = Vec::new();
        let log = std::cell::RefCell::new(&mut order);
        let stop = || {
            log.borrow_mut().push("stop".to_owned());
            Shutdown::Accepted
        };
        let got = free_program(stop, Some(&[7, 9]), |pids| {
            log.borrow_mut().push(format!("close {pids:?}"));
            true
        });
        assert_eq!(got, Freed::Yes);
        assert_eq!(order, ["stop", "close [7, 9]", "stop"]);
        let accepted = || Shutdown::Accepted;
        assert_eq!(
            free_program(accepted, None, |_| panic!("closed")),
            Freed::Yes
        );
        assert_eq!(
            free_program(accepted, Some(&[7]), |_| false),
            Freed::NotClosed
        );
        // Started again by a connection, and working by the time it is asked.
        let mut answers = [Shutdown::Accepted, Shutdown::Busy(1)].into_iter();
        assert_eq!(
            free_program(|| answers.next().unwrap(), Some(&[7]), |_| true),
            Freed::NotStopped(Shutdown::Busy(1))
        );
    }

    #[test]
    fn own_daemon() {
        let mut info: DaemonInfo = serde_json::from_str(files::testing::DAEMON).unwrap();
        let ours = Path::new(r"C:\...\copperlint\copperlint.exe");
        assert!(is_own_daemon(&info, ours));
        assert!(!is_own_daemon(&info, Path::new(r"D:\copperlint.exe")));
        info.host = "plugin".into();
        assert!(!is_own_daemon(&info, ours));
    }
}
