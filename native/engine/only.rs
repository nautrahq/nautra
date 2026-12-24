// SPDX-License-Identifier: Apache-2.0
//! class: J — judgment, moving to Almide at step 6b of ADR-0006.
//! What a run's requests to a host may be (`--only`, ADR-0011): the methods,
//! the path and how many. A host with such a rule gets no other HTTP request.
//!
//! A path is compared as it is written, so one that a server could read as
//! another path is refused rather than interpreted.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use serde_json::Value;

/// How many requests each rule has let out, for the life of this process: a
/// tool that is run for each call, and a service with an instance for each
/// request, spend from the same count.
static SPENT: OnceLock<Mutex<HashMap<(String, usize), u64>>> = OnceLock::new();

/// Headers that some servers take as the method or the path to act on in
/// place of the request's own.
const REWRITING: [&str; 5] = ["x-http-method-override", "x-http-method", "x-method-override", "x-original-url", "x-rewrite-url"];

struct Rule {
    methods: Vec<String>,
    host: String,
    port: u16,
    path: String,
    max: u64,
}

impl Rule {
    fn of(entry: &Value) -> Option<Rule> {
        Some(Rule {
            methods: entry["methods"].as_array()?.iter().filter_map(|method| method.as_str().map(str::to_owned)).collect(),
            host: entry["host"].as_str()?.to_owned(),
            port: u16::try_from(entry["port"].as_u64()?).ok()?,
            path: entry["path"].as_str()?.to_owned(),
            max: entry["max"].as_u64().unwrap_or(0),
        })
    }

    fn fits(&self, method: &str, path: &str) -> bool {
        let method = self.methods.iter().any(|granted| granted == "*" || granted == method);
        method && match self.path.strip_suffix('*') {
            Some(under) => path.starts_with(under),
            None => path == self.path,
        }
    }
}

pub(super) struct Only {
    run: String,
    rules: Vec<Rule>,
}

impl Only {
    pub(super) fn of(request: &Value) -> Only {
        Only {
            run: request["counter"].as_str().unwrap_or("").to_owned(),
            rules: request["only"].as_array().into_iter().flatten().filter_map(Rule::of).collect(),
        }
    }

    /// The rules that let this request out, or `None` when its host has no
    /// rule at all. `Err` is why no rule does.
    pub(super) fn admits<B>(&self, request: &http::Request<B>, host: &str, port: u16) -> Result<Option<Vec<usize>>, String> {
        let about = |rule: &Rule| same_host(&rule.host, host) && rule.port == port;
        if !self.rules.iter().any(about) {
            return Ok(None);
        }
        let path = match request.uri().path() {
            "" => "/",
            path => path,
        };
        plain(path)?;
        if let Some(name) = REWRITING.iter().find(|name| request.headers().contains_key(**name)) {
            return Err(format!("{name} asks the server to read the request as another one"));
        }
        if request.uri().query().is_some_and(names_a_method) {
            return Err("_method in the query asks the server to read the request as another one".into());
        }
        let fitting: Vec<usize> = (0..self.rules.len()).filter(|at| about(&self.rules[*at]) && self.rules[*at].fits(request.method().as_str(), path)).collect();
        if fitting.is_empty() {
            return Err("no --only of this run covers the request's method and path".into());
        }
        Ok(Some(fitting))
    }

    /// Counts a request that is about to go out against the first of `rules`
    /// with one left.
    pub(super) fn spend(&self, rules: &[usize]) -> Result<(), String> {
        let Ok(mut spent) = SPENT.get_or_init(Mutex::default).lock() else { return Err("the count of requests is lost".into()) };
        for at in rules {
            let max = self.rules[*at].max;
            if max == 0 {
                return Ok(());
            }
            let count = spent.entry((self.run.clone(), *at)).or_insert(0);
            if *count < max {
                *count += 1;
                return Ok(());
            }
        }
        Err("the requests --only allows are spent".into())
    }
}

/// Whether two spellings are the same host: without regard to case, and
/// with or without the root's dot. A request to `api.example.com.` goes
/// where one to `api.example.com` goes, so it is held to the same grants,
/// secrets and authentication; were it not, a guest could spell a host
/// another way to have a request leave unsigned.
pub(super) fn same_host(a: &str, b: &str) -> bool {
    a.trim_end_matches('.').eq_ignore_ascii_case(b.trim_end_matches('.'))
}

/// Whether a path has one reading: no segment that climbs or stays, no empty
/// one, no parameter, and nothing encoded that a path writes as itself or
/// that would divide it.
fn plain(path: &str) -> Result<(), String> {
    let wrong = |what: &str| Err(format!("the path has {what}, which servers read in more than one way"));
    let bytes = path.as_bytes();
    let mut decoded = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let byte = bytes[at];
        if byte == b'%' {
            let Some(real) = path.get(at + 1..at + 3).filter(|pair| pair.bytes().all(|digit| digit.is_ascii_hexdigit())).and_then(|pair| u8::from_str_radix(pair, 16).ok()) else {
                return wrong("a % with no character after it");
            };
            if real.is_ascii_alphanumeric() || real.is_ascii_control() || b"-._~/\\%;".contains(&real) {
                return wrong("a character encoded that is written as itself, or that divides a path");
            }
            decoded.push(real);
            at += 3;
        } else if !byte.is_ascii_graphic() || byte == b'\\' || byte == b';' {
            return wrong("a character that is not one of a plain path");
        } else {
            decoded.push(byte);
            at += 1;
        }
    }
    if std::str::from_utf8(&decoded).is_err() {
        return wrong("encoded bytes that are not text");
    }
    if path.contains("//") || path.split('/').any(|segment| segment == "." || segment == "..") {
        return wrong("an empty segment, . or ..");
    }
    Ok(())
}

