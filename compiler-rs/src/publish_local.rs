//! Explicit loopback-only publication, separate from index preparation.
use std::{io::{Read, Write}, net::{SocketAddr, TcpStream}, time::Duration};
use crate::{core::St, packages::sha256, parser, syntax::{self, EngError, Res}};

const LIMIT: usize = 1024 * 1024;
fn error(message: impl Into<String>) -> EngError { EngError::new(message, 0, "") }

pub fn publish(file: &str, args: &[String]) -> Res<String> {
    let usage = || error("Write: publish FILE --name N --version V --upload-local LOOPBACK_INDEX_URL.");
    let mut options = std::collections::HashMap::new();
    if args.len() != 6 { return Err(usage()); }
    for pair in args.chunks_exact(2) { options.insert(pair[0].as_str(), pair[1].as_str()); }
    let name = *options.get("--name").ok_or_else(usage)?;
    let version = *options.get("--version").ok_or_else(usage)?;
    let endpoint = *options.get("--upload-local").ok_or_else(usage)?;
    if name.len() > 80 || !name.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
    { return Err(error("Invalid package name.")); }
    if version.len() > 64 || version.split('.').count() > 8 || !version.split('.').all(|p|
        !p.is_empty() && (p.len() == 1 || !p.starts_with('0')) && p.bytes().all(|b| b.is_ascii_digit())
        && p.parse::<u64>().is_ok())
    { return Err(error("Use a canonical dotted numeric version.")); }
    let port = endpoint.strip_prefix("http://127.0.0.1:").and_then(|s| s.strip_suffix("/index.json"))
        .filter(|p| !p.starts_with('0') && p.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|p| p.parse::<u16>().ok()).filter(|p| *p != 0)
        .ok_or_else(|| error("Local uploads require http://127.0.0.1:PORT/index.json."))?;
    let token = std::env::var("PLAIN_REGISTRY_TOKEN").unwrap_or_default();
    if token.len() != 43 || !token.bytes().all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b)) {
        return Err(error("Set PLAIN_REGISTRY_TOKEN to a local publisher credential."));
    }
    if !file.ends_with(".eng") || file.contains(&token) || name.contains(&token) {
        return Err(error("Choose a Plain .eng source file and package name without credentials."));
    }
    let mut data = Vec::new();
    std::fs::File::open(file).map_err(|_| error(format!("I can't find the file {file}.")))?
        .take((LIMIT + 1) as u64).read_to_end(&mut data).map_err(|_| error("Could not read the package file."))?;
    let utf = || error("Supply a nonempty UTF-8 Plain file no larger than 1 MiB.");
    if data.is_empty() || data.len() > LIMIT { return Err(utf()); }
    let source = std::str::from_utf8(&data).map_err(|_| utf())?;
    if source.contains(&token) { return Err(error("The package source contains the publisher credential.")); }
    for s in syntax::split_sentences(source, file)? {
        if parser::starts_with_word(&s.text, &["use"]) {
            return Err(EngError::new("Local publishing requires a self-contained package without imports.", s.line, file));
        }
    }
    let p = crate::compile_source(source, file)?;
    if p.prog.iter().any(|s| !matches!(&s.k, St::FuncDef(_)))
        || (p.funcs.sigs.is_empty() && !p.types.kinds().values().any(|k| k.line != 0))
    { return Err(error("A package needs definitions or kinds and no executable top-level sentences.")); }
    let unavailable = || error("Could not confirm publication with the local registry; check its index.");
    let timeout = Duration::from_secs(5);
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut connection = TcpStream::connect_timeout(&addr, timeout).map_err(|_| unavailable())?;
    connection.set_write_timeout(Some(timeout)).map_err(|_| unavailable())?;
    connection.set_read_timeout(Some(timeout)).map_err(|_| unavailable())?;
    write!(connection, "PUT /packages/{name}/{version}/{name}.eng HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\nContent-Length: {}\r\n\r\n", data.len())
        .and_then(|()| connection.write_all(&data)).map_err(|_| unavailable())?;
    let mut reply = Vec::new();
    connection.take(8193).read_to_end(&mut reply).map_err(|_| unavailable())?;
    if reply.len() > 8192 { return Err(unavailable()); }
    let reply = std::str::from_utf8(&reply).map_err(|_| unavailable())?;
    let (header, body) = reply.split_once("\r\n\r\n").ok_or_else(unavailable)?;
    let status = header.lines().next().and_then(|s| s.split_ascii_whitespace().nth(1))
        .and_then(|s| s.parse::<u16>().ok()).ok_or_else(unavailable)?;
    if status != 201 { return Err(error(format!("The local registry refused publication (HTTP {status})."))); }
    let digest = sha256(&data);
    if serde_json::from_str::<serde_json::Value>(body).ok() != Some(serde_json::json!({"sha256": digest})) {
        return Err(error("The local registry did not confirm the source SHA-256; check its index."));
    }
    Ok(format!("Published {name} {version} (SHA-256 {digest})."))
}
