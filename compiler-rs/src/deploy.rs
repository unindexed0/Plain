//! Build a site locally and install it as a systemd service over SSH.
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

use crate::core::{Ex, St};
use crate::syntax::EngError;
use crate::{llvm, parser, Program};

const INSTALL: &str = r#"set -eu
stage=$1
service=$2
trap 'rm -rf -- "$stage"' EXIT
if [ "$(id -u)" -ne 0 ]; then
    set -- sudo -n
else
    set --
fi
"$@" flock "/run/lock/$service.lock" sh -s -- "$stage" "$service" <<'PLAIN_INSTALL'
set -eu
stage=$1
service=$2
directory=/opt/$service
unit=/etc/systemd/system/$service.service
install -d -m 755 "$directory"
[ ! -f "$directory/app" ] || cp -p "$directory/app" "$stage/previous-app"
[ ! -f "$unit" ] || cp -p "$unit" "$stage/previous-unit"
install -m 755 "$stage/app" "$directory/app.new"
install -m 644 "$stage/site.service" "$unit.new"
mv -f "$directory/app.new" "$directory/app"
mv -f "$unit.new" "$unit"
if systemctl daemon-reload && systemctl restart "$service.service" && systemctl enable "$service.service"; then
    exit 0
fi
if [ -f "$stage/previous-app" ]; then
    install -m 755 "$stage/previous-app" "$directory/app"
else
    rm -f -- "$directory/app"
fi
if [ -f "$stage/previous-unit" ]; then
    install -m 644 "$stage/previous-unit" "$unit"
    systemctl daemon-reload && systemctl restart "$service.service" || true
else
    systemctl disable --now "$service.service" || true
    rm -f -- "$unit"
    systemctl daemon-reload || true
fi
exit 1
PLAIN_INSTALL
"#;

fn error(text: impl Into<String>) -> EngError {
    EngError::new(text.into(), 0, "")
}

fn remote(host: &str) -> Command {
    let mut ssh = Command::new("ssh");
    ssh.args(["-o", "BatchMode=yes", "--", host]);
    ssh
}

fn service_file(name: &str, secure: bool) -> String {
    let (scheme, tls) = if secure { ("https", " --insecure") } else { ("http", "") };
    format!(r#"[Unit]
Description=Plain site {name}
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
DynamicUser=yes
StateDirectory={name}
WorkingDirectory=/var/lib/{name}
Environment=PORT=8080
EnvironmentFile=-/etc/plain/{name}.env
ExecStart=/opt/{name}/app
ExecStartPost=/bin/sh -c 'exec curl --fail --silent --show-error --max-time 3 --retry 6 --retry-connrefused{tls} {scheme}://127.0.0.1:$${{PORT:-8080}}/health'
Restart=on-failure
RestartSec=2
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
"#)
}

fn host_part(text: &str) -> bool {
    text.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && text.bytes().all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
}

pub fn deploy(program: &Program, host: &str) -> Result<String, EngError> {
    if !program.prog.iter().any(|s| parser::is_web_rule(s)) {
        return Err(error("plain deploy needs a site or an app."));
    }
    if !host.split_once('@').is_some_and(|(user, server)| host_part(user) && host_part(server)) {
        return Err(error("Write it like: plain deploy app.eng user@host"));
    }
    let stem = Path::new(&program.file).file_stem().and_then(|s| s.to_str()).unwrap_or("site");
    let name: String = stem.chars().map(|c| {
        if c.is_ascii_alphanumeric() || c == '-' { c.to_ascii_lowercase() } else { '-' }
    }).take(48).collect();
    let name = format!("plain-{name}");
    let dir = llvm::temp_dir("deploy");
    let result = (|| {
        let app = dir.join("app");
        let unit = dir.join("site.service");
        llvm::build(&program.prog, &program.types, &program.file, &app)?;
        let secure = program.prog.iter().any(|s| matches!(&s.k, St::Eval(e) if matches!(&e.k, Ex::Builtin(n, _) if n == "https")));
        std::fs::write(&unit, service_file(&name, secure)).map_err(|e| error(e.to_string()))?;

        let output = remote(host).args(["mktemp", "-d", "/tmp/plain-XXXXXXXX"]).output()
            .map_err(|e| error(format!("I couldn't start ssh: {e}.")))?;
        if !output.status.success() {
            return Err(error(format!("I couldn't make a staging folder on {host}.")));
        }
        let stage = String::from_utf8_lossy(&output.stdout);
        let stage = stage.trim();
        if !stage.strip_prefix("/tmp/plain-")
            .is_some_and(|suffix| suffix.len() == 8 && suffix.bytes().all(|b| b.is_ascii_alphanumeric()))
        {
            return Err(error("The server returned an unexpected staging folder."));
        }
        let result = (|| {
            let copied = Command::new("scp").args(["-o", "BatchMode=yes", "--"]).arg(&app).arg(&unit)
                .arg(format!("{host}:{stage}/")).status().map_err(|e| error(format!("I couldn't start scp: {e}.")))?;
            if !copied.success() {
                return Err(error(format!("I couldn't copy the site to {host}.")));
            }
            let mut install = remote(host).args(["sh", "-s", "--", stage, &name])
                .stdin(Stdio::piped()).spawn().map_err(|e| error(format!("I couldn't start ssh: {e}.")))?;
            let sent = install.stdin.take().unwrap().write_all(INSTALL.as_bytes());
            let result = install.wait();
            if sent.is_err() || !result.is_ok_and(|s| s.success()) {
                return Err(error(format!("I couldn't start a healthy {name} service on {host}.")));
            }
            Ok(format!("Deployed {name} to {host}."))
        })();
        if result.is_err() {
            let _ = remote(host).args(["rm", "-rf", "--", stage]).status();
        }
        result
    })();
    let _ = std::fs::remove_dir_all(&dir);
    result
}
