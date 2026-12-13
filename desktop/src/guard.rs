//! Where an app window may go.

use std::time::{Duration, Instant};
use url::{Host, Url};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// The daemon's own origin or the shell's splash pages.
    Allow,
    /// Another web address: hand it to the system browser, never load it here.
    External,
    Deny,
}

/// The exact origin `http://127.0.0.1:<daemon_port>`, without user information.
pub fn is_daemon_origin(url: &Url, daemon_port: u16) -> bool {
    daemon_port != 0
        && url.scheme() == "http"
        && url.host() == Some(Host::Ipv4(std::net::Ipv4Addr::LOCALHOST))
        && url.port_or_known_default() == Some(daemon_port)
        && url.username().is_empty()
        && url.password().is_none()
}

fn is_splash(url: &Url) -> bool {
    let plain = url.username().is_empty() && url.password().is_none() && url.port().is_none();
    let origin = matches!(
        (url.scheme(), url.host_str()),
        ("http", Some("tauri.localhost")) | ("tauri", Some("localhost"))
    );
    plain && origin
}

/// `daemon_port` 0 means that no daemon is known.
pub fn classify(url: &Url, daemon_port: u16) -> Verdict {
    if is_daemon_origin(url, daemon_port) || is_splash(url) {
        Verdict::Allow
    } else if matches!(url.scheme(), "http" | "https") {
        Verdict::External
    } else {
        Verdict::Deny
    }
}

/// At most one hand-off to the system browser per two seconds.
#[derive(Debug, Default)]
pub struct ExternalLimit {
    last: Option<Instant>,
}

impl ExternalLimit {
    pub const GAP: Duration = Duration::from_secs(2);

    pub fn take(&mut self, now: Instant) -> bool {
        if self.last.is_some_and(|t| now.duration_since(t) < Self::GAP) {
            return false;
        }
        self.last = Some(now);
        true
    }
}

/// What may be logged about an external address: scheme and host only.
pub fn log_origin(url: &Url) -> String {
    format!("{}://{}", url.scheme(), url.host_str().unwrap_or("-"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(url: &str) -> Verdict {
        classify(&Url::parse(url).unwrap(), 52311)
    }

    #[test]
    fn allowed() {
        for url in [
            "http://127.0.0.1:52311/",
            "http://127.0.0.1:52311/launch?code=x",
            "HTTP://127.0.0.1:52311/a#b",
            "http://tauri.localhost/index.html",
            "http://TAURI.LOCALHOST/stopped.html",
            "tauri://localhost/index.html",
        ] {
            assert_eq!(at(url), Verdict::Allow, "{url}");
        }
    }

    #[test]
    fn external() {
        for url in [
            "http://localhost:52311/",
            "http://LOCALHOST:52311/",
            "http://127.0.0.1:52312/",
            "http://127.0.0.1/",
            "https://127.0.0.1:52311/",
            "http://[::1]:52311/",
            "http://127.0.0.1:p@evil/",
            "http://127.0.0.1:52311@evil/",
            "http://user@127.0.0.1:52311/",
            "http://user:pw@127.0.0.1:52311/",
            "http://127.0.0.1.evil.example:52311/",
            "http://tauri.localhost:52312/",
            "https://tauri.localhost/",
            "https://example.com/datasheet.pdf",
        ] {
            assert_eq!(at(url), Verdict::External, "{url}");
        }
    }

    #[test]
    fn denied() {
        for url in [
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,x",
            "blob:http://127.0.0.1:52311/uuid",
            "about:blank",
            "ftp://127.0.0.1:52311/",
            "ms-settings:display",
            "tauri://evil/",
            "ws://127.0.0.1:52311/",
        ] {
            assert_eq!(at(url), Verdict::Deny, "{url}");
        }
    }

    #[test]
    fn no_daemon_allows_only_the_splash() {
        let url = Url::parse("http://127.0.0.1:52311/").unwrap();
        assert_eq!(classify(&url, 0), Verdict::External);
        let zero = Url::parse("http://127.0.0.1:0/").unwrap();
        assert_eq!(classify(&zero, 0), Verdict::External);
    }

    #[test]
    fn external_rate() {
        let mut limit = ExternalLimit::default();
        let t = Instant::now();
        assert!(limit.take(t));
        assert!(!limit.take(t + Duration::from_millis(1999)));
        assert!(limit.take(t + Duration::from_secs(2)));
    }

    #[test]
    fn logged_origin_has_no_path_or_query() {
        let url = Url::parse("https://u:p@example.com:8443/a/b?code=secret").unwrap();
        assert_eq!(log_origin(&url), "https://example.com");
    }
}
