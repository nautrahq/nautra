// SPDX-License-Identifier: Apache-2.0
//! class: C — network, TLS and HTTP plumbing. Judgment still here: callers from elsewhere and tokens, the answers of /mcp and /invocations, CGI's variables and reply, their wording (steps 4 and 5).
//! Serving an HTTP component on a published address.
//!
//! A Wasm HTTP service has no port of its own: it exports a handler, and the
//! host decides where requests come from. `-p` names that place. The guest
//! gets the same grants as any run — nothing by default — and each instance
//! starts from a fresh view built from the request.

use std::future::Future;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use hyper::body::{Bytes, Incoming};
use serde_json::{json, Value};
use wasmtime::component::{Component, Linker, TaskGroupId};
use wasmtime::{Engine, Store, StoreContextMut};
use wasmtime_wasi_http::handler::{
    HandlerState, Instance, ProxyHandler, ProxyPre, ShouldAccept, WorkerExpiration, WorkerState, WorkerStatus,
};
use wasmtime_wasi_http::{WasiBody, WasiHttpCtxView, WasiHttpView};

use super::invoke::{invoke, prepare_invoke, with_env, Prepared};
use super::outbound::Audit;
use super::tools::Tools;
use super::{engine_config, is_component, lookup, refused, wasi_builder, ComponentCtx, Limits};

/// How often a guest that is computing yields to the host, so that a request
/// past its deadline can be abandoned even when the guest never waits.
const YIELD_EVERY: Duration = Duration::from_millis(10);

/// How long past a request deadline an instance may live before it is dropped
/// from outside its own event loop.
const GRACE: Duration = Duration::from_millis(250);

/// Serves until interrupted. Returns `{"exit_code": 0}` after a clean stop,
/// or an error document when the service could not be started.
pub fn nt_serve(request_json: &str) -> String {
    let outcome = match serde_json::from_str::<Value>(request_json) {
        Ok(request) => serve(request).unwrap_or_else(refused),
        Err(error) => refused(format!("malformed serve request: {error}")),
    };
    outcome.to_string()
}

fn serve(request: Value) -> Result<Value, String> {
    let listen = request["listen"].as_str().ok_or("serve request has no address")?;
    let address: SocketAddr = listen.parse().map_err(|_| format!("'{listen}' is not an address to listen on"))?;
    // No workload: what is published is the composition's tools themselves.
    let path = match request["path"].as_str() {
        Some(path) if !path.is_empty() => path.to_owned(),
        _ => return publish_tools(address, &request),
    };
    // A workload that ends, published: run once for each request.
    if request["invoke"] == json!(true) {
        return publish_agent(address, &request);
    }
    let bytes = std::fs::read(&path).map_err(|error| format!("cannot read {path}: {error}"))?;
    if !is_component(&bytes) {
        return Err("-p publishes an HTTP service, and this is a core module with no HTTP handler".into());
    }
    let limits = Limits::of(&request);
    let engine = Engine::new(&engine_config(&limits)).map_err(|error| format!("engine setup failed: {error}"))?;
    let kept = request["compiled"].as_str().filter(|dir| !dir.is_empty()).map(std::path::Path::new);
    let component = super::compiled::code::<Component>(kept, &engine, &bytes).map_err(|error| format!("not a runnable component: {error}"))?;
    let pre = handler_of(&engine, &component)?;
    if limits.timeout_ms > 0 {
        let ticking = engine.clone();
        std::thread::spawn(move || loop {
            std::thread::sleep(YIELD_EVERY);
            ticking.increment_epoch();
        });
    }
    let audit = Audit::of(&request)?;
    if request["journal"]["path"].as_str().is_some_and(|path| !path.is_empty()) {
        return Err("a published service takes requests from outside, which a record cannot replay: --record is for a run that ends".into());
    }
    let tools = Tools::of(&request, audit.clone(), None)?;
    let serving = Serving { engine, pre, request, limits, audit, tools };
    wasmtime_wasi::runtime::in_tokio(listen_and_serve(address, serving))?;
    Ok(json!({ "exit_code": 0 }))
}

