//! A small HTTP/1.1 client for the daemon on 127.0.0.1. One request per connection.

use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::{Duration, Instant};

pub const TIMEOUT: Duration = Duration::from_secs(5);
const MAX_RESPONSE: usize = 1024 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub struct Response {
    pub status: u16,
    pub body: Vec<u8>,
}

fn bad(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, what.to_owned())
}

/// `Some` once the header block and the announced body have arrived.
fn parse(raw: &[u8], closed: bool) -> io::Result<Option<Response>> {
    let Some(head_end) = raw.windows(4).position(|w| w == b"\r\n\r\n") else {
        return if closed {
            Err(bad("no response header"))
        } else {
            Ok(None)
        };
    };
    let head = std::str::from_utf8(&raw[..head_end]).map_err(|_| bad("header not text"))?;
    let mut lines = head.split("\r\n");
    let status = lines
        .next()
        .filter(|l| l.starts_with("HTTP/1."))
        .and_then(|l| l.split(' ').nth(1))
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| bad("bad status line"))?;
    let length = lines
        .filter_map(|l| l.split_once(':'))
        .find(|(name, _)| name.eq_ignore_ascii_case("content-length"))
        .map(|(_, v)| v.trim().parse::<usize>().map_err(|_| bad("bad length")))
        .transpose()?;
    let body = &raw[head_end + 4..];
    let complete = |body: &[u8]| {
        Ok(Some(Response {
            status,
            body: body.to_vec(),
        }))
    };
    match length {
        Some(n) if body.len() >= n => complete(&body[..n]),
        Some(_) if closed => Err(bad("short body")),
        None if closed => complete(body),
        _ => Ok(None),
    }
}

/// Send one request with the bearer token. `body` is JSON text.
pub fn request(
    port: u16,
    method: &str,
    path: &str,
    token: &str,
    body: Option<&str>,
    timeout: Duration,
) -> io::Result<Response> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, timeout)?;
    stream.set_write_timeout(Some(timeout))?;
    let mut head = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\n\
         Connection: close\r\n"
    );
    if let Some(body) = body {
        head.push_str(&format!(
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            body.len()
        ));
    }
    head.push_str("\r\n");
    head.push_str(body.unwrap_or_default());
    stream.write_all(head.as_bytes())?;

    let deadline = Instant::now() + timeout;
    let mut raw = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        stream.set_read_timeout(Some(left))?;
        let n = stream.read(&mut chunk)?;
        raw.extend_from_slice(&chunk[..n]);
        if raw.len() > MAX_RESPONSE {
            return Err(bad("response too large"));
        }
        if let Some(response) = parse(&raw, n == 0)? {
            return Ok(response);
        }
    }
}

/// A fake daemon for tests.
#[cfg(test)]
pub mod testing {
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::{Arc, Mutex};

    /// Answers each connection through `answer(request) -> (status, json)` and keeps the requests.
    pub fn serve(
        answer: impl Fn(&str) -> (u16, String) + Send + 'static,
    ) -> (u16, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = Arc::clone(&seen);
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else { break };
                let mut raw = Vec::new();
                let mut chunk = [0u8; 1024];
                let text = loop {
                    let n = stream.read(&mut chunk).unwrap_or(0);
                    raw.extend_from_slice(&chunk[..n]);
                    let text = String::from_utf8_lossy(&raw).into_owned();
                    if let Some((head, body)) = text.split_once("\r\n\r\n") {
                        let want: usize = head
                            .lines()
                            .find_map(|l| l.strip_prefix("Content-Length: "))
                            .map_or(0, |v| v.parse().unwrap());
                        if body.len() >= want {
                            break text;
                        }
                    }
                    if n == 0 {
                        break text;
                    }
                };
                let (status, body) = answer(&text);
                log.lock().unwrap().push(text);
                let _ = write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nContent-Length: {}\r\n\r\n{body}",
                    body.len()
                );
            }
        });
        (port, seen)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sends_the_expected_headers() {
        let (port, seen) = testing::serve(|_| (200, "{}".into()));
        let r = request(
            port,
            "POST",
            "/api/v1/window",
            "tok",
            Some("{\"a\":1}"),
            TIMEOUT,
        )
        .unwrap();
        assert_eq!((r.status, r.body.as_slice()), (200, b"{}".as_slice()));
        let text = seen.lock().unwrap()[0].clone();
        for part in [
            "POST /api/v1/window HTTP/1.1\r\n",
            &format!("Host: 127.0.0.1:{port}\r\n"),
            "Authorization: Bearer tok\r\n",
            "Connection: close\r\n",
            "Content-Length: 7\r\n",
            "\r\n\r\n{\"a\":1}",
        ] {
            assert!(text.contains(part), "{part:?}");
        }
        assert!(!text.contains("Origin"));
    }

    #[test]
    fn parsing() {
        let ok = b"HTTP/1.1 409 Conflict\r\ncontent-length: 2\r\n\r\nhiEXTRA";
        assert_eq!(parse(ok, false).unwrap().unwrap().body, b"hi");
        let unsized_body = parse(b"HTTP/1.0 200 OK\r\n\r\nall", true).unwrap().unwrap();
        assert_eq!(unsized_body.body, b"all");
        assert!(parse(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nx", true).is_err());
        assert!(parse(b"nonsense", true).is_err());
        assert!(parse(b"SSH-2.0\r\n\r\n", true).is_err());
    }
}