fn names_a_method(query: &str) -> bool {
    query.split(['&', ';']).any(|pair| {
        let key = pair.split('=').next().unwrap_or("");
        let mut decoded = Vec::new();
        let mut rest = key.as_bytes();
        while let Some((&byte, after)) = rest.split_first() {
            let real = if byte == b'%' { after.get(..2).and_then(|pair| std::str::from_utf8(pair).ok()).and_then(|pair| u8::from_str_radix(pair, 16).ok()) } else { None };
            decoded.push(real.unwrap_or(byte));
            rest = if real.is_some() { &after[2..] } else { after };
        }
        decoded.eq_ignore_ascii_case(b"_method")
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn only(run: &str) -> Only {
        Only::of(&json!({ "counter": run, "only": [
            { "methods": ["POST"], "host": "api.test", "port": 443, "path": "/v1/messages", "max": 2 },
            { "methods": ["GET", "HEAD"], "host": "api.test", "port": 443, "path": "/v1/files/*", "max": 0 },
        ] }))
    }

    fn asked(method: &str, target: &str) -> http::Request<()> {
        http::Request::builder().method(method).uri(format!("https://api.test{target}")).body(()).unwrap()
    }

    #[test]
    fn a_host_with_a_rule_gets_nothing_else() {
        let only = only("a");
        assert_eq!(only.admits(&asked("POST", "/v1/messages"), "API.test.", 443), Ok(Some(vec![0])));
        assert_eq!(only.admits(&asked("POST", "/v1/messages?beta=true"), "api.test", 443), Ok(Some(vec![0])));
        assert_eq!(only.admits(&asked("GET", "/v1/files/a%20b"), "api.test", 443), Ok(Some(vec![1])));
        for (method, target) in [("GET", "/v1/messages"), ("DELETE", "/v1/files/a"), ("POST", "/v1/messages/"), ("POST", "/V1/messages"), ("POST", "/v1/messages/batches"), ("GET", "/v1/files"), ("GET", "/v1/filesystem"), ("POST", "/")] {
            assert!(only.admits(&asked(method, target), "api.test", 443).is_err(), "{method} {target}");
        }
        assert_eq!(only.admits(&asked("DELETE", "/any"), "other.test", 443), Ok(None));
        assert_eq!(only.admits(&asked("DELETE", "/any"), "api.test", 8443), Ok(None));
    }

    #[test]
    fn a_path_that_may_be_read_as_another_is_refused() {
        let only = only("b");
        for target in ["/v1/files/../keys", "/v1/files/..", "/v1/files/./a", "/v1/files//a", "/v1/files/%2e%2e/keys", "/v1/files/%2E./keys", "/v1/files/..%2fkeys", "/v1/files/..%5ckeys", "/v1/files/%252e%252e/keys", "/v1/files/..;/keys", "/v1/files/..%3b/keys", "/v1/files/%c0%ae%c0%ae/keys", "/v1/files/%00", "/v1/files/%zz", "/v1/files/%", "/v1/files/%6b"] {
            let Ok(uri) = format!("https://api.test{target}").parse::<http::Uri>() else { continue };
            let request = http::Request::builder().uri(uri).body(()).unwrap();
            assert!(only.admits(&request, "api.test", 443).is_err(), "{target}");
        }
    }

    #[test]
    fn a_request_that_asks_to_be_read_as_another_is_refused() {
        let only = only("c");
        for name in REWRITING {
            let mut request = asked("GET", "/v1/files/a");
            request.headers_mut().insert(http::HeaderName::from_static(name), http::HeaderValue::from_static("DELETE"));
            assert!(only.admits(&request, "api.test", 443).is_err(), "{name}");
        }
        for query in ["_method=DELETE", "a=1&_METHOD=DELETE", "%5fmethod=DELETE", "_meth%6Fd"] {
            assert!(only.admits(&asked("GET", &format!("/v1/files/a?{query}")), "api.test", 443).is_err(), "{query}");
        }
        assert!(only.admits(&asked("GET", "/v1/files/a?method=x&q=_method%"), "api.test", 443).is_ok());
    }

    #[test]
    fn a_count_is_one_for_the_run_and_not_for_the_instance() {
        assert_eq!(only("d").spend(&[0]), Ok(()));
        assert_eq!(only("d").spend(&[0]), Ok(()));
        assert!(only("d").spend(&[0]).is_err());
        assert_eq!(only("d").spend(&[0, 1]), Ok(()));
        assert_eq!(only("e").spend(&[0]), Ok(()));
    }
}