/// Links the component against WASI and `wasi:http`, and finds which handler
/// it exports: `wasi:http/handler` (0.3) or `wasi:http/incoming-handler` (0.2).
fn handler_of(engine: &Engine, component: &Component) -> Result<ProxyPre<ComponentCtx>, String> {
    let setup = |error: wasmtime::Error| format!("linker setup failed: {error}");
    let mut linker: Linker<ComponentCtx> = Linker::new(engine);
    wasmtime_wasi::p2::add_to_linker_async(&mut linker).map_err(setup)?;
    wasmtime_wasi::p3::add_to_linker(&mut linker).map_err(setup)?;
    wasmtime_wasi_http::p2::add_only_http_to_linker_async(&mut linker).map_err(setup)?;
    wasmtime_wasi_http::p3::add_to_linker(&mut linker).map_err(setup)?;
    lookup::guard(&mut linker, true, true).map_err(setup)?;
    let exports: Vec<String> = component.component_type().exports(engine).map(|(name, _)| name.to_owned()).collect();
    let exported = |prefix: &str| exports.iter().any(|name| name.starts_with(prefix));
    let p3 = exported("wasi:http/handler@0.3");
    if !p3 && !exported("wasi:http/incoming-handler@0.2") {
        return Err("-p publishes an HTTP service, and this component exports no wasi:http handler".into());
    }
    let pre = linker.instantiate_pre(component).map_err(|error| format!("cannot instantiate: {error:#}"))?;
    let cannot = |error: wasmtime::Error| format!("cannot instantiate: {error:#}");
    if p3 {
        wasmtime_wasi_http::p3::bindings::ServicePre::new(pre).map(ProxyPre::P3).map_err(cannot)
    } else {
        wasmtime_wasi_http::p2::bindings::ProxyPre::new(pre).map(ProxyPre::P2).map_err(cannot)
    }
}

/// What every instance of the service is made from.
struct Serving {
    engine: Engine,
    pre: ProxyPre<ComponentCtx>,
    request: Value,
    limits: Limits,
    audit: Option<Arc<Audit>>,
    tools: Option<Arc<Tools>>,
}

fn http_view(ctx: &mut ComponentCtx) -> WasiHttpCtxView<'_> {
    ctx.http()
}

impl HandlerState for Serving {
    type StoreData = ComponentCtx;
    type WorkerExpiration = Expiry;
    type WorkerState = Worker;

    fn instantiate(&self) -> impl Future<Output = wasmtime::Result<Instance<ComponentCtx, Expiry, Worker>>> + Send {
        async move {
            let wasi = wasi_builder(&self.request, self.audit.clone(), None).map_err(wasmtime::Error::msg)?;
            let mut store = Store::new(&self.engine, ComponentCtx::new(wasi, &self.request, &self.limits, self.audit.clone(), self.tools.clone(), None));
            store.limiter(|ctx| &mut ctx.limits);
            if self.limits.fuel > 0 {
                store.set_fuel(self.limits.fuel)?;
            }
            let deadline = (self.limits.timeout_ms > 0).then(|| Duration::from_millis(self.limits.timeout_ms));
            if deadline.is_some() {
                store.epoch_deadline_async_yield_and_update(1);
            }
            let proxy = self.pre.instantiate_async(&mut store).await?;
            // A 0.3 handler is async and one instance takes requests side by
            // side; a 0.2 handler is given an instance of its own per request.
            let shared = matches!(self.pre, ProxyPre::P3(_));
            Ok(Instance {
                store,
                proxy,
                view: http_view,
                expiration: Expiry { deadline, timer: None },
                state: Worker { shared, deadline },
            })
        }
    }
}

struct Worker {
    shared: bool,
    deadline: Option<Duration>,
}

impl WorkerState for Worker {
    type StoreData = ComponentCtx;
    type RequestData = ();

    fn should_accept_request(&self, _concurrent: usize, total: usize) -> ShouldAccept {
        if self.shared || total == 0 { ShouldAccept::Yes } else { ShouldAccept::Never }
    }

    /// The returned future ending is the request's deadline passing.
    fn on_request_start(
        &self,
        _store: StoreContextMut<'_, ComponentCtx>,
        _data: (),
        _task_group: TaskGroupId,
    ) -> Pin<Box<dyn Future<Output = ()> + 'static + Send + Sync>> {
        match self.deadline {
            Some(limit) => Box::pin(tokio::time::sleep(limit)),
            None => Box::pin(std::future::pending()),
        }
    }

    fn drop(&self, _store: Store<ComponentCtx>, result: wasmtime::Result<()>) {
        if let Err(error) = result {
            eprintln!("nautra: an instance ended: {error:#}");
        }
    }
}

