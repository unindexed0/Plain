//! Explicitly gated, closed experimental channel source unit.
use std::collections::HashSet;
use std::path::Path;
use crate::syntax::{EngError, Res};

pub const MARKER: &str = "channel preview.";
pub fn enabled() -> bool {
    std::env::var("PLAIN_EXPERIMENTAL_CHANNELS").as_deref() == Ok("1")
}

const OPEN: &str = "Open a channel of numbers with a literal capacity.";
const SENDER: &str = "Declare the sender from the original channel binding.";
const RECEIVER: &str = "Declare the receiver from the original channel binding.";
const START: &str = "Start a sender with a literal list through its sender binding.";
const DRAIN: &str = "Start a drain from its receiver binding.";
const WAIT: &str = "Wait for the sender before closing the channel.";
const CLOSE: &str = "Only the original channel binding may close it.";
const SHOW: &str = "Read the drain result after closing the channel.";

fn name(s: &str) -> bool {
    let mut it = s.bytes();
    it.next().is_some_and(|b| b.is_ascii_lowercase())
        && it.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}
fn integer(s: &str) -> bool {
    let n=s.strip_prefix('-').unwrap_or(s);
    !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit())
}
fn pair<'a>(line: &'a str, start: &str, join: &str) -> Option<(&'a str, &'a str)> {
    let (a,b)=line.strip_prefix(start)?.strip_suffix('.')?.split_once(join)?;
    (name(a)&&name(b)).then_some((a,b))
}
fn one<'a>(line: &'a str, start: &str) -> Option<&'a str> {
    let arg=line.strip_prefix(start)?.strip_suffix('.')?;
    name(arg).then_some(arg)
}

struct Unit {
    capacity: i64,
    values: Vec<i64>,
}
impl Unit {
    fn ir(&self) -> String {
        let payload = if self.values.is_empty() {
            "zeroinitializer".into()
        } else {
            format!("[{}]", self.values.iter().map(|v| format!("i64 {v}")).collect::<Vec<_>>().join(", "))
        };
        include_str!("../../runtime/channel_program.llvm")
            .replace("@COUNT@", &self.values.len().to_string())
            .replace("@CAPACITY@", &self.capacity.to_string()).replace("@PAYLOAD@", &payload)
    }
}

fn parse(src: &str, file: &str) -> Res<Unit> {
    let lines=src.lines().enumerate().filter(|(_,line)| !line.is_empty()).collect::<Vec<_>>();
    if lines.len()!=9 {
        return Err(EngError::new("A channel preview unit needs exactly eight statements after its header.",1,file));
    }
    let err=|i:usize,hint:&str| EngError::new(hint, (lines[i].0+1) as u32,file);
    let txt=|i:usize| lines[i].1;
    let mut seen=HashSet::new();
    let mut new=|s, i| if seen.insert(s) { Ok(()) } else { Err(err(i,"Channel unit binding is already declared.")) };

    let open = || -> Option<(&str,&str)> {
        let (owner,cap)=txt(1).strip_prefix("open channel ")?.strip_suffix('.')?
            .split_once(" of numbers with capacity ")?;
        (name(owner)&&integer(cap)).then_some((owner,cap))
    };
    let (owner,cap)=open().ok_or_else(||err(1,OPEN))?;
    new(owner,1)?;
    let capacity=cap.parse::<i64>().ok()
        .filter(|n| cap.trim_start_matches('-').len()<=7 && (1..=1048576).contains(n))
        .ok_or_else(||err(1,"Channel capacity must be from 1 to 1048576."))?;
    let (tx,origin)=pair(txt(2),"take sender "," from ").ok_or_else(||err(2,SENDER))?;
    if origin!=owner { return Err(err(2,SENDER)); }
    new(tx,2)?;
    let (rx,origin)=pair(txt(3),"take receiver "," from ").ok_or_else(||err(3,RECEIVER))?;
    if origin!=owner { return Err(err(3,RECEIVER)); }
    new(rx,3)?;
    let start=|| -> Option<(&str,&str,&str)> {
        let (head,values)=txt(4).strip_prefix("start sender ")?.strip_suffix("].")?.split_once(" with [")?;
        let (job,endpoint)=head.split_once(" from ")?;
        (name(job)&&name(endpoint)).then_some((job,endpoint,values))
    };
    let (producer,endpoint,literal)=start().ok_or_else(||err(4,START))?;
    if endpoint!=tx { return Err(err(4,START)); }
    new(producer,4)?;
    let mut values=Vec::new();
    if !literal.trim_matches(' ').is_empty() {
        for v in literal.split(',').map(|v| v.trim_matches(' ')) {
            if v.starts_with('"') { return Err(err(4,"Expected Int channel payload, got Text.")); }
            if matches!(v,"yes"|"no"|"true"|"false") { return Err(err(4,"Expected Int channel payload, got Bool.")); }
            let n=v.parse::<i64>().ok().filter(|_| integer(v) && v.trim_start_matches('-').len()<=19)
                .ok_or_else(||err(4,"Expected a signed 64-bit Int literal in the channel payload."))?;
            values.push(n);
        }
    }
    if values.len()>1048576 { return Err(err(4,"Channel payload list is too large.")); }
    let (drain,endpoint)=pair(txt(5),"start drain "," from ").ok_or_else(||err(5,DRAIN))?;
    if endpoint!=rx { return Err(err(5,DRAIN)); }
    new(drain,5)?;
    if one(txt(6),"wait for ")!=Some(producer) { return Err(err(6,WAIT)); }
    if one(txt(7),"close channel ")!=Some(owner) { return Err(err(7,CLOSE)); }
    if one(txt(8),"say drained ")!=Some(drain) { return Err(err(8,SHOW)); }
    Ok(Unit{capacity,values})
}

pub fn cli(src: &str, path: &str, cmd: &str, args: &[String], json: bool, profiled: bool) -> Res<()> {
    if !cfg!(target_os="linux") || profiled || std::env::var_os("PLAIN_LIST_PROFILE_LINE").is_some_and(|v| !v.is_empty()) {
        return Err(EngError::new("Channel preview requires an uninstrumented native Linux console build.",0,path));
    }
    if !matches!(std::env::var("PLAIN_EXPERIMENTAL_NESTED_CANCEL").as_deref(),
                 Ok("0") | Err(std::env::VarError::NotPresent)) {
        return Err(EngError::new("Channel units do not use the nested cancellation preview.",0,path));
    }
    let unit=parse(src,path)?;
    match cmd {
        "check" => {
            let name=crate::pyfmt::basename(path);
            if json { println!("{}", serde_json::json!({"ok":true,"file":name})); }
            else { println!("{name}: no problems found."); }
        },
        "ir" => print!("{}",unit.ir()),
        "build" => {
            let out=match args {
                []=>path.strip_suffix(".eng").unwrap_or(path),
                [flag,out] if flag=="-o"=>out.as_str(),
                _=>return Err(EngError::new("Channel preview build supports only the -o option.",0,path))
            };
            crate::llvm::build_channel_ir(&unit.ir(),Path::new(out))?;
            println!("built {out}");
        },
        _ => return Err(EngError::new("Channel preview supports check, ir, and build; execute the built file to run it.",0,path)),
    }
    Ok(())
}
