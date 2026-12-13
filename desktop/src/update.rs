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
    fn own_daemon() {
        let mut info: DaemonInfo = serde_json::from_str(files::testing::DAEMON).unwrap();
        let ours = Path::new(r"C:\...\copperlint\copperlint.exe");
        assert!(is_own_daemon(&info, ours));
        assert!(!is_own_daemon(&info, Path::new(r"D:\copperlint.exe")));
        info.host = "plugin".into();
        assert!(!is_own_daemon(&info, ours));
    }
}
