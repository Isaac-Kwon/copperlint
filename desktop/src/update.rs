//! The parts of updating that need no window.

use crate::files::{self, DaemonInfo};
use std::path::Path;

/// An update can only be verified with the owner's public key.
pub fn is_configured(pubkey: &str) -> bool {
    !pubkey.trim().is_empty()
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
        count: u64,
        /// For a dialog: how many, and what started them.
        text: String,
    },
    /// The daemon is working on a board.
    Busy,
    Unknown,
}

impl Connections {
    /// The exit codes of `copperlint mcp-connections`.
    pub fn parse(code: Option<i32>, stdout: &str) -> Self {
        let line = stdout.lines().next().unwrap_or_default().trim();
        let count = line.split(' ').next().and_then(|n| n.parse().ok());
        match (code, count) {
            (Some(0), _) => Self::None,
            (Some(10), Some(count)) => Self::Found {
                count,
                text: line.to_owned(),
            },
            (Some(11), _) => Self::Busy,
            _ => Self::Unknown,
        }
    }
}

/// What has to happen before the installer may replace the program.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Release {
    /// Stop the daemon, if it runs, and install.
    Go,
    /// Ask the person to close the MCP processes named here.
    Ask(String),
    /// A job or a live session.
    InUse,
    /// The chat in copperlint's window.
    Chat,
    /// An MCP client that the app cannot close.
    AiTool,
}

pub fn release(status: Status, connections: &Connections) -> Release {
    if status.busy || status.live_sessions > 0 || *connections == Connections::Busy {
        return Release::InUse;
    }
    if status.mcp_chats > 0 {
        return Release::Chat;
    }
    match connections {
        // More sessions than processes here: something else is connected too.
        Connections::Found { count, text } if status.mcp_clients <= *count => {
            Release::Ask(text.clone())
        }
        Connections::Found { .. } => Release::AiTool,
        _ if status.mcp_clients > 0 => Release::AiTool,
        _ => Release::Go,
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
    fn connection_answers() {
        let line = "2 MCP connections (copperlint.exe mcp-stdio), started by claude.exe";
        let found = Connections::Found {
            count: 2,
            text: line.to_owned(),
        };
        assert_eq!(Connections::parse(Some(10), &format!("{line}\r\n")), found);
        assert_eq!(Connections::parse(Some(0), ""), Connections::None);
        assert_eq!(Connections::parse(Some(11), "busy"), Connections::Busy);
        for (code, out) in [
            (Some(2), "usage"),
            (Some(10), ""),
            (Some(12), line),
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
            count: 1,
            text: "1 MCP connection".to_owned(),
        };
        let ask = Release::Ask("1 MCP connection".to_owned());
        let none = Connections::None;
        let cases = [
            (idle, &none, Release::Go),
            (idle, &Connections::Unknown, Release::Go),
            // No daemon, or a shim that has not said hello yet: still asked about.
            (idle, &found, ask.clone()),
            (status(false, 0, 1, 0), &found, ask),
            // A job or a live session is never closed.
            (status(true, 0, 1, 0), &found, Release::InUse),
            (status(false, 1, 1, 0), &found, Release::InUse),
            (idle, &Connections::Busy, Release::InUse),
            // The chat is not an AI tool, and closing processes would not end it.
            (status(false, 0, 1, 1), &none, Release::Chat),
            (status(false, 0, 2, 1), &found, Release::Chat),
            // Somebody else is connected: nothing of ours is closed for nothing.
            (status(false, 0, 2, 0), &found, Release::AiTool),
            (status(false, 0, 1, 0), &none, Release::AiTool),
            (
                status(false, 0, 1, 0),
                &Connections::Unknown,
                Release::AiTool,
            ),
        ];
        for (status, connections, want) in cases {
            assert_eq!(
                release(status, connections),
                want,
                "{status:?} {connections:?}"
            );
        }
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