/// Drops an instance whose requests are all past their deadline, from outside
/// the instance's own event loop. Without a deadline an instance is kept.
struct Expiry {
    deadline: Option<Duration>,
    timer: Option<Pin<Box<tokio::time::Sleep>>>,
}

impl WorkerExpiration for Expiry {
    fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>, status: WorkerStatus, start: Instant) -> Poll<()> {
        let this = self.get_mut();
        match (status, this.deadline) {
            (WorkerStatus::Requests, Some(limit)) => {
                let timer = this.timer.insert(Box::pin(tokio::time::sleep_until((start + limit + GRACE).into())));
                timer.as_mut().poll(cx)
            }
            _ => Poll::Pending,
        }
    }
}

async fn listen_and_serve(address: SocketAddr, serving: Serving) -> Result<(), String> {
    let listener = tokio::net::TcpListener::bind(address).await.map_err(|error| format!("cannot listen on {address}: {error}"))?;
    let bound = listener.local_addr().map_err(|error| error.to_string())?;
    eprintln!("nautra: serving on http://{bound}");
    let handler = ProxyHandler::new(serving);
    let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).map_err(|error| error.to_string())?;
    loop {
        tokio::select! {
            accepted = listener.accept() => {
                let Ok((stream, _)) = accepted else { continue };
                let handler = handler.clone();
                tokio::spawn(async move {
                    let service = hyper::service::service_fn(move |request| respond(handler.clone(), request, bound));
                    let connection = hyper::server::conn::http1::Builder::new().serve_connection(hyper_util::rt::TokioIo::new(stream), service);
                    let _ = connection.await;
                });
            }
            _ = tokio::signal::ctrl_c() => return Ok(()),
            _ = terminate.recv() => return Ok(()),
        }
    }
}

/// One request through the guest. A request line carries only a path, and
/// `wasi:http` wants a whole URL, so the scheme and the authority are filled
/// in from the `Host` header or, without one, from the listening address.
async fn respond(handler: ProxyHandler<Serving>, request: hyper::Request<Incoming>, bound: SocketAddr) -> Result<hyper::Response<WasiBody>, std::convert::Infallible> {
    use http_body_util::BodyExt;
    let (mut parts, body) = request.into_parts();
    if parts.uri.scheme().is_none() {
        let authority = parts.headers.get(http::header::HOST).and_then(|host| host.to_str().ok()).map(str::to_owned).unwrap_or_else(|| bound.to_string());
        let target = parts.uri.path_and_query().map(|target| target.as_str()).unwrap_or("/").to_owned();
        if let Ok(uri) = http::Uri::builder().scheme("http").authority(authority).path_and_query(target).build() {
            parts.uri = uri;
        }
    }
    let body = body.map_err(wasmtime_wasi_http::Error::from).boxed_unsync();
    match handler.handle((), http::Request::from_parts(parts, body)).await {
        Ok(response) => Ok(response),
        Err(error) => {
            eprintln!("nautra: a request failed: {error:#}");
            let empty = http_body_util::Empty::<Bytes>::new().map_err(|never| match never {}).boxed_unsync();
            let mut response = hyper::Response::new(empty);
            *response.status_mut() = http::StatusCode::INTERNAL_SERVER_ERROR;
            Ok(response)
        }
    }
}

/// What is published when no HTTP component is: a composition's tools, or a
/// workload that ends, run once for each request.
enum Published {
    Tools(Arc<Tools>),
    /// The run request of each POST, the guest prepared for it once when it
    /// can be (`invoke.rs`), and whether requests and answers are CGI's.
    Agent(Arc<Value>, Option<Arc<Prepared>>, bool),
}

/// A composition's tools published as an MCP server: the caller is whoever
/// connects, where in a run it is the workload. Each call is the same fresh,
/// captured run under the tool's own grants, checked and recorded the same
/// way. Requests are JSON-RPC over `POST /mcp`, answered whole.
fn publish_tools(address: SocketAddr, request: &Value) -> Result<Value, String> {
    let audit = Audit::of(request)?;
    let tools = Tools::of(request, audit, None)?.ok_or("there are no tools to publish")?;
    publish(address, request, Published::Tools(tools), "tools published at", "/mcp")
}

