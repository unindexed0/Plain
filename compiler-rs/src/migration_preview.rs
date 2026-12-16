// Read-only schema planning for the checked managed-list lowering.
use crate::{core::{Ex, Spec, St}, syntax::EngError, Program};
use std::{io::Write, path::Path, process::{Command, Stdio}};

pub fn show(program: &Program, rename: Option<(&[String],bool)>) -> Result<(), EngError> {
    let invalid = || EngError::new("Unsupported managed database declaration.", 0, &program.file);
    let mut specs = Vec::new();
    for pair in program.prog.windows(2) {
        let St::Assign { expr, .. } = &pair[0].k else { continue };
        let Ex::Builtin(name, args) = &expr.k else { continue };
        if name != "db_rows" { continue; }
        let [file, table] = args.as_slice() else { return Err(invalid()) };
        let (Ex::Text(file), Ex::Text(table)) = (&file.k, &table.k) else { return Err(invalid()) };
        let St::If { then, .. } = &pair[1].k else { return Err(invalid()) };
        let body = then.borrow();
        let [statement] = body.as_slice() else { return Err(invalid()) };
        let St::Assign { expr, .. } = &statement.k else { return Err(invalid()) };
        let Ex::FromJson(_, Spec::List(item), _) = &expr.k else { return Err(invalid()) };
        let Spec::Kind(kind) = item.as_ref() else { return Err(invalid()) };
        specs.push(serde_json::json!([file, table, kind.fields]));
    }
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../plainc/db_migrations.py");
    let failed = |e| EngError::new(format!("Cannot run migration preview: {e}"), 0, &program.file);
    let mut child = Command::new("python3").arg("-I").arg(script)
        .stdin(Stdio::piped()).stderr(Stdio::piped()).spawn().map_err(failed)?;
    let request = if let Some((names,apply))=rename {
        serde_json::json!({"tables":specs,"rename":names,"apply":apply})
    } else { serde_json::Value::Array(specs) };
    let written = child.stdin.take().unwrap().write_all(request.to_string().as_bytes());
    let result = child.wait_with_output().map_err(failed)?;
    if !result.status.success() {
        return Err(EngError::new(String::from_utf8_lossy(&result.stderr).trim().to_owned(), 0, &program.file));
    }
    written.map_err(failed)
}
