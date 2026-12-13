//! The command line: nothing, `--open <launch link>` or `--after-switch`.

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Invocation {
    Start,
    Open(LaunchLink),
    AfterSwitch,
    /// Anything else. Nothing from it is used or logged.
    Ignored,
}

/// A launch link of exactly the accepted shape. `url` holds a one-time code: never log it.
#[derive(Clone, PartialEq, Eq)]
pub struct LaunchLink {
    pub url: String,
    pub port: u16,
}

impl std::fmt::Debug for LaunchLink {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "LaunchLink {{ port: {} }}", self.port)
    }
}

/// `^http://127\.0\.0\.1:([0-9]{1,5})/launch\?code=[A-Za-z0-9_-]{16,64}$` with a usable port.
pub fn parse_link(text: &str) -> Option<LaunchLink> {
    let rest = text.strip_prefix("http://127.0.0.1:")?;
    let (port_text, code) = rest.split_once("/launch?code=")?;
    if !(1..=5).contains(&port_text.len()) || !port_text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let port: u16 = port_text.parse().ok().filter(|p| *p != 0)?;
    let code_ok = (16..=64).contains(&code.len())
        && code
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
    code_ok.then(|| LaunchLink {
        url: text.to_owned(),
        port,
    })
}

/// Classify the arguments after the program name.
pub fn parse<S: AsRef<str>>(args: &[S]) -> Invocation {
    let args: Vec<&str> = args.iter().map(AsRef::as_ref).collect();
    match args.as_slice() {
        [] => Invocation::Start,
        ["--after-switch"] => Invocation::AfterSwitch,
        ["--open", url] => parse_link(url).map_or(Invocation::Ignored, Invocation::Open),
        _ => Invocation::Ignored,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LINK: &str = "http://127.0.0.1:52311/launch?code=abcDEF0123456789_-";

    #[test]
    fn accepted_forms() {
        assert_eq!(parse::<&str>(&[]), Invocation::Start);
        assert_eq!(parse(&["--after-switch"]), Invocation::AfterSwitch);
        match parse(&["--open", LINK]) {
            Invocation::Open(link) => {
                assert_eq!(link.port, 52311);
                assert_eq!(link.url, LINK);
                assert!(!format!("{link:?}").contains("abcDEF"));
            }
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn code_length_limits() {
        let at =
            |n: usize| parse_link(&format!("http://127.0.0.1:1/launch?code={}", "a".repeat(n)));
        assert!(at(15).is_none());
        assert!(at(16).is_some());
        assert!(at(64).is_some());
        assert!(at(65).is_none());
    }

    #[test]
    fn refused_links() {
        let code = "a".repeat(20);
        for url in [
            format!("http://localhost:52311/launch?code={code}"),
            format!("http://127.0.0.2:52311/launch?code={code}"),
            format!("https://127.0.0.1:52311/launch?code={code}"),
            format!("HTTP://127.0.0.1:52311/launch?code={code}"),
            format!("http://127.0.0.1:p@evil/launch?code={code}"),
            format!("http://127.0.0.1:52311@evil/launch?code={code}"),
            format!("http://127.0.0.1:0/launch?code={code}"),
            format!("http://127.0.0.1:65536/launch?code={code}"),
            format!("http://127.0.0.1:123456/launch?code={code}"),
            format!("http://127.0.0.1:+80/launch?code={code}"),
            format!("http://127.0.0.1:/launch?code={code}"),
            format!("http://127.0.0.1:52311/other?code={code}"),
            format!("http://127.0.0.1:52311/launch?code={code}&x=1"),
            format!("http://127.0.0.1:52311/launch?code={code}#f"),
            format!("http://127.0.0.1:52311/launch?code={code}\n"),
            "http://127.0.0.1:52311/launch?code=short".to_owned(),
        ] {
            assert!(parse_link(&url).is_none(), "{url}");
            assert_eq!(parse(&["--open", url.as_str()]), Invocation::Ignored);
        }
    }

    #[test]
    fn extra_and_unknown_arguments() {
        assert_eq!(parse(&["--open", LINK, "x"]), Invocation::Ignored);
        assert_eq!(parse(&["--open"]), Invocation::Ignored);
        assert_eq!(parse(&["--after-switch", "x"]), Invocation::Ignored);
        assert_eq!(parse(&[LINK]), Invocation::Ignored);
        assert_eq!(parse(&["--devtools"]), Invocation::Ignored);
    }
}