/// A workload that ends, published: each POST is one whole run of it — its
/// tools and checks with it — given the request body on stdin, and answered
/// with what it wrote. Nothing is kept from one request to the next.
fn publish_agent(address: SocketAddr, request: &Value) -> Result<Value, String> {
    // A schema that is not one, or an audit file that cannot be opened, is
    // said now rather than on the first request.
    Tools::of(request, Audit::of(request)?, None)?;
    let mut each = request.clone();
    if let Some(fields) = each.as_object_mut() {
        fields.remove("invoke");
        fields.remove("token");
        fields.remove("here_only");
        fields.remove("cgi");
        fields.insert("listen".into(), json!(""));
    }
    let prepared = prepare_invoke(&each).map(Arc::new);
    let cgi = request["cgi"].as_bool().unwrap_or(false);
    let says = if cgi { "each request runs the workload, as CGI:" } else { "each POST runs the workload:" };
    publish(address, request, Published::Agent(Arc::new(each), prepared, cgi), says, "/invocations")
}

/// Who may call a published address. With a token, whoever presents it. With
/// none, whoever reaches the address; and when the file left it at that
/// (`here_only`: no token, and not `open = true`) the address is this
/// machine's and is for callers on this machine.
struct Door {
    token: Option<String>,
    here_only: bool,
}

fn publish(address: SocketAddr, request: &Value, what: Published, says: &'static str, path: &'static str) -> Result<Value, String> {
    let token = request["token"].as_str().filter(|token| !token.is_empty()).map(str::to_owned);
    let door = Door { token, here_only: request["here_only"].as_bool().unwrap_or(false) };
    wasmtime_wasi::runtime::in_tokio(listen_for(address, Arc::new(what), Arc::new(door), says, path))?;
    Ok(json!({ "exit_code": 0 }))
}

async fn listen_for(address: SocketAddr, what: Arc<Published>, door: Arc<Door>, says: &str, path: &str) -> Result<(), String> {
    let listener = tokio::net::TcpListener::bind(address).await.map_err(|error| format!("cannot listen on {address}: {error}"))?;
    let bound = listener.local_addr().map_err(|error| error.to_string())?;
    eprintln!("nautra: {says} http://{bound}{path}");
    let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).map_err(|error| error.to_string())?;
    loop {
        tokio::select! {
            accepted = listener.accept() => {
                let Ok((stream, _)) = accepted else { continue };
                let (what, door) = (what.clone(), door.clone());
                tokio::spawn(async move {
                    let service = hyper::service::service_fn(move |request| answer(what.clone(), door.clone(), request));
                    let connection = hyper::server::conn::http1::Builder::new().serve_connection(hyper_util::rt::TokioIo::new(stream), service);
                    let _ = connection.await;
                });
            }
            _ = tokio::signal::ctrl_c() => return Ok(()),
            _ = terminate.recv() => return Ok(()),
        }
    }
}

/// Whether a request presents the token, compared without stopping at the
/// first byte that differs.
fn presents(headers: &http::HeaderMap, token: &str) -> bool {
    let given = headers.get(http::header::AUTHORIZATION).and_then(|value| value.to_str().ok()).and_then(|value| value.strip_prefix("Bearer ")).unwrap_or("");
    given.len() == token.len() && given.bytes().zip(token.bytes()).fold(0u8, |differs, (a, b)| differs | (a ^ b)) == 0
}

/// Whether an authority (`host` or `host:port`) is this machine, by its
/// loopback name or a loopback address.
fn names_this_machine(authority: &str) -> bool {
    let host = match authority.strip_prefix('[') {
        Some(rest) => rest.split_once(']').map_or("", |(host, _)| host),
        None => authority.rsplit_once(':').map_or(authority, |(host, _)| host),
    };
    host.eq_ignore_ascii_case("localhost") || host.parse::<std::net::IpAddr>().is_ok_and(|ip| ip.to_canonical().is_loopback())
}

/// Why a request to an address that is for this machine's own callers is not
/// one of theirs, when it is not. A page of any site can make a browser send
/// a request here, and the browser says so in `Origin` and `Sec-Fetch-Site`.
/// A name of somebody else's can be pointed at this machine, and a request
/// sent to it carries that name in `Host`. A caller on this machine that is
/// not a browser sends none of these, or this machine's own name.
fn from_elsewhere(headers: &http::HeaderMap) -> Option<&'static str> {
    let text = |name: &str| headers.get(name).and_then(|value| value.to_str().ok());
    let another_site = "this address is for callers on this machine, and the request comes from a page of another site: name a token in the file for it to be called from elsewhere";
    if let Some(origin) = text("origin") {
        if !origin.split_once("://").is_some_and(|(_, authority)| names_this_machine(authority)) {
            return Some(another_site);
        }
    }
    if text("sec-fetch-site") == Some("cross-site") {
        return Some(another_site);
    }
    if headers.contains_key(http::header::HOST) && !text("host").is_some_and(names_this_machine) {
        return Some("this address is for callers on this machine, and the request names another host: call it as 127.0.0.1 or localhost, or name a token in the file");
    }
    None
}

