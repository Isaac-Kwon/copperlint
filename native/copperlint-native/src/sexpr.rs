//! S-expression parser with the same result as `copperlint.io.kicad_file.sexpr.parse`.
//!
//! The Python version tokenises with a regular expression. Whitespace there is `str.isspace()`, a token is
//! `(`, `)`, a quoted string (`\x` escapes, any character after a backslash) or a run of characters that
//! are not whitespace, `(`, `)` or `"`. Every malformed input (the Python code raises `SExprError` with a
//! character offset) is declined here with `None`, and the caller runs the Python parser, so the error and
//! its message come from one place.

use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
use std::collections::HashMap;

/// `str.isspace()` for the character starting at `s[i..]`; returns the width in bytes when it is whitespace.
fn space_width(s: &str, i: usize) -> Option<usize> {
    let b = s.as_bytes()[i];
    if b < 0x80 {
        return matches!(b, 0x09..=0x0d | 0x1c..=0x20).then_some(1);
    }
    let c = s[i..].chars().next()?;
    let w = c.len_utf8();
    matches!(
        c as u32,
        0x85 | 0xa0 | 0x1680 | 0x2000..=0x200a | 0x2028 | 0x2029 | 0x202f | 0x205f | 0x3000
    )
    .then_some(w)
}

fn char_width(b: u8) -> usize {
    match b {
        0..=0x7f => 1,
        0xc0..=0xdf => 2,
        0xe0..=0xef => 3,
        _ => 4,
    }
}

fn unescape(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut it = raw.chars();
    while let Some(c) = it.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match it.next() {
            Some('n') => out.push('\n'),
            Some('t') => out.push('\t'),
            Some('r') => out.push('\r'),
            Some('\\') => out.push('\\'),
            Some('"') => out.push('"'),
            Some(o) => {
                out.push('\\');
                out.push(o);
            }
            None => out.push('\\'),
        }
    }
    out
}

const CACHE_MAX_LEN: usize = 32;
const CACHE_MAX_ENTRIES: usize = 1 << 17;

/// Returns the parsed tree, or `None` when the text is not one well-formed expression.
pub fn parse<'py>(py: Python<'py>, text: &str, qstr: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyList>>> {
    let bytes = text.as_bytes();
    let n = bytes.len();
    let mut stack: Vec<Bound<'py, PyList>> = Vec::new();
    let mut root: Option<Bound<'py, PyList>> = None;
    let mut cache: HashMap<&str, Bound<'py, PyString>> = HashMap::new();
    let mut qcache: HashMap<&str, Bound<'py, PyAny>> = HashMap::new();
    let mut i = 0;
    while i < n {
        if let Some(w) = space_width(text, i) {
            i += w;
            continue;
        }
        match bytes[i] {
            b'(' => {
                let new = PyList::empty(py);
                if let Some(top) = stack.last() {
                    top.append(&new)?;
                } else if root.is_some() {
                    return Ok(None);
                }
                stack.push(new);
                i += 1;
            }
            b')' => {
                let Some(done) = stack.pop() else { return Ok(None) };
                if stack.is_empty() {
                    root = Some(done);
                }
                i += 1;
            }
            b'"' => {
                let Some(top) = stack.last() else { return Ok(None) };
                let start = i + 1;
                let mut j = start;
                let mut escaped = false;
                let end = loop {
                    if j >= n {
                        return Ok(None);
                    }
                    match bytes[j] {
                        b'"' => break j,
                        b'\\' => {
                            escaped = true;
                            j += 1;
                            if j >= n {
                                return Ok(None);
                            }
                            j += char_width(bytes[j]);
                        }
                        _ => j += 1,
                    }
                };
                let raw = &text[start..end];
                if escaped {
                    top.append(qstr.call1((unescape(raw),))?)?;
                } else if let Some(q) = qcache.get(raw) {
                    top.append(q)?;
                } else {
                    let q = qstr.call1((raw,))?;
                    top.append(&q)?;
                    if raw.len() <= CACHE_MAX_LEN && qcache.len() < CACHE_MAX_ENTRIES {
                        qcache.insert(raw, q);
                    }
                }
                i = end + 1;
            }
            _ => {
                let Some(top) = stack.last() else { return Ok(None) };
                let start = i;
                while i < n {
                    let b = bytes[i];
                    if matches!(b, b'(' | b')' | b'"') || space_width(text, i).is_some() {
                        break;
                    }
                    i += char_width(b);
                }
                let tok = &text[start..i];
                if tok.len() <= CACHE_MAX_LEN {
                    if let Some(s) = cache.get(tok) {
                        top.append(s)?;
                    } else {
                        let s = PyString::new(py, tok);
                        top.append(&s)?;
                        if cache.len() < CACHE_MAX_ENTRIES {
                            cache.insert(tok, s);
                        }
                    }
                } else {
                    top.append(PyString::new(py, tok))?;
                }
            }
        }
    }
    if !stack.is_empty() {
        return Ok(None);
    }
    Ok(root)
}