type Reply = hyper::Response<http_body_util::Full<Bytes>>;

fn reply_with(status: http::StatusCode, kind: &'static str, body: Vec<u8>) -> Reply {
    let mut response = hyper::Response::new(http_body_util::Full::new(Bytes::from(body)));
    *response.status_mut() = status;
    response.headers_mut().insert(http::header::CONTENT_TYPE, http::HeaderValue::from_static(kind));
    response
}

async fn answer(what: Arc<Published>, door: Arc<Door>, request: hyper::Request<Incoming>) -> Result<Reply, std::convert::Infallible> {
    use http_body_util::BodyExt;
    let plain = |status: http::StatusCode, text: &str| reply_with(status, "text/plain; charset=utf-8", format!("{text}\n").into_bytes());
    // Whether this process is up, for whatever started it. It says nothing
    // about the tools or the workload and runs nothing, so it asks no token.
    if request.method() == http::Method::GET && request.uri().path() == "/ping" {
        return Ok(reply_with(http::StatusCode::OK, "application/json", br#"{"status":"Healthy"}"#.to_vec()));
    }
    if let Some(why) = door.here_only.then(|| from_elsewhere(request.headers())).flatten() {
        return Ok(plain(http::StatusCode::FORBIDDEN, why));
    }
    if matches!(*what, Published::Tools(_)) && !matches!(request.uri().path(), "/mcp" | "/") {
        return Ok(plain(http::StatusCode::NOT_FOUND, "the tools are at /mcp"));
    }
    let cgi = matches!(*what, Published::Agent(_, _, true));
    if request.method() != http::Method::POST && !cgi {
        let mut response = plain(http::StatusCode::METHOD_NOT_ALLOWED, "requests are POSTed here");
        response.headers_mut().insert(http::header::ALLOW, http::HeaderValue::from_static("POST"));
        return Ok(response);
    }
    if let Some(token) = door.token.as_deref() {
        if !presents(request.headers(), token) {
            let mut response = plain(http::StatusCode::UNAUTHORIZED, "a bearer token is required");
            response.headers_mut().insert(http::header::WWW_AUTHENTICATE, http::HeaderValue::from_static("Bearer"));
            return Ok(response);
        }
    }
    let (parts, body) = request.into_parts();
    let body = match http_body_util::Limited::new(body, super::tools::MAX_BYTES).collect().await {
        Ok(body) => body.to_bytes(),
        Err(_) => return Ok(plain(http::StatusCode::PAYLOAD_TOO_LARGE, "the request is too large")),
    };
    Ok(match &*what {
        Published::Tools(tools) => {
            let answer = tools.answer(&body).await;
            reply_with(http::StatusCode::from_u16(answer.status).unwrap_or(http::StatusCode::OK), "application/json", answer.body)
        }
        Published::Agent(each, prepared, cgi) => {
            let env = Arc::new(if *cgi { cgi_variables(&parts, body.len()) } else { Vec::new() });
            let outcome = match prepared {
                Some(prepared) => invoke(prepared.clone(), each.clone(), body.to_vec(), env).await,
                None => super::tools::run_tool(with_env(each, &env), body.to_vec()).await,
            };
            if outcome.exit_code == 0 && *cgi {
                cgi_reply(outcome.stdout.into_bytes())
            } else if outcome.exit_code == 0 {
                // What the workload wrote is the answer, as it is. It is
                // called JSON when it is.
                let kind = if serde_json::from_str::<Value>(&outcome.stdout).is_ok() { "application/json" } else { "text/plain; charset=utf-8" };
                reply_with(http::StatusCode::OK, kind, outcome.stdout.into_bytes())
            } else {
                let said = json!({ "error": super::tools::said(&outcome), "exit_code": outcome.exit_code });
                reply_with(http::StatusCode::INTERNAL_SERVER_ERROR, "application/json", said.to_string().into_bytes())
            }
        }
    })
}

/// What a request says about itself, as CGI (RFC 3875) names it: the method,
/// the path, the query, the body's type and length, and every other header
/// as `HTTP_` and its name. The `Authorization` header is not passed on (RFC
/// 3875, 4.1.18): it may carry the service's own token, which is not the
/// guest's to see.
fn cgi_variables(parts: &http::request::Parts, length: usize) -> Vec<(String, String)> {
    let mut env = vec![
        ("GATEWAY_INTERFACE".to_owned(), "CGI/1.1".to_owned()),
        ("REQUEST_METHOD".to_owned(), parts.method.as_str().to_owned()),
        ("PATH_INFO".to_owned(), parts.uri.path().to_owned()),
        ("QUERY_STRING".to_owned(), parts.uri.query().unwrap_or("").to_owned()),
        ("SERVER_PROTOCOL".to_owned(), format!("{:?}", parts.version)),
    ];
    if length > 0 {
        env.push(("CONTENT_LENGTH".to_owned(), length.to_string()));
    }
    let mut headers: Vec<(String, String)> = Vec::new();
    for (name, value) in &parts.headers {
        let Ok(value) = value.to_str() else { continue };
        if name == http::header::CONTENT_LENGTH || name == http::header::AUTHORIZATION || name == http::header::PROXY_AUTHORIZATION {
            continue;
        }
        let named = if name == http::header::CONTENT_TYPE {
            "CONTENT_TYPE".to_owned()
        } else {
            format!("HTTP_{}", name.as_str().to_ascii_uppercase().replace('-', "_"))
        };
        // A header given more than once is one variable, its values joined.
        match headers.iter_mut().find(|(seen, _)| *seen == named) {
            Some((_, joined)) => {
                joined.push_str(", ");
                joined.push_str(value);
            }
            None => headers.push((named, value.to_owned())),
        }
    }
    env.extend(headers);
    env
}

/// The answer of a CGI run: header lines up to the first empty line, then
/// the body. `Status: 404 Not Found` sets the status; `Location` without a
/// status is a 302; every other header is sent as it is, except those that
/// belong to the connection, which the server sets. An answer with no header
/// block, or with a line in it that is not a header, is the workload's
/// mistake, and the caller gets a 502 that says so.
fn cgi_reply(out: Vec<u8>) -> Reply {
    let bad = |why: String| {
        let said = json!({ "error": format!("the workload's answer is not CGI: {why}") });
        reply_with(http::StatusCode::BAD_GATEWAY, "application/json", said.to_string().into_bytes())
    };
    let ends = [&b"\r\n\r\n"[..], &b"\n\n"[..]]
        .iter()
        .filter_map(|end| out.windows(end.len()).position(|window| window == *end).map(|at| (at, at + end.len())))
        .min();
    let Some((head_end, body_start)) = ends else {
        return bad("it has no header block ending in an empty line".into());
    };
    let Ok(head) = std::str::from_utf8(&out[..head_end]) else {
        return bad("its header block is not text".into());
    };
    let mut response = hyper::Response::new(http_body_util::Full::new(Bytes::copy_from_slice(&out[body_start..])));
    let mut status = None;
    let mut located = false;
    let mut typed = false;
    for line in head.lines().map(|line| line.trim_end_matches('\r')).filter(|line| !line.is_empty()) {
        let Some((name, value)) = line.split_once(':') else {
            return bad(format!("'{line}' is not a header"));
        };
        let value = value.trim();
        if name.eq_ignore_ascii_case("status") {
            let code = value.split_whitespace().next().and_then(|code| code.parse::<u16>().ok()).and_then(|code| http::StatusCode::from_u16(code).ok());
            match code {
                Some(code) => status = Some(code),
                None => return bad(format!("'{line}' is not a status")),
            }
            continue;
        }
        let (Ok(name), Ok(value)) = (http::HeaderName::from_bytes(name.trim().as_bytes()), http::HeaderValue::from_str(value)) else {
            return bad(format!("'{line}' is not a header"));
        };
        if matches!(name.as_str(), "connection" | "keep-alive" | "transfer-encoding" | "content-length" | "upgrade" | "te" | "trailer" | "proxy-connection") {
            continue;
        }
        located |= name == http::header::LOCATION;
        typed |= name == http::header::CONTENT_TYPE;
        response.headers_mut().append(name, value);
    }
    if !typed && body_start < out.len() {
        response.headers_mut().insert(http::header::CONTENT_TYPE, http::HeaderValue::from_static("text/plain; charset=utf-8"));
    }
    *response.status_mut() = status.unwrap_or(if located { http::StatusCode::FOUND } else { http::StatusCode::OK });
    response
}
